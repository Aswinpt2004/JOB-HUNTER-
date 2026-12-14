"""Gemini client over plain REST: response cache, daily cap, pacing, key rotation, model fallback.

Every caller must cope with LLMUnavailable: the pipeline has a deterministic fallback for each step.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any

import httpx

from . import db
from .config import settings

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class LLMUnavailable(RuntimeError):
    """No key, daily cap reached, or every key/model failed."""


_pace_lock = threading.Lock()
_last_call = 0.0
_key_index = 0
_exhausted: dict[str, float] = {}   # "key|model" -> unix time when we may retry


def available() -> bool:
    return bool(settings().gemini_keys)


def _pace() -> None:
    global _last_call
    gap = float(settings().get("llm.min_seconds_between_calls", 4.0))
    with _pace_lock:
        wait = _last_call + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()


def generate(prompt: str, *, json_mode: bool = False, max_tokens: int = 1024,
             temperature: float = 0.4, use_cache: bool = True) -> str:
    keys = settings().gemini_keys
    if not keys:
        raise LLMUnavailable("No GEMINI_API_KEY in .env")

    cache_key = hashlib.sha256(f"{json_mode}|{max_tokens}|{temperature}|{prompt}".encode()).hexdigest()
    if use_cache:
        hit = db.llm_cache_get(cache_key)
        if hit is not None:
            try:
                if json_mode:
                    parse_json(hit)
                return hit
            except (ValueError, json.JSONDecodeError):
                pass   # a broken cached answer: ask again

    cap = int(settings().get("llm.max_calls_per_day", 200))
    if db.llm_calls_today() >= cap:
        raise LLMUnavailable(f"Daily LLM cap reached ({cap} calls)")

    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
    }
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"

    global _key_index
    last_err = "unknown"
    for model in settings().llm_models:
        # Gemini 3.x "thinks" by default and the thoughts count against maxOutputTokens, which truncates
        # JSON. Ask for minimal thinking; fall back to no thinkingConfig for models that reject it.
        thinking: dict[str, Any] | None = {"thinkingLevel": "minimal"}
        for attempt in range(len(keys) + 2):
            key = keys[(_key_index + attempt) % len(keys)]
            slot = f"{key}|{model}"
            if _exhausted.get(slot, 0) > time.time():
                continue
            req = json.loads(json.dumps(body))
            if thinking:
                req["generationConfig"]["thinkingConfig"] = thinking
            _pace()
            try:
                r = httpx.post(API.format(model=model), params={"key": key}, json=req, timeout=90)
            except httpx.HTTPError as e:
                last_err = f"{model}: network error {e}"
                continue
            if r.status_code == 400 and thinking and "invalid argument" in r.text.lower():
                thinking = None
                continue
            if r.status_code == 429:
                _exhausted[slot] = time.time() + 15 * 60
                last_err = f"{model}: quota exhausted on key #{(_key_index + attempt) % len(keys) + 1}"
                db.llm_record(model, False)
                continue
            if r.status_code == 404:
                last_err = f"{model}: model not available"
                break   # next model
            if r.status_code in (500, 503):
                last_err = f"{model}: overloaded (HTTP {r.status_code})"
                time.sleep(3 + 4 * attempt)
                if attempt >= 1:
                    break   # next model
                continue
            if r.status_code != 200:
                last_err = f"{model}: HTTP {r.status_code} {r.text[:200]}"
                db.llm_record(model, False)
                continue
            payload = r.json()
            text = _extract_text(payload)
            finish = ((payload.get("candidates") or [{}])[0]).get("finishReason")
            db.llm_record(model, bool(text))
            if not text or finish == "MAX_TOKENS":
                last_err = f"{model}: {'truncated' if text else 'empty'} response ({finish})"
                break   # same prompt will behave the same on this model
            if json_mode:
                try:
                    parse_json(text)
                except (ValueError, json.JSONDecodeError):
                    last_err = f"{model}: returned invalid JSON"
                    break
            _key_index = (_key_index + attempt) % len(keys)
            if use_cache:
                db.llm_cache_put(cache_key, text)
            return text
    raise LLMUnavailable(last_err)


def generate_json(prompt: str, **kw: Any) -> Any:
    text = generate(prompt, json_mode=True, **kw)
    return parse_json(text)


def _extract_text(payload: dict[str, Any]) -> str:
    parts = []
    for cand in payload.get("candidates", [])[:1]:
        for part in (cand.get("content") or {}).get("parts", []):
            if "text" in part and not part.get("thought"):
                parts.append(part["text"])
    return "".join(parts).strip()


def parse_json(text: str) -> Any:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise
