"""Mongo connection + database/collection resolution + schema introspection.

Performance notes:
  - `get_schema()` is the hot path hit on every /api/query call (it builds
    the "here's what collections/fields exist" text fed to the LLM). It's
    cached per-database for SCHEMA_CACHE_TTL seconds, so a burst of
    questions against the same database only pays for one real
    list_collection_names() + find_one() round trip instead of one per
    request. Call invalidate_schema_cache() after any write that could
    change the collection list or field shapes.
  - When a cache refresh IS needed, the per-collection find_one() sampling
    is fanned out across a small thread pool instead of done serially,
    since each is an independent round trip to mongod.
"""
import difflib
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from config import MONGO_URI, SCHEMA_CACHE_TTL

# maxPoolSize keeps a warm pool of connections to mongod across requests
# instead of the driver renegotiating one per call.
client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000, maxPoolSize=50)

_SAFE_DB_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_RESERVED_DB_NAMES = {"admin", "local", "config"}
_VALID_COLLECTION_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")

_schema_cache: Dict[str, Tuple[float, List[str], str]] = {}
_schema_cache_lock = threading.Lock()


def get_db(name: Optional[str]) -> Database:
    """Every request names (or defaults) a database; validate it rather than
    trusting an arbitrary string, and keep system databases off-limits."""
    name = (name or "").strip()
    from config import DEFAULT_MONGO_DB
    name = name or DEFAULT_MONGO_DB
    if not _SAFE_DB_NAME.match(name):
        raise HTTPException(status_code=400, detail=f"Invalid database name: {name!r}")
    if name.lower() in _RESERVED_DB_NAMES:
        raise HTTPException(status_code=400, detail=f"'{name}' is a reserved system database.")
    return client[name]


def invalidate_schema_cache(db_name: str) -> None:
    with _schema_cache_lock:
        _schema_cache.pop(db_name, None)


def _fetch_schema(db: Database, max_collections: int) -> Tuple[List[str], str]:
    collection_names = db.list_collection_names()
    if not collection_names:
        return [], "(no collections found in this database)"

    names_to_sample = collection_names[:max_collections]

    def sample(name: str):
        doc = db[name].find_one()
        return name, (list(doc.keys()) if doc else [])

    results = {}
    with ThreadPoolExecutor(max_workers=min(8, len(names_to_sample))) as ex:
        for name, fields in ex.map(sample, names_to_sample):
            results[name] = fields

    lines = [f"- {name}: fields = {results[name]}" for name in names_to_sample]
    return collection_names, "\n".join(lines)


def get_schema(db: Database, max_collections: int = 20) -> Tuple[List[str], str]:
    """Returns (collection_names, schema_summary_text). See module docstring
    for the caching behavior."""
    db_name = db.name
    now = time.monotonic()
    with _schema_cache_lock:
        cached = _schema_cache.get(db_name)
    if cached and now - cached[0] < SCHEMA_CACHE_TTL:
        return cached[1], cached[2]

    try:
        names, summary = _fetch_schema(db, max_collections)
    except PyMongoError as e:
        return [], f"(could not read schema: {e})"

    with _schema_cache_lock:
        _schema_cache[db_name] = (now, names, summary)
    return names, summary


def resolve_collection(db: Database, requested: Optional[str]) -> Optional[str]:
    """The model (and the user) can get a collection name slightly wrong —
    wrong case, a typo, singular/plural. Resolve against what actually
    exists instead of hard-failing on anything less than an exact string
    match. Returns the real collection name, or None if nothing is close
    enough to guess safely."""
    if not requested:
        return None
    existing, _ = get_schema(db)
    if requested in existing:
        return requested
    lower_map = {name.lower(): name for name in existing}
    if requested.lower() in lower_map:
        return lower_map[requested.lower()]
    close = difflib.get_close_matches(requested.lower(), lower_map.keys(), n=1, cutoff=0.6)
    if close:
        return lower_map[close[0]]
    return None


def unknown_collection_message(db: Database, requested: str) -> str:
    existing, _ = get_schema(db)
    existing = sorted(existing)
    if not existing:
        return f"Unknown collection: '{requested}'. This database has no collections yet."
    return f"Unknown collection: '{requested}'. Available collections: {', '.join(existing)}."


def _type_name(val):
    import datetime
    from bson import ObjectId
    if val is None:
        return "null"
    if isinstance(val, ObjectId):
        return "objectId"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, (int, float)):
        return "number"
    if isinstance(val, str):
        return "string"
    if isinstance(val, (list, tuple)):
        return "array"
    if isinstance(val, dict):
        return "object"
    if isinstance(val, (datetime.datetime, datetime.date)):
        return "date"
    return type(val).__name__.lower()


def get_detailed_schema(db: Database) -> Dict[str, Any]:
    """Returns structured database schema (collections, document counts, and field lists with data types)
    for the VS Code-style left sidebar explorer."""
    collection_names = sorted(db.list_collection_names())
    collections = []

    for coll_name in collection_names:
        try:
            coll = db[coll_name]
            count = coll.estimated_document_count()
            samples = list(coll.find().limit(5))
            fields_map = {}
            for doc in samples:
                for k, v in doc.items():
                    if k not in fields_map or fields_map[k] in ("null", "unknown"):
                        fields_map[k] = _type_name(v)
            fields = [{"name": k, "type": v} for k, v in fields_map.items()]
            collections.append({
                "name": coll_name,
                "count": count,
                "fields": fields
            })
        except Exception:
            collections.append({
                "name": coll_name,
                "count": 0,
                "fields": []
            })

    return {
        "database": db.name,
        "collections": collections
    }

