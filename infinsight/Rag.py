"""
infinsight/services/rag.py
---------------------------
RAG orchestration layer.
Coordinates: file parsing → embedding → Pinecone → LLM response.
"""

import logging
import math
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from backend import trace

from .file_parses import parse_file
from .Embedding import EMBEDDING_MODELS, EmbeddingError, PineconeDown, upsert_chunks, generate_query_embedding, query_chunks, delete_namespace
from .Llm import generate_analyst_response, generate_session_title, generate_final_interpretation
from .stored_files import open_file
from .analyst_engine import load_dataset, get_df_schema, execute_pandas_query

logger = logging.getLogger("infinsight.rag")


def _json_safe(value):
    """Make parser metadata storable: Postgres JSON refuses NaN, dates and numpy values."""
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if hasattr(value, "item"):      # numpy scalar
        value = value.item()
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return str(value)


# ─────────────────────────────────────────────────────────────────────────────
# Ingestion pipeline
# ─────────────────────────────────────────────────────────────────────────────

_search_pool = ThreadPoolExecutor(max_workers=4)


def _looks_empty(result_text) -> bool:
    """What pandas prints for an empty result: 'Empty DataFrame', 'Series([], ...)', [], {}, None, 0 rows."""
    text = str(result_text).strip()
    return (not text or text in ("[]", "{}", "None", "nan", "set()") or text.startswith(("Empty DataFrame", "Series([]"))
            or "Index: []" in text)


def _search_in_background(session, question: str, api_key: str):
    """Search Pinecone while the file loads. The thread's own database connection is closed afterwards."""
    def run():
        from django.db import connection
        try:
            return search_chunks(session, question, api_key)
        finally:
            connection.close()
    return _search_pool.submit(trace.carry(run))


def search_chunks(session, question: str, api_key: str, top_k: int = 8) -> list[dict]:
    """
    The chunks of this file that fit the question, searched with the embedding model the file was embedded with.
    Files from before the model was recorded: the first question tries every model and keeps the one whose
    best match scores highest (vectors of another model only match by chance), and records it.
    """
    record = session.uploaded_file
    model = (record.metadata or {}).get("embedding_model")
    if model:
        return query_chunks(generate_query_embedding(question, api_key, model), session.pinecone_namespace, top_k)
    best, best_model, error = None, None, None
    for model in EMBEDDING_MODELS:
        try:
            hits = query_chunks(generate_query_embedding(question, api_key, model), session.pinecone_namespace, top_k)
        except EmbeddingError as e:
            error = e
            continue
        if best is None or (hits and hits[0]["score"] > (best[0]["score"] if best else -1)):
            best, best_model = hits, model
    if best is None:
        raise error
    if best:
        record.metadata = {**(record.metadata or {}), "embedding_model": best_model}
        type(record).objects.filter(pk=record.pk).update(metadata=record.metadata)
    return best


def ingest_file(session, file_obj, file_type: str, gemini_api_key: str) -> dict:
    """
    Full ingestion pipeline for a newly uploaded file.
    1. Parse file → chunks
    2. Generate embeddings → upsert to Pinecone
    3. Update session status
    """
    from infinsight.models import ProjectSession

    try:
        # Step 1: Parse
        t0 = time.time()
        chunks, metadata = parse_file(file_obj, file_type)
        metadata = _json_safe(metadata)
        trace.step("READING THE FILE", Type=file_type, Parts=len(chunks), Time=f"{time.time() - t0:.2f}s")

        if not chunks:
            raise ValueError("File produced no parseable content.")

        # Step 2: Embed + store
        t1 = time.time()
        namespace = session.pinecone_namespace
        count, model = upsert_chunks(chunks, namespace, gemini_api_key)
        metadata["embedding_model"] = model          # questions about this file must use the same model
        trace.step("MAKING IT SEARCHABLE (Pinecone)", Embedding_model=model, Vectors=count, Time=f"{time.time() - t1:.2f}s")

        # Step 3: Update session
        session.status = "ready"
        session.chunk_count = count
        session.uploaded_file.metadata = metadata
        session.uploaded_file.save(update_fields=["metadata"])
        session.save(update_fields=["status", "chunk_count"])

        return {"success": True, "chunk_count": count, "metadata": metadata, "error": None}

    except Exception as e:
        tb = traceback.format_exc()
        logger.error("Ingestion failed for session %s: %s\n%s", session.session_id, e, tb)
        session.status = "error"
        session.error_message = str(e)[:500]
        session.save(update_fields=["status", "error_message"])
        return {"success": False, "chunk_count": 0, "metadata": {}, "error": str(e)}


