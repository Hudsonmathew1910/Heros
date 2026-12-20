
import concurrent.futures
from backend import trace
from backend.hero_model import ProviderError, ModelError

def run_fast_route(
    baymax_instance,
    text: str,
    max_tokens: int,
    task: str = "text_chat",
    fallback_key: str = "fallback"
) -> str:
    baymax_instance._log_initial_steps(task)
    
    is_router = "CRITICAL INSTRUCTION: If the user's query requires current" in text
    
    from django.conf import settings
    env_gemini = getattr(settings, "GEMINI_API_KEY", None)
    env_or = getattr(settings, "OPENROUTER_API_KEY", None)
    env_groq = getattr(settings, "GROQ_API_KEY", None)
    
    user_gemini = baymax_instance.gemini_key or (baymax_instance.gemini_keys[0] if hasattr(baymax_instance, 'gemini_keys') and baymax_instance.gemini_keys else None)
    user_or = baymax_instance.openrouter_key
    user_groq = baymax_instance.groq_key
    
    list_gemini = baymax_instance.models.get("fallback_with_gemini", [])
    list_or = baymax_instance.models.get(fallback_key, [])
    list_groq = baymax_instance.models.get("fallback_with_groq", [])
    
    # In fast mode, we have parallel groups
    # Group 1: User APIs
    # Group 2: Env APIs
    # Group 3: Env APIs (retry)
    
    groups = [
        [
            ("gemini", list_gemini, user_gemini, "USER"),
            ("openrouter", list_or, user_or, "USER"),
            ("groq", list_groq, user_groq, "USER")
        ],
        [
            ("gemini", list_gemini, env_gemini, "ENV"),
            ("openrouter", list_or, env_or, "ENV"),
            ("groq", list_groq, env_groq, "ENV")
        ],
        [
            ("gemini", list_gemini, env_gemini, "ENV"),
            ("openrouter", list_or, env_or, "ENV"),
            ("groq", list_groq, env_groq, "ENV")
        ]
    ]
    
    stream = getattr(baymax_instance, 'stream', None)
    stream_args = {"stream_round": stream.new_round()} if stream else {}

    call = trace.AiCall(
        (trace.ROUTER if is_router else trace.FINAL) + " (fast mode: the providers race)")

    def run_provider(provider, models, api_key, key_type):
        if not api_key or not models:
            raise Exception(f"No key or models for {provider}")
        
        # We try models sequentially inside the parallel provider thread
        for model in models:
            call.trying(provider, model, baymax_instance._whose_key(provider, key_type))
            try:
                res = baymax_instance._call(model, text, max_tokens, task, None, provider, api_key, **stream_args)
                if res:
                    call.won(res)
                    return res
                call.failed("empty answer", 200)
            except ModelError as e:
                call.failed(e)
                continue
            except ProviderError as e:
                call.failed(e)
                break
            except Exception as e:
                call.failed(str(e) or type(e).__name__)
                raise
        raise Exception(f"All models failed for {provider}")
    
    for group in groups:
        futures = []
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=3)
        valid_tasks = 0
        for provider, models, api_key, key_type in group:
            if api_key and models:
                valid_tasks += 1
                futures.append(executor.submit(run_provider, provider, models, api_key, key_type))
                
        if valid_tasks == 0:
            continue
            
        
        winner_res = None
        for future in concurrent.futures.as_completed(futures):
            try:
                res = future.result()
                if res and not winner_res:
                    winner_res = res
                    baymax_instance.failed = False
                    # Shutdown executor immediately without waiting for others
                    executor.shutdown(wait=False, cancel_futures=True)
                    return winner_res
            except Exception as e:
                pass
                
        # If we got here, all futures in this group failed
        
    call.gave_up()
    baymax_instance.failed = True
    return "All fast models failed. Please try again later."
