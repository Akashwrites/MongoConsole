"""
Mongo Console — natural language -> MongoDB query, via a local Ollama model.

Flow:
  1. Browser sends a plain-English question (+ which database to target) to
     POST /api/query
  2. We describe that DB's collections/fields to Ollama and ask it to
     respond with ONE JSON query object (find / aggregate / count / distinct,
     or a write: create_collection / insert_many / update_many / delete_many)
  3a. Read queries are validated + run against MongoDB immediately.
  3b. Write queries are NOT run yet — we hand the parsed query back to the
      browser as a preview. For update_many/delete_many we additionally run
      a read-only lookup of exactly which documents the filter matches, so
      the user can see the blast radius before committing. Only when the
      user clicks "Confirm & run" does the browser POST that exact query to
      /api/execute, which is what actually performs it.
  4. We return both the generated query and the results, so the user can
     see exactly what ran (nothing is hidden or auto-applied silently)

Safety notes (read this before pointing it at a real database) — see
safety.py and query_engine.py for the actual enforcement:
  - Reads run immediately; writes always require an explicit confirm click.
  - update_many only accepts a fixed allowlist of update operators.
  - delete_many refuses an empty filter.
  - update_many/delete_many are capped at MAX_WRITE_DOCS matched documents.
  - $where/$function/$accumulator/$expr/$merge/$out are blocked everywhere.
  - Results/inserts are capped (MAX_RESULTS / MAX_INSERT_DOCS).
  - The LLM's output is parsed as JSON and mapped to specific pymongo
    calls — never eval()'d or passed to the database as a raw string.
  - Only databases that already exist on the server are reachable, and
    admin/local/config are always off-limits.

This module is intentionally just routing glue — see:
  config.py        constants / env vars
  db.py            Mongo connection, db/collection resolution, cached schema
  llm.py           Ollama client + JSON extraction
  prompts.py       system prompt text
  safety.py        operator blocklist/allowlist, JSON-safe conversion
  query_engine.py  run_query / build_affected_preview / execute_write
"""
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional
import json
import re

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pymongo.database import Database
from pymongo.errors import PyMongoError

from config import (
    DEFAULT_MONGO_DB,
    LLM_PROVIDER,
    GROQ_MODEL,
    GEMINI_MODEL,
    ALLOWED_OPERATIONS,
    WRITE_OPERATIONS,
    DESTRUCTIVE_OPERATIONS,
    MAX_LLM_ATTEMPTS,
)
from db import client, get_db, get_schema, get_detailed_schema, _RESERVED_DB_NAMES
from llm import (
    call_llm,
    extract_json,
    close_http_client,
    get_active,
    set_active,
    probe_groq,
    probe_gemini,
)
from prompts import build_system_prompt
from query_engine import run_query, build_affected_preview, execute_write
from query_validate import validate_query
from safety import to_jsonable


SWITCH_DB_SENTINEL = "Use the database selector in the top bar to see and switch between databases."

# Catches phrasing like "create a new db called new", "make a database
# named orders", "db called 'shop'". Used only as a guard against the LLM
# misfiring the switch-database sentinel when the user actually named a
# database — never used to build the query itself, just to force a retry
# with the name spelled out for the model.
_NAMED_DATABASE_RE = re.compile(
    r"\b(?:database|db)\b\s+(?:called|named)\s+['\"]?([A-Za-z0-9_-]{1,64})['\"]?",
    re.IGNORECASE,
)


def _explicitly_named_database(prompt: str) -> Optional[str]:
    match = _NAMED_DATABASE_RE.search(prompt)
    return match.group(1) if match else None


class QueryRequest(BaseModel):
    prompt: str
    database: Optional[str] = None


class ExecuteRequest(BaseModel):
    query: Dict[str, Any]
    database: Optional[str] = None


class SelectLLMRequest(BaseModel):
    provider: str
    model: Optional[str] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await close_http_client()


app = FastAPI(title="Mongo Console", lifespan=lifespan)


