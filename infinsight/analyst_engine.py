import io
import logging
import re
import time
import traceback
from types import ModuleType

import numpy as np
import pandas as pd

logger = logging.getLogger("infinsight.analyst_engine")

def load_dataset(file_path: str, file_type: str):
    """Load dataset into a pandas DataFrame."""
    try:
        if file_type == "csv":
            df = pd.read_csv(file_path)
            df.columns = df.columns.astype(str).str.strip()
            return df
        elif file_type == "excel":
            # For Excel, we might need to handle multiple sheets. 
            # For simplicity, we'll load the first sheet or allow the LLM to specify if we 
            # pass all sheet names in schema.
            df = pd.read_excel(file_path)
            df.columns = df.columns.astype(str).str.strip()
            return df
        else:
            return None
    except Exception as e:
        logger.error(f"Error loading dataset: {e}")
        return None

def get_df_schema(df: pd.DataFrame) -> str:
    """Generate a compact schema description for the LLM."""
    if df is None or df.empty:
        return "Dataset is empty or could not be loaded."
    
    schema = []
    schema.append(f"Dimensions: {df.shape[0]} rows x {df.shape[1]} columns")
    schema.append("Columns and Dtypes:")
    for col, dtype in df.dtypes.items():
        # Get sample values (non-null)
        sample = df[col].dropna().unique()[:3].tolist()
        schema.append(f"- {col} ({dtype}): Sample values: {sample}")
    
    # Statistical summary for numeric columns
    numeric_cols = df.select_dtypes(include=[np.number]).columns.tolist()
    if numeric_cols:
        schema.append("\nNumeric Summary (min, max, mean):")
        summary = df[numeric_cols].describe().loc[['min', 'max', 'mean']].to_string()
        schema.append(summary)
        
    return "\n".join(schema)

def clean_analyst_code(code: str) -> str:
    """
    Remove import and from ... import ... statements from the code.
    This prevents 'NotImplementedError: ImportFrom not supported' in asteval.
    """
    lines = code.split('\n')
    cleaned_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('import ') or stripped.startswith('from '):
            continue
        cleaned_lines.append(line)
    return '\n'.join(cleaned_lines)

# ─────────────────────────────────────────────────────────────────────────────
# Sandbox
# The code below runs text written by an LLM, which a user can steer. It must never
# reach the disk, the network or the process environment (.env holds every key).
# ─────────────────────────────────────────────────────────────────────────────
MAX_RUN_SECONDS = 20

_BLOCKED_NAMES = frozenset({
    # file access
    "open", "load", "loads", "loadtxt", "genfromtxt", "fromfile", "fromregex", "save", "savez",
    "savez_compressed", "savetxt", "memmap", "open_memmap", "tofile", "dump", "dumps", "DataSource",
    "ExcelFile", "ExcelWriter", "HDFStore", "savefig", "get_handle",
    # run other code / reach other modules
    "plot", "style", "set_option", "options", "option_context", "format_map",
})
# to_* methods that only build values in memory. Every other to_* / read_* is refused.
_ALLOWED_TO = frozenset({
    "to_dict", "to_list", "to_frame", "to_numpy", "to_records", "to_datetime", "to_numeric",
    "to_timedelta", "to_period", "to_timestamp", "to_pydatetime", "to_pytimedelta",
    "to_flat_index", "to_series", "to_julian_date", "to_datetime64", "to_timedelta64",
})
# These return text, but write a file when they are given a target.
_TEXT_ONLY = frozenset({"to_string", "to_markdown", "to_html", "to_json", "to_csv"})
_EXPRESSIONS = frozenset({"query", "eval"})
# pandas functions that accept a method *name*, e.g. df.agg("to_pickle")
_NAME_DISPATCH = frozenset({"agg", "aggregate", "apply", "transform", "pivot_table", "crosstab", "map"})
_QUERY_ATTRS = frozenset({
    "str", "dt", "isin", "contains", "startswith", "endswith", "lower", "upper", "strip", "match",
    "len", "isnull", "notnull", "isna", "notna", "between", "year", "month", "day", "quarter",
    "dayofweek", "hour", "date", "mean", "max", "min", "sum", "median", "std", "abs", "quantile",
})
_ALLOWED_MODULES = ("numpy", "numpy.random", "numpy.linalg", "pandas", "sklearn") + tuple(
    f"sklearn.{m}" for m in (
        "linear_model", "cluster", "preprocessing", "metrics", "model_selection", "ensemble", "tree",
        "decomposition", "neighbors", "svm", "naive_bayes", "pipeline", "impute"))


class UnsafeCodeError(Exception):
    pass


def _is_blocked(name: str) -> bool:
    if name.startswith("_") or name in _BLOCKED_NAMES or name.startswith("read_"):
        return True
    return name.startswith("to_") and name not in _ALLOWED_TO and name not in _TEXT_ONLY


