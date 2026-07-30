"""Maps a parsed query dict to actual pymongo calls. Nothing here ever
eval()'s or otherwise trusts the LLM's output as code — every field is
read out of the dict explicitly and validated before use.
"""
from typing import Any, Dict

from fastapi import HTTPException
from pymongo.database import Database
from pymongo.errors import PyMongoError

from config import (
    ALLOWED_OPERATIONS,
    WRITE_OPERATIONS,
    MAX_RESULTS,
    MAX_INSERT_DOCS,
    MAX_WRITE_DOCS,
    MAX_AFFECTED_PREVIEW,
)
from db import resolve_collection, unknown_collection_message, invalidate_schema_cache, _VALID_COLLECTION_NAME
from safety import scrub, to_jsonable, ALLOWED_UPDATE_OPERATORS


def run_query(db: Database, query: Dict[str, Any]) -> Any:
    operation = query.get("operation")

    if operation == "list_collections":
        return [{"collection": name} for name in sorted(db.list_collection_names())]

    if not query.get("collection"):
        raise HTTPException(
            status_code=400,
            detail=query.get("error") or "The model couldn't map this question to your data.",
        )

    requested_name = query["collection"]
    collection_name = resolve_collection(db, requested_name)
    if collection_name is None:
        raise HTTPException(status_code=400, detail=unknown_collection_message(db, requested_name))

    if operation not in ALLOWED_OPERATIONS:
        raise HTTPException(status_code=400, detail=f"Operation not allowed: {operation}")

    coll = db[collection_name]
    limit = min(query.get("limit") or MAX_RESULTS, MAX_RESULTS)

    if operation == "find":
        scrub(query.get("filter") or {})
        cursor = coll.find(query.get("filter") or {}, query.get("projection") or None)
        if query.get("sort"):
            cursor = cursor.sort(list(query["sort"].items()))
        return list(cursor.limit(limit))

    if operation == "count":
        scrub(query.get("filter") or {})
        return coll.count_documents(query.get("filter") or {})

    if operation == "distinct":
        field = query.get("field")
        if not field:
            raise HTTPException(status_code=400, detail="distinct requires a 'field'")
        return coll.distinct(field, query.get("filter") or {})

    if operation == "aggregate":
        pipeline = list(query.get("pipeline") or [])
        scrub(pipeline)
        pipeline.append({"$limit": limit})
        return list(coll.aggregate(pipeline))


def build_affected_preview(db: Database, query: Dict[str, Any]) -> Dict[str, Any]:
    """For update_many/delete_many previews: show exactly which documents the
    filter matches before the user confirms anything. Purely read-only —
    never mutates data, so it's safe to run even if the user cancels."""
    requested_name = query.get("collection")
    filt = query.get("filter") or {}

    collection_name = resolve_collection(db, requested_name) if requested_name else None
    if collection_name is None:
        return {
            "affected_count": 0,
            "affected_sample": [],
            "affected_error": unknown_collection_message(db, requested_name or ""),
        }

    try:
        scrub(filt)
    except HTTPException as e:
        return {"affected_count": 0, "affected_sample": [], "affected_error": e.detail}

    try:
        coll = db[collection_name]
        count = coll.count_documents(filt)
        sample = list(coll.find(filt).limit(MAX_AFFECTED_PREVIEW))
        return {"affected_count": count, "affected_sample": to_jsonable(sample)}
    except PyMongoError as e:
        return {"affected_count": 0, "affected_sample": [], "affected_error": str(e)}