@app.get("/")
def root():
    return FileResponse("static/index.html")



@app.get("/favicon.ico", include_in_schema=False)
def favicon_ico():
    return FileResponse("static/favicon.svg", media_type="image/svg+xml")




@app.get("/api/databases")
def list_databases():
    try:
        names = [n for n in client.list_database_names() if n.lower() not in _RESERVED_DB_NAMES]
    except PyMongoError as e:
        raise HTTPException(status_code=502, detail=f"Could not list databases: {e}")
    if DEFAULT_MONGO_DB not in names:
        names.insert(0, DEFAULT_MONGO_DB)  # not created yet, but still selectable/creatable
    return {"databases": names, "default": DEFAULT_MONGO_DB}


@app.get("/api/schema")
def get_database_schema(db: Optional[str] = Query(default=None)):
    """Returns collections, document counts, and field definitions for the VS Code style explorer."""
    target_db = get_db(db)
    return get_detailed_schema(target_db)



async def _generate_query(db: Database, prompt: str) -> Dict[str, Any]:
    """Ask Ollama for a query; if the answer doesn't parse or fails
    validation, send the concrete problem back to the model and ask it to
    fix just that, up to MAX_LLM_ATTEMPTS total tries. This is what lets an
    oddly-phrased or "twisted" request still land on a working query most
    of the time, instead of failing on whatever the model's first guess
    happened to be.
    """
    _, schema_summary = get_schema(db)
    system_prompt = build_system_prompt(schema_summary)

    user_message = prompt
    query: Dict[str, Any] = {}
    error: Optional[str] = None

    for _ in range(MAX_LLM_ATTEMPTS):
        raw = await call_llm(system_prompt, user_message)

        try:
            query = extract_json(raw)
        except ValueError as e:
            error = str(e)
            user_message = (
                f"Original request: {prompt}\n\n"
                f"Your last reply wasn't valid JSON ({error}). "
                "Reply again with ONLY the corrected JSON object — no commentary, no markdown fences."
            )
            continue

        # Validate against whichever database the model actually targeted
        # (it may have named a different/new one — see the "database" field).
        check_db = get_db(query["database"]) if query.get("database") else db
        error = validate_query(check_db, query)

        # Defense in depth: smaller local models sometimes fire the
        # switch-database sentinel even when the user clearly named a
        # database to create/target (e.g. "create a new db called new").
        # validate_query() considers that a "valid" (operation=None) reply,
        # so catch it here rather than trusting the model's classification.
        if (
            error is None
            and query.get("operation") is None
            and query.get("error") == SWITCH_DB_SENTINEL
        ):
            named = _explicitly_named_database(prompt)
            if named:
                error = (
                    f"You replied with the switch-database sentinel, but the user's "
                    f"request explicitly names a database: '{named}'. That is NOT the "
                    f"switch-database case. Set \"database\": \"{named}\", pick "
                    "create_collection or insert_many, and set \"error\" to null."
                )

        if error is None:
            return query

        user_message = (
            f"Original request: {prompt}\n\n"
            f"Your last answer was: {json.dumps(query)}\n"
            f"That doesn't work: {error}\n"
            "Reply again with ONLY a corrected JSON object that fixes this — keep everything else the same."
        )

    # Ran out of attempts — surface the last concrete error rather than a
    # generic failure, and make sure the shape is still safe to inspect.
    query["error"] = query.get("error") or error or "Could not produce a valid query for this request."
    query.setdefault("collection", None)
    query.setdefault("operation", None)
    return query


def _build_drop_db_preview(db: Database) -> Dict[str, Any]:
    """Build an affected-documents preview for drop_database: show every
    collection in the database and how many documents each contains."""
    try:
        collections = sorted(db.list_collection_names())
        sample = [
            {"collection": name, "documents": db[name].estimated_document_count()}
            for name in collections
        ]
        total = sum(row["documents"] for row in sample)
        return {
            "affected_count": total,
            "affected_sample": to_jsonable(sample),
        }
    except PyMongoError as e:
        return {"affected_count": 0, "affected_sample": [], "affected_error": str(e)}