def _text_only(func, name):
    def wrapper(*args, **kwargs):
        if args or {"buf", "path_or_buf"} & kwargs.keys():
            raise UnsafeCodeError(f"{name}() may not write to a file")
        return func(**kwargs)
    wrapper.__name__ = name
    return wrapper


def _checked_expression(func, name):
    def wrapper(expr, **kwargs):
        if not isinstance(expr, str) or kwargs.keys() - {"inplace"}:
            raise UnsafeCodeError(f"{name}() was called in a way that is not allowed")
        bare = re.sub(r"'[^']*'|\"[^\"]*\"|`[^`]*`", "''", expr)
        attrs = re.findall(r"\.\s*([A-Za-z_]\w*)", bare)
        if "@" in bare or "__" in bare or any(a not in _QUERY_ATTRS for a in attrs):
            raise UnsafeCodeError(f"{name}() expression is not allowed")
        return func(expr, **kwargs)
    wrapper.__name__ = name
    return wrapper


def _method_names(value):
    """Every string that pandas could read as a method name (dict keys are column names)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _method_names(v)
    elif isinstance(value, (list, tuple, set)):
        for v in value:
            yield from _method_names(v)


def _make_interpreter(writer):
    from asteval import Interpreter

    class SafeInterpreter(Interpreter):
        deadline = None

        def run(self, node, expr=None, lineno=None, with_raise=True):
            if self.deadline and time.monotonic() > self.deadline and not self.error:
                self.raise_exception(node, exc=TimeoutError, msg="The analysis took too long")
            return super().run(node, expr=expr, lineno=lineno, with_raise=with_raise)

        def on_attribute(self, node):
            name = node.attr
            if _is_blocked(name):
                self.raise_exception(node, exc=UnsafeCodeError, msg=f"'{name}' is not allowed")
            value = super().on_attribute(node)
            if isinstance(value, ModuleType) and value.__name__ not in _ALLOWED_MODULES:
                self.raise_exception(node, exc=UnsafeCodeError, msg=f"module '{name}' is not allowed")
            if callable(value):
                if name in _TEXT_ONLY:
                    return _text_only(value, name)
                if name in _EXPRESSIONS:
                    return _checked_expression(value, name)
                if name in _NAME_DISPATCH:
                    return self._checked_dispatch(value, name)
            return value

        @staticmethod
        def _checked_dispatch(func, name):
            def wrapper(*args, **kwargs):
                for text in _method_names([args, kwargs]):
                    if _is_blocked(text) or text in _TEXT_ONLY or text in _EXPRESSIONS:
                        raise UnsafeCodeError(f"{name}('{text}') is not allowed")
                return func(*args, **kwargs)
            wrapper.__name__ = name
            return wrapper

    aeval = SafeInterpreter(use_numpy=True, writer=writer, err_writer=io.StringIO())
    for name in [n for n in aeval.symtable if n in _BLOCKED_NAMES]:
        del aeval.symtable[name]
    return aeval


def execute_pandas_query(df: pd.DataFrame, code: str) -> dict:
    """
    Executes pandas code on the provided DataFrame in the sandbox above.
    The code should expect 'df' to be available and should
    assign the final result to a variable named 'result'.
    """
    if df is None:
        return {"success": False, "error": "DataFrame is None"}

    try:
        import sklearn
        from sklearn.linear_model import LinearRegression
        output_buffer = io.StringIO()
        aeval = _make_interpreter(output_buffer)
    except ImportError as e:
        logger.error(f"Missing dependency for analysis: {e}")
        return {"success": False, "error": f"Missing dependency: {e}"}

    try:
        aeval.symtable.update({
            "df": df,
            "pd": pd,
            "np": np,
            "sklearn": sklearn,
            "LinearRegression": LinearRegression,
            "result": None,
        })
        aeval.deadline = time.monotonic() + MAX_RUN_SECONDS
        aeval(clean_analyst_code(code))

        if len(aeval.error) > 0:
            err_msg = str(aeval.error[0].get_error()[1])
            raise Exception(f"asteval error: {err_msg}")

        output = output_buffer.getvalue()
        result = aeval.symtable.get("result")

        # If result is a DataFrame or Series, convert to something readable
        if isinstance(result, (pd.DataFrame, pd.Series)):
            result_str = result.to_string()
        else:
            result_str = str(result)

        full_res = result_str
        if output:
            full_res = f"Output:\n{output}\nResult:\n{result_str}"

        return {
            "success": True,
            "result": full_res,
            "raw_result": result
        }
    except Exception as e:
        logger.error(f"Execution error: {e}\n{traceback.format_exc()}")
        return {
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }
