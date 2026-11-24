import hashlib
import json
import logging
import time
from typing import Optional
from jobpilot.core.config import settings
from jobpilot.core.db import (
    get_cached_llm_response,
    set_cached_llm_response,
    record_llm_usage,
    get_today_llm_usage,
    log_event
)
from jobpilot.core.budget import budget_governor, BudgetExceededError, key_rotator

logger = logging.getLogger("jobpilot.llm")

# Global pacing state
_last_live_call_timestamp: float = 0.0


def _compute_hash(text: str, json_mode: bool) -> str:
    key = f"{text.strip()}__json={json_mode}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


def generate(
    prompt: str,
    json_mode: bool = False,
    max_retries: int = 2,
    backoff_base: float = 2.0,
    run_id: Optional[int] = None,
    outreach_id: Optional[int] = None,
    stage: str = "generate",
    max_output_tokens: Optional[int] = None
) -> str:
    """
    Unified LLM call with strict anti-waste guardrails:
    1. Caches responses by SHA-256 in SQLite (0 tokens).
    2. Enforces daily request and token budgets aligned to Pacific midnight.
    3. Paces requests with min_seconds_between_calls (< 15 RPM).
    4. Truncates overly long prompt input.
    5. Enforces max_output_tokens limit to prevent token waste.
    6. Tracks daily token consumption in llm_budget and audits in llm_calls.
    7. Automatic fallback between flash models.
    """
    max_chars = settings.llm_max_input_characters
    if len(prompt) > max_chars + 1000:
        logger.info("Prompt exceeded %d chars; trimming boilerplate to conserve tokens.", max_chars)
        prompt = prompt[:max_chars] + "\n[...trimmed remainder to conserve token quota...]"

    prompt_hash = _compute_hash(prompt, json_mode)

    # 1. SQLite Cache (Zero token cost)
    cached = get_cached_llm_response(prompt_hash)
    if cached is not None:
        logger.debug("LLM cache hit for hash: %s", prompt_hash[:10])
        budget_governor.record_spend(
            model="cache",
            prompt_tokens=0,
            completion_tokens=0,
            run_id=run_id,
            outreach_id=outreach_id,
            stage=stage,
            cached=True
        )
        return cached

    # 2. Check API Key
    available_keys = key_rotator.keys
    if not available_keys:
        raise RuntimeError("GEMINI_API_KEY is missing or invalid in .env. LLM generation requires a valid Gemini API key.")

    primary_model = settings.gemini_model or "gemini-2.0-flash"

    # 3. Check Daily Token & Request Quota (Governor Pre-flight with Pacific midnight reset)
    can_proceed, reason = budget_governor.check_preflight(
        model=primary_model,
        estimated_prompt_tokens=_estimate_tokens(prompt),
        estimated_completion_tokens=max_output_tokens or 500
    )
    if not can_proceed:
        msg = f"[QUOTA GUARD] {reason}"
        logger.error(msg)
        log_event("llm_guard", msg, level="ERROR")
        raise BudgetExceededError(msg)

    # 4. Pacing Rate Limiter
    budget_governor.pace_call()

    # 5. Gemini API invocation
    import google.generativeai as genai
    from google.api_core import exceptions

    active_key = key_rotator.get_current_key()
    genai.configure(api_key=active_key)
    candidate_models = []
    for m in [primary_model, "gemini-2.0-flash", "gemini-2.5-flash", "gemini-1.5-flash"]:
        if m and m not in candidate_models:
            candidate_models.append(m)

    last_error: Optional[Exception] = None

    for model_name in candidate_models:
        generation_config = {}
        if json_mode:
            generation_config["response_mime_type"] = "application/json"
        if max_output_tokens:
            generation_config["max_output_tokens"] = max_output_tokens

        for attempt in range(max_retries + 1):
            try:
                model = genai.GenerativeModel(model_name=model_name, generation_config=generation_config)
                response = model.generate_content(prompt)

                text = response.text.strip()
                if not text:
                    raise ValueError(f"Gemini returned an empty response from model {model_name}")

                # Record tokens in budget and legacy usage
                prompt_tok = _estimate_tokens(prompt)
                comp_tok = _estimate_tokens(text)
                est_tokens = prompt_tok + comp_tok
                record_llm_usage(call_type="generate", tokens_used=est_tokens)

                budget_governor.record_spend(
                    model=model_name,
                    prompt_tokens=prompt_tok,
                    completion_tokens=comp_tok,
                    run_id=run_id,
                    outreach_id=outreach_id,
                    stage=stage,
                    cached=False
                )

                # Cache response
                set_cached_llm_response(prompt_hash, text)
                return text

            except (exceptions.ResourceExhausted, exceptions.TooManyRequests) as e:
                last_error = e
                # Automatic failover: switch to next API key immediately
                if len(available_keys) > 1:
                    new_key = key_rotator.rotate_key(reason=f"Quota exhausted (429) on model {model_name}")
                    genai.configure(api_key=new_key)
                    logger.info("Switched to rotated Gemini API key (%s). Retrying call...", key_rotator.mask_key(new_key))
                    continue

                wait_sec = backoff_base ** (attempt + 1)
                logger.warning("Quota exhausted on %s (attempt %d). Waiting %.1fs...", model_name, attempt + 1, wait_sec)
                time.sleep(wait_sec)
            except Exception as e:
                last_error = e
                logger.error("LLM generation error on %s: %s", model_name, str(e))
                break

    raise RuntimeError(f"All candidate Gemini models failed. Last error: {last_error}")