@app.post("/api/query")
async def api_query(req: QueryRequest):
    if not req.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt is empty.")

    db = get_db(req.database)
    query = await _generate_query(db, req.prompt)

    if not query.get("collection") and query.get("operation") not in ("list_collections", "drop_database"):
        raise HTTPException(
            status_code=400,
            detail=query.get("error") or "The model couldn't map this question to your data.",
        )

    # The model can name a different (or brand-new) database explicitly —
    # e.g. "create a database called hospital and add some data" — in which
    # case we operate on that database instead of whatever's selected in the
    # dropdown. get_db() re-validates the name either way.
    target_db = get_db(query["database"]) if query.get("database") else db

    operation = query.get("operation")

    if operation in WRITE_OPERATIONS:
        # Preview only — nothing is written until the user confirms via /api/execute.
        preview: Dict[str, Any] = {"query": query, "requires_confirmation": True}
        if operation == "drop_database":
            preview.update(_build_drop_db_preview(target_db))
        elif operation in DESTRUCTIVE_OPERATIONS:
            preview.update(build_affected_preview(target_db, query))
        return preview

    if operation in ALLOWED_OPERATIONS:
        results = run_query(target_db, query)
        return {"query": query, "results": to_jsonable(results), "requires_confirmation": False}

    raise HTTPException(status_code=400, detail=f"Operation not allowed: {operation}")


@app.post("/api/execute")
def api_execute(req: ExecuteRequest):
    """Runs a write the user has explicitly confirmed. Takes the exact query
    object the browser showed the user — nothing is re-interpreted here."""
    # Honor a database named inside the query itself (set when the user
    # asked to create/target a specific database) over the dropdown value,
    # so confirming a "create a database called X" preview actually writes
    # into X rather than whatever's currently selected.
    db = get_db(req.query.get("database") or req.database)
    result = execute_write(req.query, db)
    return result


@app.get("/api/health")
async def health(db: Optional[str] = Query(default=None)):
    mongo_ok = True
    try:
        client.admin.command("ping")
    except PyMongoError:
        mongo_ok = False

    active = get_active()
    if active["provider"] == "groq":
        llm_ok, _ = await probe_groq()
    else:
        llm_ok, _ = await probe_gemini()

    db_name = (db or DEFAULT_MONGO_DB).strip() or DEFAULT_MONGO_DB
    return {
        "mongo_ok": mongo_ok,
        "ollama_ok": llm_ok,  # kept for backwards compat; reflects whichever provider is active
        "llm_ok": llm_ok,     # explicit alias so the frontend doesn't break if "ollama_ok" is ever removed
        "llm_provider": active["provider"],
        "model": active["model"],
        "db": db_name,
    }


@app.get("/api/llm/status")
async def llm_status():
    """Everything the model-switcher UI needs: which provider/model is
    currently active, plus which models are actually available on each
    backend right now (so the dropdown only offers things that'll work)."""
    active = get_active()
    groq_ok, groq_models = await probe_groq()
    gemini_ok, gemini_models = await probe_gemini()
    return {
        "active_provider": active["provider"],
        "active_model": active["model"],
        "groq": {"reachable": groq_ok, "models": groq_models, "default_model": GROQ_MODEL},
        "gemini": {"reachable": gemini_ok, "models": gemini_models, "default_model": GEMINI_MODEL},
    }


@app.post("/api/llm/select")
def llm_select(req: SelectLLMRequest):
    """Switches the active provider/model in memory — takes effect on the
    very next /api/query call, no restart needed. Not persisted to disk:
    a server restart falls back to LLM_PROVIDER/OLLAMA_MODEL/GROQ_MODEL
    from the environment/.env."""
    active = set_active(req.provider, req.model)
    return {"active_provider": active["provider"], "active_model": active["model"]}


app.mount("/static", StaticFiles(directory="static"), name="static")