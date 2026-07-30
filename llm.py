"""Talks to Ollama and turns its response into a JSON dict.

Performance note: this uses one shared httpx.AsyncClient for the whole app
instead of a new `requests.post(...)` per call, so most requests reuse a
warm connection instead of paying a fresh TCP handshake. The catch with any
reused connection is that it can go stale — Ollama (or the OS) can close an
idle socket without telling the client — so two things guard against that:
`keepalive_expiry` proactively drops idle connections before they're likely
to have gone stale, and `retries=1` on the transport makes httpx silently
open a fresh connection and retry once if it hits a stale one anyway,
instead of surfacing a spurious "could not reach Ollama" error.
"""
import json
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import HTTPException

from config import (
    OLLAMA_URL,
    OLLAMA_MODEL,
    OLLAMA_TIMEOUT,
    LLM_PROVIDER,
    GROQ_API_KEY,
    GROQ_BASE_URL,
    GROQ_MODEL,
    GROQ_TIMEOUT,
)

# One shared client per backend, each with its own timeout — a hosted API
# (Groq) and a locally-loading model (Ollama) have very different latency
# profiles, so they shouldn't share a timeout.
_ollama_client = httpx.AsyncClient(
    timeout=OLLAMA_TIMEOUT,
    limits=httpx.Limits(max_keepalive_connections=5, keepalive_expiry=5.0),
    transport=httpx.AsyncHTTPTransport(retries=1),
)

_groq_client = httpx.AsyncClient(
    timeout=GROQ_TIMEOUT,
    limits=httpx.Limits(max_keepalive_connections=5, keepalive_expiry=5.0),
    transport=httpx.AsyncHTTPTransport(retries=1),
)

# ---------------------------------------------------------------------------
# Runtime provider/model selection. LLM_PROVIDER/OLLAMA_MODEL/GROQ_MODEL from
# config.py are only the *startup defaults* (from env/.env) — the frontend's
# model switcher calls set_active() to change this in memory, no restart
# needed. This resets to the .env defaults whenever the server restarts;
# it's intentionally not persisted back to disk.
# ---------------------------------------------------------------------------
_state_lock = threading.Lock()
_runtime = {
    "provider": LLM_PROVIDER if LLM_PROVIDER in ("ollama", "groq") else "ollama",
    "ollama_model": OLLAMA_MODEL,
    "groq_model": GROQ_MODEL,
}


def get_active() -> Dict[str, str]:
    with _state_lock:
        provider = _runtime["provider"]
        model = _runtime["ollama_model"] if provider == "ollama" else _runtime["groq_model"]
        return {"provider": provider, "model": model}


def set_active(provider: str, model: Optional[str] = None) -> Dict[str, str]:
    provider = (provider or "").strip().lower()
    if provider not in ("ollama", "groq"):
        raise HTTPException(status_code=400, detail=f"Unknown provider: {provider!r}. Must be 'ollama' or 'groq'.")
    with _state_lock:
        _runtime["provider"] = provider
        if model:
            if provider == "ollama":
                _runtime["ollama_model"] = model
            else:
                _runtime["groq_model"] = model
    return get_active()


async def _call_ollama(system_prompt: str, user_prompt: str, model: Optional[str] = None) -> str:
    model = model or OLLAMA_MODEL
    try:
        resp = await _ollama_client.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "stream": False,
                "format": "json",
            },
        )
        resp.raise_for_status()
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail=(
                f"Ollama at {OLLAMA_URL} didn't respond within {OLLAMA_TIMEOUT:.0f}s. "
                f"If '{model}' just started loading (check with `ollama ps`), "
                "wait for it to warm up and try again — or raise OLLAMA_TIMEOUT."
            ),
        )
    except httpx.HTTPError as e:
        raise HTTPException(
            status_code=502,
            detail=(
                f"Could not reach Ollama at {OLLAMA_URL} (is `ollama serve` "
                f"running and is model '{model}' pulled?): {e}"
            ),
        )
    return resp.json().get("message", {}).get("content", "")


async def _call_groq(system_prompt: str, user_prompt: str, model: Optional[str] = None) -> str:
    model = model or GROQ_MODEL
    if not GROQ_API_KEY:
        raise HTTPException(
            status_code=500,
            detail=(
                "LLM_PROVIDER is set to 'groq' but GROQ_API_KEY is not set. "
                "Export it as an environment variable (or put it in .env) before starting the server: "
                "GROQ_API_KEY=\"gsk_...\""
            ),
        )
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
        raise HTTPException(
            status_code=504,
            detail=f"Groq at {GROQ_BASE_URL} didn't respond within {GROQ_TIMEOUT:.0f}s.",
        )
    except httpx.HTTPStatusError as e:
        # Surface Groq's own error body (rate limit, bad key, bad model
        # name, etc.) instead of a generic message — much faster to debug.
        try:
            detail = e.response.json().get("error", {}).get("message", e.response.text)
        except ValueError:
            detail = e.response.text
        status = e.response.status_code
        if status == 401:
            detail = f"Groq rejected the API key (401): {detail}. Check GROQ_API_KEY."
        raise HTTPException(status_code=502, detail=f"Groq request failed ({status}): {detail}")
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Could not reach Groq at {GROQ_BASE_URL}: {e}")

    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise HTTPException(status_code=502, detail=f"Groq returned no choices: {data}")
    return choices[0].get("message", {}).get("content", "")


async def call_llm(system_prompt: str, user_prompt: str) -> str:
    """Dispatches to whichever backend + model is currently active (see
    get_active()/set_active() above) — not just the .env default."""
    active = get_active()
    if active["provider"] == "groq":
        return await _call_groq(system_prompt, user_prompt, model=active["model"])
    return await _call_ollama(system_prompt, user_prompt, model=active["model"])


# Backwards-compatible alias — app.py currently imports call_ollama.
call_ollama = call_llm


async def probe_ollama() -> Tuple[bool, List[str]]:
    """Returns (reachable, available_model_names). Restricted to OLLAMA_MODEL for two-model dropdown limit."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            resp = await c.get(f"{OLLAMA_URL}/api/tags")
            resp.raise_for_status()
            return True, [OLLAMA_MODEL]
    except httpx.HTTPError:
        return False, [OLLAMA_MODEL]


async def probe_groq() -> Tuple[bool, List[str]]:
    """Returns (reachable, available_model_ids). Restricted to GROQ_MODEL for two-model dropdown limit."""
    if not GROQ_API_KEY:
        return False, [GROQ_MODEL]
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            resp = await c.get(
                f"{GROQ_BASE_URL}/models",
                headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
            )
            resp.raise_for_status()
            return True, [GROQ_MODEL]
    except httpx.HTTPError:
        return False, [GROQ_MODEL]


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
    await _ollama_client.aclose()
    await _groq_client.aclose()