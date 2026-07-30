"""Everything that guards against a bad or malicious query, independent of
where that query came from (LLM output or a confirmed write from the
browser). Kept separate from query_engine so the rules are easy to audit
on their own.
"""
from typing import Any

from fastapi import HTTPException

# Operators that can run arbitrary JS or write from inside a pipeline —
# blocked everywhere, even nested inside filters/pipelines/documents/updates.
BANNED_OPERATORS = {"$where", "$function", "$accumulator", "$expr", "$merge", "$out"}

# update_many may only use these — never a raw replacement document, so a
# write can't silently blow away a whole document's shape.
ALLOWED_UPDATE_OPERATORS = {
    "$set", "$unset", "$inc", "$push", "$pull", "$addToSet", "$rename", "$min", "$max", "$mul",
}


def scrub(obj: Any) -> None:
    """Recursively raise if a banned operator shows up anywhere in the query."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in BANNED_OPERATORS:
                raise HTTPException(status_code=400, detail=f"Blocked disallowed operator: {key}")
            scrub(value)
    elif isinstance(obj, list):
        for item in obj:
            scrub(item)


def to_jsonable(value: Any) -> Any:
    """Make ObjectId / datetime / etc. safe to send back as JSON."""
    if isinstance(value, list):
        return [to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: to_jsonable(v) for k, v in value.items()}
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if type(value).__name__ == "ObjectId":
        return str(value)
    return value
