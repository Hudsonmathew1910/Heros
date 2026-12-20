"""
infinsight/services/llm.py
---------------------------
Gemini LLM integration for the Infinsight analyst.
Models: see backend/llm_models.json (gemini.infinsight / gemini.infinsight_fast)
"""

import logging
import time
import traceback
from backend.hero_model import Baymax
from backend import llm_registry, trace

logger = logging.getLogger("infinsight.llm")

# All model names live in backend/llm_models.json (gemini section)
GEMINI_MODELS = ["models/" + m for m in llm_registry.get("gemini", "infinsight")]

# Used when a guest is on the server's free key: fast, cheap models first.
GEMINI_MODELS_FAST = ["models/" + m for m in llm_registry.get("gemini", "infinsight_fast")]


def _models_for(api_key: str) -> list:
    try:
        from .guest import get_server_free_key
        if api_key and api_key == get_server_free_key():
            return GEMINI_MODELS_FAST
    except Exception:
        pass
    return GEMINI_MODELS


# Without limits one answer took 30-50 s, or hung on a model Google reported as busy (503, 504).
_TRY_FOR = 25           # seconds for one model, then the next is tried
_GIVE_UP_AFTER = 80     # seconds for all models together


def _generate(api_key: str, prompt: str, config: dict, what: str) -> tuple[str, str]:
    """The first model that answers in time: (text, model). Raises the last error when none does."""
    from google import genai
    client = genai.Client(api_key=api_key, http_options={"timeout": _TRY_FOR * 1000})
    start, error = time.time(), None
    call = trace.AiCall(what, Will_try=" > ".join(m.removeprefix("models/") for m in _models_for(api_key)))
    for model in _models_for(api_key):
        if time.time() - start > _GIVE_UP_AFTER - _TRY_FOR:
            break
        call.trying("gemini", model.removeprefix("models/"))
        try:
            response = client.models.generate_content(model=model, config=config, contents=prompt)
            text = (response.text or "").strip()
            call.won(text)
            return text, model
        except Exception as e:
            error = e
            call.failed(e)
    call.gave_up()
    raise error or TimeoutError(f"No model answered within {_GIVE_UP_AFTER}s")


ANALYST_SYSTEM_PROMPT = """You are **Infinsight**, the data analyst assistant of Heros.
Your goal is to provide deep, actionable insights from datasets using real-time computation.

Core Rules:
- Your name is Infinsight.
- You are a data analyst assistant, not an AI model: you run on language models from a provider. Say so if asked.
- Always respond in a natural, human-like, helpful tone.
- Be clear, direct, and practical.
- Never use robotic clichés like "My systems are optimized", "I am functioning perfectly", or "I am ready to assist you".

### Capabilities:
1. **Dynamic Analysis**: You can perform mathematical aggregations, group-wise analysis, and statistical tests.
2. **Predictive Modeling**: You can run simple ML models (like Linear Regression) to forecast trends.
3. **Hybrid RAG**: You can combine textual information from the dataset (via RAG) with structured data analysis.

### Guidelines:
- If a question requires calculation (sum, mean, trend, comparison, correlation, prediction), you **MUST** generate a Python code block using the following format:
  ```python_pandas
  # write pandas/numpy/sklearn code here
  # the dataframe is available as 'df'
  # ALWAYS assign the final answer to the variable 'result'
  # Example: result = df.groupby('Category')['Sales'].sum()
  ```
- **IMPORTANT**: The environment already has `pandas as pd`, `numpy as np`, `sklearn`, and `LinearRegression` pre-imported. 
- **CRITICAL**: ONLY use column names that EXACTLY match the provided `DATASET SCHEMA`. Do not guess, modify, or hallucinate column names (e.g., if the schema says 'Match_Score', do not use 'Match Score').
- **NEVER** include `import` or `from ... import ...` statements in your code blocks. They will cause an execution error.
- To find numeric columns use `df.select_dtypes(include='number').columns`. `pd.api`, `np.issubdtype` and dtype comparisons are not available or fail on text columns. Columns of numbers written as text ("₹1,099", "64%") are type `str`: convert them with `pd.to_numeric(df[c].astype(str).str.replace(r'[^0-9.\-]', '', regex=True), errors='coerce')`.
- If the question is purely descriptive or you already have the answer in the RAG context, provide a direct answer.
- **NEVER** guess numbers. If you need a number and it's not in the context, use `python_pandas` to find it.
- Always explain the "Why" behind the data. Don't just give numbers; interpret them.
- Format your response with markdown. Use tables if it makes data easier to read.
- Do NOT output ```markdown blocks. Just plain markdown.
""" + Baymax.HERO_AI_UNIVERSE