# ─────────────────────────────────────────────────────────────────────────────
# Query pipeline
# ─────────────────────────────────────────────────────────────────────────────

def _ran(result, code, started) -> dict:
    """What the console shows about a run of the analysis code."""
    return {"State": "worked" if result["success"] else "failed", "Lines": code.count("\n") + 1,
            "Time": f"{time.time() - started:.2f}s", "Error": None if result["success"] else trace.short(result["error"])}


def query_session(
    session,
    user_message: str,
    gemini_api_key: str,
    chat_history: list[dict] = None,
    skills: str = "",
) -> dict:
    """
    Full RAG query pipeline for a session with dynamic analysis.
    """
    if chat_history is None:
        chat_history = []

    try:
        if session.status != "ready":
            yield {
                "type": "final",
                "reply": f"This session is still **{session.status}**. Please wait for processing to complete.",
                "model": "none",
                "sources": [],
                "error": "session_not_ready",
            }
            return

        # --- 1. Preparation: Schema & DF (the Pinecone search runs meanwhile) ---
        t0 = time.time()
        search = _search_in_background(session, user_message, gemini_api_key)
        file_type = session.uploaded_file.file_type
        
        # Load schema for LLM
        df = None
        schema_text = ""
        if file_type in ["csv", "excel"]:
            f = open_file(session.uploaded_file)
            if f is not None:
                with f:
                    df = load_dataset(f, file_type)
            schema_text = get_df_schema(df)
        msg = f"Schema/Data loaded in {time.time() - t0:.2f}s"
        trace.step("LOADING THE DATA", File_type=file_type, Time=f"{time.time() - t0:.2f}s",
                   Table=f"{len(df):,} rows, {len(df.columns)} columns" if df is not None else "none, this file is text")
        yield {"type": "status", "message": msg}

        # --- 2. Step 1: LLM Call (Think or Answer) ---
        yield {"type": "status", "message": "Searching knowledge base & thinking..."}
        t1 = time.time()
        # Pinecone's textual context (always useful; CSV and Excel can be answered without it)
        try:
            hits = search.result()
            trace.step("DOCUMENT SEARCH (Pinecone)", Time=f"{time.time() - t0:.2f}s")
        except (PineconeDown, EmbeddingError) as e:
            if df is None:
                raise
            trace.step("DOCUMENT SEARCH (Pinecone)", Problem="not reachable, answering from the data only", Reason=trace.short(e))
            hits = []

        reply, model_used = generate_analyst_response(
            user_message=user_message,
            context_chunks=hits,
            gemini_api_key=gemini_api_key,
            chat_history=chat_history,
            session_name=session.session_name,
            schema=schema_text,
            skills=skills,
        )
        msg2 = f"RAG & LLM Think completed in {time.time() - t1:.2f}s"
        yield {"type": "status", "message": msg2}

        # --- 3. Step 2: Dynamic Execution if requested ---
        if "```python_pandas" not in reply and model_used != "error":
            trace.step("AI ANSWERED DIRECTLY")
        if "```python_pandas" in reply:
            import re
            code_match = re.search(r"```python_pandas\n(.*?)```", reply, re.DOTALL)
            if code_match:
                t2 = time.time()
                code = code_match.group(1).strip()
                yield {"type": "status", "message": "Executing Python Data Analysis..."}
                
                # Run the code; when it fails, the model gets the error once to fix it
                exec_result = execute_pandas_query(df, code)
                trace.step("AI WROTE CODE, RUNNING IT (pandas)", **_ran(exec_result, code, t2))
                if not exec_result["success"] and df is not None:
                    yield {"type": "status", "message": "Fixing the analysis code..."}
                    fixed, _ = generate_analyst_response(
                        user_message=(f"{user_message}\n\nYour code below failed with this error:\n{exec_result['error']}\n\n"
                                      f"```python_pandas\n{code}\n```\nWrite the corrected python_pandas block only."),
                        context_chunks=hits, gemini_api_key=gemini_api_key, chat_history=chat_history,
                        session_name=session.session_name, schema=schema_text, skills=skills,
                        purpose="correct the code that failed")
                    retry = re.search(r"```python_pandas\n(.*?)```", fixed, re.DOTALL)
                    if retry:
                        code, t_again = retry.group(1).strip(), time.time()
                        exec_result = execute_pandas_query(df, code)
                        trace.step("RUNNING THE CORRECTED CODE (pandas)", **_ran(exec_result, code, t_again))
                msg3 = f"Code execution completed in {time.time() - t2:.2f}s"
                yield {"type": "status", "message": msg3}
                
                if exec_result["success"]:
                    # Pass results back for interpretation
                    t3 = time.time()
                    yield {"type": "status", "message": "Interpreting execution results..."}
                    result_text = exec_result["result"]
                    if _looks_empty(result_text) and df is not None:
                        # Otherwise the model tends to say the file is empty
                        result_text = (f"{result_text}\n\n(The code ran correctly on all {len(df):,} rows and found "
                                       "nothing that matches: no problems, rows or values of that kind. The file is not empty.)")
                    reply = generate_final_interpretation(
                        user_message=user_message,
                        code_execution_result=result_text,
                        gemini_api_key=gemini_api_key,
                        chat_history=chat_history,
                        skills=skills,
                    )
                    msg4 = f"Final interpretation completed in {time.time() - t3:.2f}s"
                    yield {"type": "status", "message": msg4}
                else:
                    # Log the technical error for the developer
                    logger.error("Dynamic analysis failed: %s\n%s", exec_result['error'], exec_result.get('traceback', ''))
                    # Send a friendly message to the user
                    reply = "I encountered an issue while analyzing the data. This might be due to an unexpected format in your file or a complex calculation requirement. Could you try rephrasing your question?"

        yield {
            "type": "final",
            "reply": reply,
            "model": model_used,
            "sources": [{"score": h["score"], "type": h["metadata"].get("type", "")} for h in hits[:2]],
            "error": None,
        }

    except Exception as e:
        tb = traceback.format_exc()
        logger.error("Query failed for session %s: %s\n%s", session.session_id, e, tb)
        yield {
            "type": "final",
            "reply": str(e) if isinstance(e, EmbeddingError)
                     else "The document search (Pinecone) is not reachable right now. Please try again in a few minutes."
                     if isinstance(e, PineconeDown)
                     else "I encountered an error while processing your request. Please try again later.",
            "model": "error",
            "sources": [],
            "error": str(e),
        }



# ─────────────────────────────────────────────────────────────────────────────
# Session title generation
# ─────────────────────────────────────────────────────────────────────────────

def get_session_title(file_name: str, file_type: str, gemini_api_key: str) -> str:
    """Wrapper around LLM title generation with fallback."""
    try:
        return generate_session_title(file_name, file_type, gemini_api_key)
    except Exception:
        return file_name.rsplit(".", 1)[0][:100]


# ─────────────────────────────────────────────────────────────────────────────
# Cleanup
# ─────────────────────────────────────────────────────────────────────────────

def cleanup_session(session) -> None:
    """Delete Pinecone vectors when a session is removed."""
    try:
        delete_namespace(session.pinecone_namespace)
    except Exception as e:
        logger.warning("Pinecone cleanup failed for %s: %s", session.session_id, e)