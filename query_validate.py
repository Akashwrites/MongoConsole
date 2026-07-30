"""Checks whether a parsed query dict looks executable, WITHOUT running it.

This exists so the LLM retry loop (see app.py) can tell a bad answer from a
good one and hand the model a concrete reason to fix it, rather than only
finding out something's wrong after showing it to the user. The actual
rules mirror query_engine.py / safety.py exactly — this file never
duplicates the enforcement logic, it just calls the same scrub() and
resolve_collection() checks and turns any HTTPException into a plain
string instead of raising.
"""
from typing import Any, Dict, Optional

from fastapi import HTTPException
from pymongo.database import Database

from config import ALLOWED_OPERATIONS, WRITE_OPERATIONS
from db import resolve_collection, unknown_collection_message, _VALID_COLLECTION_NAME
from safety import scrub, ALLOWED_UPDATE_OPERATORS

NEW_COLLECTION_OPERATIONS = {"create_collection", "insert_many"}


def _scrub_message(obj: Any) -> Optional[str]:
    try:
        scrub(obj)
    except HTTPException as e:
        return str(e.detail)
    return None


def validate_query(db: Database, query: Dict[str, Any]) -> Optional[str]:
    """Returns None if the query looks safe to run, else a short message
    describing what's wrong (fed back to the model to try again)."""
    operation = query.get("operation")

    if operation is None:
        # The model deliberately gave up and filled in its own "error" —
        # nothing for us to retry against.
        return None

    if operation == "list_collections":
        return None

    if operation == "drop_database":
        # drop_database doesn't target a collection; it targets a whole database.
        # The database name comes from query["database"] (or defaults to the
        # currently selected one in app.py), so nothing extra to validate here.
        return None

    if operation not in (ALLOWED_OPERATIONS | WRITE_OPERATIONS):
        return f"'{operation}' is not a valid operation."

    collection = query.get("collection")
    if not collection:
        return "A 'collection' is required for this operation."

    if operation in NEW_COLLECTION_OPERATIONS:
        if not _VALID_COLLECTION_NAME.match(collection):
            return "Invalid collection name — use only letters, digits, underscores, dots, or hyphens."
    else:
        if resolve_collection(db, collection) is None:
            return unknown_collection_message(db, collection)

    if operation in ("find", "count"):
        msg = _scrub_message(query.get("filter") or {})
        if msg:
            return msg

    elif operation == "distinct":
        if not query.get("field"):
            return "distinct requires a 'field'."
        msg = _scrub_message(query.get("filter") or {})
        if msg:
            return msg

    elif operation == "aggregate":
        msg = _scrub_message(query.get("pipeline") or [])
        if msg:
            return msg

    elif operation == "insert_many":
        documents = query.get("documents")
        if not isinstance(documents, list) or not documents:
            return "insert_many requires a non-empty list of 'documents'."
        for doc in documents:
            if not isinstance(doc, dict):
                return "Each item in 'documents' must be a JSON object."
            msg = _scrub_message(doc)
            if msg:
                return msg

    elif operation == "update_many":
        update_doc = query.get("update")
        if not isinstance(update_doc, dict) or not update_doc:
            return "update_many requires a non-empty 'update' document using operators only."
        bad_ops = [k for k in update_doc if k not in ALLOWED_UPDATE_OPERATORS]
        if bad_ops:
            return f"Update operator(s) not allowed: {bad_ops}. Only {sorted(ALLOWED_UPDATE_OPERATORS)} are permitted."
        msg = _scrub_message(query.get("filter") or {}) or _scrub_message(update_doc)
        if msg:
            return msg

    elif operation == "delete_many":
        if not query.get("filter"):
            return "delete_many requires a non-empty filter — refusing to delete an entire collection this way."
        msg = _scrub_message(query.get("filter"))
        if msg:
            return msg

    return None