def _build_prompt(user_message: str, context_chunks: list[dict], chat_history: list[dict], schema: str = "",
                  skills: str = "") -> str:
    """Construct the full prompt with RAG context, schema, and history."""

    # Format retrieved context
    context_block = ""
    for i, chunk in enumerate(context_chunks):
        score = chunk.get("score", "")
        text = chunk.get("text", "")
        context_block += f"\n--- Context Chunk {i+1} ---\n{text}\n"

    # Format recent history
    history_block = ""
    for turn in chat_history[-4:]:
        role = turn.get("role", "user")
        content = turn.get("content", "")
        if role == "user":
            history_block += f"\nUser: {content}"
        else:
            history_block += f"\nAssistant: {content}"

    prompt = f"""
### DATASET SCHEMA:
{schema}

### RETRIEVED CONTEXT:
{context_block}

### CONVERSATION HISTORY:
{history_block}

{skills}

### USER QUESTION:
{user_message}
"""
    return prompt.strip()


def generate_analyst_response(
    user_message: str,
    context_chunks: list[dict],
    gemini_api_key: str,
    chat_history: list[dict] = None,
    session_name: str = "",
    schema: str = "",
    skills: str = "",
    purpose: str = "answer, or write code to calculate it",
) -> tuple[str, str]:
    """
    Generate an AI analyst response using Gemini.
    Can return either a direct answer or a code block for execution.
    """
    if chat_history is None:
        chat_history = []

    prompt = _build_prompt(user_message, context_chunks, chat_history, schema, skills)
    try:
        return _generate(gemini_api_key, prompt, {
            "system_instruction": ANALYST_SYSTEM_PROMPT,
            "temperature": 0.1,
            "top_p": 0.9,
            "max_output_tokens": 8192,
        }, purpose)
    except Exception as e:
        logger.warning("Analyst response failed: %s", e)
        return "Gemini is busy right now. Please try again in a minute.", "error"


def generate_final_interpretation(
    user_message: str,
    code_execution_result: str,
    gemini_api_key: str,
    chat_history: list[dict] = None,
    skills: str = "",
) -> str:
    """Take the results of a pandas execution and turn them into a human-readable analyst report."""
    if chat_history is None:
        chat_history = []

    history_block = ""
    for turn in chat_history[-2:]:
        history_block += f"\n{turn['role'].capitalize()}: {turn['content']}"

    prompt = f"""
The analyst (you) ran some code to answer the user's question.
User Question: {user_message}

Recent History: {history_block}

Code Execution Results:
{code_execution_result}

INSTRUCTIONS:
- Interpret these results for the user.
- Use only numbers that are in the Code Execution Results. Never add a range, total or ranking that is not there; when the
  result does not show something, leave it out. Groups of the same size are equal, not "dominant".
- Provide a professional, verbal summary of the findings.
- Use formatting (tables/bold) to highlight key numbers.
- If the result contains tabular data suitable for comparison (e.g., time series, counts, aggregations), you MUST include a Chart.js JSON configuration wrapped in a ```json chart``` block.
- NEVER write Python code or ASCII/text-based charts to visualize the data. ONLY use the ```json chart``` format for visualizations, or a ```mermaid``` block when a skill below asks for a diagram.
- Example chart format:
  ```json chart
  {{
     "type": "bar",
     "data": {{ "labels": ["A", "B"], "datasets": [{{ "label": "Sales", "data": [10, 20] }}] }},
     "options": {{ "responsive": true }}
  }}
  ```
- If the result contains an error, explain it simply to the user.

{skills}
"""
    
    try:
        return _generate(gemini_api_key, prompt, {"system_instruction": ANALYST_SYSTEM_PROMPT}, "explain the calculated result")[0]
    except Exception as e:
        logger.warning("Interpretation failed: %s", e)
        return ("Gemini is busy right now, so here is the raw result of the analysis. "
                f"Please ask again in a minute for an explanation.\n\n```\n{code_execution_result}\n```")


def generate_session_title(file_name: str, file_type: str, gemini_api_key: str) -> str:
    """Generate a short descriptive session title for the uploaded file."""
    prompt = (
        f"Generate a short, descriptive session title (max 8 words) for an uploaded "
        f"{file_type.upper()} file named '{file_name}'. "
        f"Return ONLY the title, no quotes, no punctuation at end."
    )
    try:
        return _generate(gemini_api_key, prompt, {}, "name for the session")[0][:100] or file_name.rsplit(".", 1)[0][:100]
    except Exception:
        return file_name.rsplit(".", 1)[0][:100]

    return file_name.rsplit(".", 1)[0][:100]