def execute_write(query: Dict[str, Any], db: Database) -> Dict[str, Any]:
    """Actually perform a write. Only ever called from /api/execute, after the
    user has seen this exact query (and, for update_many/delete_many, the
    affected-documents preview) and clicked Confirm — never from the
    natural-language endpoint directly."""
    operation = query.get("operation")
    if operation not in WRITE_OPERATIONS:
        raise HTTPException(status_code=400, detail=f"Not a write operation: {operation}")

    if operation == "drop_database":
        from db import client, _RESERVED_DB_NAMES, invalidate_schema_cache as _invalidate
        db_name = query.get("database") or db.name
        if db_name.lower() in _RESERVED_DB_NAMES:
            raise HTTPException(status_code=400, detail=f"Cannot drop reserved system database '{db_name}'.")
        try:
            client.drop_database(db_name)
        except PyMongoError as e:
            raise HTTPException(status_code=400, detail=f"Could not drop database: {e}")
        _invalidate(db_name)
        return {"message": f"Dropped database '{db_name}'.", "db_changed": True}

    collection_name = query.get("collection")
    if not collection_name or not _VALID_COLLECTION_NAME.match(collection_name):
        raise HTTPException(status_code=400, detail="Invalid or missing collection name.")

    if operation == "create_collection":
        if collection_name in db.list_collection_names():
            raise HTTPException(status_code=400, detail=f"Collection '{collection_name}' already exists.")
        try:
            db.create_collection(collection_name)
        except PyMongoError as e:
            raise HTTPException(status_code=400, detail=f"Could not create collection: {e}")
        invalidate_schema_cache(db.name)
        return {"message": f"Created collection '{collection_name}'."}

    if operation == "insert_many":
        documents = query.get("documents") or []
        if not isinstance(documents, list) or not documents:
            raise HTTPException(status_code=400, detail="insert_many requires a non-empty list of documents.")
        if len(documents) > MAX_INSERT_DOCS:
            raise HTTPException(status_code=400, detail=f"Too many documents (max {MAX_INSERT_DOCS} per request).")
        for doc in documents:
            if not isinstance(doc, dict):
                raise HTTPException(status_code=400, detail="Each document must be a JSON object.")
            scrub(doc)
        try:
            result = db[collection_name].insert_many(documents)
        except PyMongoError as e:
            raise HTTPException(status_code=400, detail=f"Insert failed: {e}")
        invalidate_schema_cache(db.name)
        return {
            "message": f"Inserted {len(result.inserted_ids)} document(s) into '{collection_name}'.",
            "inserted_ids": [str(i) for i in result.inserted_ids],
        }

    resolved_name = resolve_collection(db, collection_name)
    if resolved_name is None:
        raise HTTPException(status_code=400, detail=unknown_collection_message(db, collection_name))
    collection_name = resolved_name

    if operation == "update_many":
        filt = query.get("filter") or {}
        update_doc = query.get("update") or {}
        if not isinstance(update_doc, dict) or not update_doc:
            raise HTTPException(status_code=400, detail="update_many requires a non-empty 'update' document.")
        bad_ops = [k for k in update_doc.keys() if k not in ALLOWED_UPDATE_OPERATORS]
        if bad_ops:
            raise HTTPException(
                status_code=400,
                detail=f"Update operator(s) not allowed: {bad_ops}. Only {sorted(ALLOWED_UPDATE_OPERATORS)} are permitted.",
            )
        scrub(filt)
        scrub(update_doc)

        coll = db[collection_name]
        affected = coll.count_documents(filt)
        if affected > MAX_WRITE_DOCS:
            raise HTTPException(
                status_code=400,
                detail=f"This would affect {affected} documents, over the safety cap of {MAX_WRITE_DOCS}. Narrow the filter.",
            )
        try:
            result = coll.update_many(filt, update_doc)
        except PyMongoError as e:
            raise HTTPException(status_code=400, detail=f"Update failed: {e}")
        invalidate_schema_cache(db.name)
        return {
            "message": f"Matched {result.matched_count}, modified {result.modified_count} document(s) in '{collection_name}'.",
        }

    if operation == "delete_many":
        filt = query.get("filter") or {}
        if not filt:
            raise HTTPException(
                status_code=400,
                detail="delete_many requires a non-empty filter — refusing to delete an entire collection this way.",
            )
        scrub(filt)

        coll = db[collection_name]
        affected = coll.count_documents(filt)
        if affected > MAX_WRITE_DOCS:
            raise HTTPException(
                status_code=400,
                detail=f"This would delete {affected} documents, over the safety cap of {MAX_WRITE_DOCS}. Narrow the filter.",
            )
        try:
            result = coll.delete_many(filt)
        except PyMongoError as e:
            raise HTTPException(status_code=400, detail=f"Delete failed: {e}")
        invalidate_schema_cache(db.name)
        return {"message": f"Deleted {result.deleted_count} document(s) from '{collection_name}'."}
