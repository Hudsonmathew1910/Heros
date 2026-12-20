"""
infinsight/Embedding.py
-----------------------
Embeddings (Gemini) and the Pinecone vector store.

Vectors of two embedding models cannot be compared: Pinecone takes them all the same, but a search then finds the
wrong chunks. So all chunks of one file are made with one model, the file records which one
(UploadedFile.metadata["embedding_model"]), and questions about that file are embedded with that same model.
"""

import logging
import time

logger = logging.getLogger("infinsight.embeddings")

# The first that works embeds a new file; the order must stay, files from before the model was recorded used the first.
# Not in llm_models.json on purpose: a model removed here makes the files embedded with it unsearchable.
EMBEDDING_MODELS = ("models/gemini-embedding-001", "models/gemini-embedding-2")
PINECONE_INDEX_NAME = "infinsight"  # Set in .env or hardcode your index name
_BATCH = 50


# ─────────────────────────────────────────────────────────────────────────────
# Pinecone Client (lazy-loaded singleton)
# ─────────────────────────────────────────────────────────────────────────────

_pinecone_index = None
_failed_at = 0.0
_WAIT_AFTER_FAILING = 60    # seconds: while Pinecone is down, a question fails at once instead of retrying ~20 s


class PineconeDown(Exception):
    """Pinecone cannot be reached right now."""


def _get_pinecone_index():
    """
    Lazy-load and cache the Pinecone index client.
    With PINECONE_INDEX_HOST set (the index's address, from the Pinecone console) the client goes straight to the
    index; without it, it first asks api.pinecone.io for the address, a separate service that can be down on its own.
    """
    global _pinecone_index, _failed_at
    if _pinecone_index is not None:
        return _pinecone_index
    if time.time() - _failed_at < _WAIT_AFTER_FAILING:
        raise PineconeDown("Pinecone was not reachable a moment ago")
    try:
        from pinecone import Pinecone
        from django.conf import settings

        pc = Pinecone(api_key=settings.PINECONE_API_KEY)
        host = getattr(settings, "PINECONE_INDEX_HOST", "")
        _pinecone_index = pc.Index(host=host) if host else pc.Index(settings.PINECONE_INDEX_NAME)
        logger.info("Pinecone index connected: %s", settings.PINECONE_INDEX_NAME)
        return _pinecone_index
    except Exception as e:
        _failed_at = time.time()
        logger.error("Pinecone init failed: %s", e)
        raise PineconeDown(str(e)) from e


# ─────────────────────────────────────────────────────────────────────────────
# Embedding generation
# ─────────────────────────────────────────────────────────────────────────────

def _embed(client, model: str, texts: list[str], task: str) -> list[list[float]]:
    res = client.models.embed_content(model=model, contents=texts, config={"task_type": task})
    return [e.values for e in res.embeddings]


class EmbeddingError(ValueError):
    """An embedding failed; the message can be shown to the user."""


def _friendly(e: Exception) -> EmbeddingError:
    text = str(e)
    if "timed out" in text.lower() or "timeout" in text.lower() or "DEADLINE_EXCEEDED" in text:
        return EmbeddingError("Gemini is slow right now. Please try again in a minute.")
    if "RESOURCE_EXHAUSTED" in text or "429" in text:
        return EmbeddingError("The Gemini embedding limit was reached. Please try again in a minute.")
    if "API_KEY_INVALID" in text or "UNAUTHENTICATED" in text or "PERMISSION_DENIED" in text:
        return EmbeddingError("Invalid Gemini API Key.")
    return EmbeddingError("Could not make embeddings with Gemini. Please try again later.")


def embed_document(texts: list[str], api_key: str) -> tuple[list[list[float]], str]:
    """Vectors for all chunks of one file, all from the same model. Returns (vectors, model)."""
    from google import genai
    client = genai.Client(api_key=api_key, http_options={"timeout": 60_000})       # milliseconds, per batch
    error = None
    for model in EMBEDDING_MODELS:
        try:
            vectors = []
            for i in range(0, len(texts), _BATCH):
                vectors += _embed(client, model, texts[i:i + _BATCH], "RETRIEVAL_DOCUMENT")
            return vectors, model
        except Exception as e:          # this model failed part-way: start again with the next for every chunk
            logger.warning("Embedding with %s failed: %s", model, e)
            error = e
    raise _friendly(error)


def generate_query_embedding(query: str, api_key: str, model: str = EMBEDDING_MODELS[0]) -> list[float]:
    """The vector of a question, made with the model the file was embedded with. Never another model."""
    from google import genai
    try:
        client = genai.Client(api_key=api_key, http_options={"timeout": 20_000})   # milliseconds
        return _embed(client, model, [query], "RETRIEVAL_QUERY")[0]
    except Exception as e:
        logger.warning("Query embedding with %s failed: %s", model, e)
        raise _friendly(e)


# ─────────────────────────────────────────────────────────────────────────────
# Pinecone operations
# ─────────────────────────────────────────────────────────────────────────────

def upsert_chunks(chunks: list[dict], namespace: str, api_key: str) -> tuple[int, str]:
    """Embed the chunks and store them in Pinecone. Returns (count, embedding model)."""
    vectors_of, model = embed_document([c["text"] for c in chunks], api_key)
    index = _get_pinecone_index()
    vectors = []
    for i, (chunk, emb) in enumerate(zip(chunks, vectors_of)):
        # Pinecone has a hard limit of 40,960 bytes per vector metadata: 35,000 characters stay well below it.
        safe_text = chunk["text"]
        if len(safe_text) > 35000:
            safe_text = safe_text[:35000] + "... [TRUNCATED DUE TO SIZE]"
        vectors.append({
            "id": f"{namespace}_{i}",
            "values": emb,
            "metadata": {
                "text": safe_text,
                "session_id": namespace,
                "type": chunk["metadata"].get("type", "text"),
                "page": chunk["metadata"].get("page", 0),
                "model": model,
            },
        })
    for i in range(0, len(vectors), _BATCH):
        index.upsert(vectors=vectors[i:i + _BATCH], namespace=namespace)
    return len(vectors), model


def query_chunks(
    query_embedding: list[float],
    namespace: str,
    top_k: int = 8,
) -> list[dict]:
    """
    Search Pinecone for the most relevant chunks.
    Returns list of {"text": "...", "score": float, "metadata": {...}}
    """
    index = _get_pinecone_index()
    try:
        results = index.query(
            vector=query_embedding,
            top_k=top_k,
            namespace=namespace,
            include_metadata=True,
        )
        hits = []
        for match in results.get("matches", []):
            meta = match.get("metadata", {})
            hits.append({
                "text": meta.get("text", ""),
                "score": round(match.get("score", 0), 4),
                "metadata": {k: v for k, v in meta.items() if k != "text"},
            })
        return hits
    except Exception as e:
        logger.error("Pinecone query failed: %s", e)
        raise PineconeDown(str(e)) from e


def delete_namespace(namespace: str) -> None:
    """Delete all vectors in a namespace (called when session is deleted)."""
    try:
        index = _get_pinecone_index()
        index.delete(delete_all=True, namespace=namespace)
        logger.info("Deleted Pinecone namespace: %s", namespace)
    except Exception as e:
        logger.warning("Could not delete namespace %s: %s", namespace, e)