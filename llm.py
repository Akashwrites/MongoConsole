"""Talks to LLM providers (Groq, Gemini) and turns responses into a JSON dict.

Performance note: this uses one shared httpx.AsyncClient for the whole app
instead of a new `requests.post(...)` per call, so most requests reuse a
warm connection instead of paying a fresh TCP handshake.
"""
import json
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import HTTPException

from config import (
    LLM_PROVIDER,
    GROQ_API_KEY,
    GROQ_BASE_URL,
    GROQ_MODEL,
    GROQ_TIMEOUT,
    GEMINI_API_KEY,
    GEMINI_BASE_URL,
    GEMINI_MODEL,
    GEMINI_TIMEOUT,
)

_groq_client = httpx.AsyncClient(
    timeout=GROQ_TIMEOUT,
    limits=httpx.Limits(max_keepalive_connections=5, keepalive_expiry=5.0),
    transport=httpx.AsyncHTTPTransport(retries=1),
)

_gemini_client = httpx.AsyncClient(
    timeout=GEMINI_TIMEOUT,
    limits=httpx.Limits(max_keepalive_connections=5, keepalive_expiry=5.0),
    transport=httpx.AsyncHTTPTransport(retries=1),
)

# ---------------------------------------------------------------------------
# Runtime provider/model selection.
# ---------------------------------------------------------------------------
_state_lock = threading.Lock()
_runtime = {
    "provider": LLM_PROVIDER if LLM_PROVIDER in ("groq", "gemini") else "groq",
    "groq_model": GROQ_MODEL,
    "gemini_model": GEMINI_MODEL,
}

def get_active() -> Dict[str, str]:
    with _state_lock:
        provider = _runtime["provider"]
        model = _runtime[f"{provider}_model"]
        return {"provider": provider, "model": model}

def set_active(provider: str, model: Optional[str] = None) -> Dict[str, str]:
    provider = (provider or "").strip().lower()
    if provider not in ("groq", "gemini"):
        raise HTTPException(status_code=400, detail=f"Unknown provider: {provider!r}. Must be 'groq' or 'gemini'.")
    with _state_lock:
        _runtime["provider"] = provider
        if model:
            _runtime[f"{provider}_model"] = model
    return get_active()

async def _call_groq(system_prompt: str, user_prompt: str, model: Optional[str] = None) -> str:
    model = model or GROQ_MODEL
    if not GROQ_API_KEY:
        raise HTTPException(status_code=500, detail="GROQ_API_KEY is not set.")
    try:
        resp = await _groq_client.post(
            f"{GROQ_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0,
            },
        )
        resp.raise_for_status()
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail=f"Groq didn't respond within {GROQ_TIMEOUT:.0f}s.")
    except httpx.HTTPStatusError as e:
        detail = e.response.text
        try:
            detail = e.response.json().get("error", {}).get("message", detail)
        except ValueError:
            pass
        if e.response.status_code == 401:
            detail = f"Groq rejected API key: {detail}"
        raise HTTPException(status_code=502, detail=f"Groq failed: {detail}")
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Could not reach Groq: {e}")

    data = resp.json()
    return data.get("choices", [{}])[0].get("message", {}).get("content", "")

async def _call_gemini(system_prompt: str, user_prompt: str, model: Optional[str] = None) -> str:
    model = model or GEMINI_MODEL
    if not GEMINI_API_KEY:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY is not set.")
    try:
        resp = await _gemini_client.post(
            f"{GEMINI_BASE_URL}/models/{model}:generateContent?key={GEMINI_API_KEY}",
            json={
                "system_instruction": {"parts": {"text": system_prompt}},
                "contents": [{"parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0,
                }
            }
        )
        resp.raise_for_status()
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail=f"Gemini didn't respond within {GEMINI_TIMEOUT:.0f}s.")
    except httpx.HTTPStatusError as e:
        detail = e.response.text
        try:
            detail = e.response.json().get("error", {}).get("message", detail)
        except ValueError:
            pass
        raise HTTPException(status_code=502, detail=f"Gemini failed: {detail}")
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Could not reach Gemini: {e}")

    data = resp.json()
    try:
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError):
        raise HTTPException(status_code=502, detail=f"Gemini returned unexpected format: {data}")

async def call_llm(system_prompt: str, user_prompt: str) -> str:
    active = get_active()
    if active["provider"] == "groq":
        return await _call_groq(system_prompt, user_prompt, model=active["model"])
    return await _call_gemini(system_prompt, user_prompt, model=active["model"])

async def probe_groq() -> Tuple[bool, List[str]]:
    if not GROQ_API_KEY:
        return False, [GROQ_MODEL]
    return True, [GROQ_MODEL]

async def probe_gemini() -> Tuple[bool, List[str]]:
    if not GEMINI_API_KEY:
        return False, [GEMINI_MODEL]
    return True, [GEMINI_MODEL]

def extract_json(text: str) -> Dict[str, Any]:
    text = text.strip()
    text = re.sub(r"^```(json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise ValueError(f"Model did not return JSON:\n{text}")
        return json.loads(match.group(0))

async def close_http_client() -> None:
    await _groq_client.aclose()
    await _gemini_client.aclose()