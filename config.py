"""Config — override any of these with environment variables, e.g.:
  MONGO_URI="mongodb://localhost:27017" MONGO_DB="shop" OLLAMA_MODEL="llama3.1"
MONGO_DB is only the *default* database — callers can target any other
database on the same server via the "database" field on each request.

Also loads a .env file from the project root, if present, before reading
any of the variables below — so GROQ_API_KEY etc. can live in .env instead
of being exported manually every session. .env should be gitignored.
"""
import os
from dotenv import load_dotenv

load_dotenv()

MONGO_URI = os.environ.get("MONGO_URI", "mongodb://localhost:27017")
DEFAULT_MONGO_DB = os.environ.get("MONGO_DB", "test")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.1")

# Which LLM backend to use: "ollama" (local, default) or "groq" (hosted,
# OpenAI-compatible API). Switch with LLM_PROVIDER=groq.
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "ollama").strip().lower()

# Groq settings — the key is ALWAYS read from the environment, never
# hardcoded here or anywhere else in the codebase. Set it before starting
# the server, e.g.:
#   export GROQ_API_KEY="gsk_..."

#   export LLM_PROVIDER=groq
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_BASE_URL = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")

ALLOWED_OPERATIONS = {"find", "aggregate", "count", "distinct", "list_collections"}
WRITE_OPERATIONS = {"create_collection", "insert_many", "update_many", "delete_many"}
DESTRUCTIVE_OPERATIONS = {"update_many", "delete_many"}  # get an affected-docs preview

MAX_RESULTS = int(os.environ.get("MAX_RESULTS", 50))
MAX_INSERT_DOCS = int(os.environ.get("MAX_INSERT_DOCS", 100))
MAX_WRITE_DOCS = int(os.environ.get("MAX_WRITE_DOCS", 500))       # safety cap on docs a single update/delete may touch
MAX_AFFECTED_PREVIEW = int(os.environ.get("MAX_AFFECTED_PREVIEW", 5))  # sample docs in pre-confirm preview

# How long a database's schema summary (collection list + sampled fields) is
# cached before being re-read from Mongo. This is the main latency win:
# without it, every /api/query call re-lists collections and re-runs
# find_one() on each of them before the LLM is even called.
SCHEMA_CACHE_TTL = float(os.environ.get("SCHEMA_CACHE_TTL", 30))  # seconds

# How long Ollama is given to respond to a single /api/chat call.
OLLAMA_TIMEOUT = float(os.environ.get("OLLAMA_TIMEOUT", 120))

# How long Groq is given to respond. It's a hosted API (no local model
# warm-up), so the default is much shorter than OLLAMA_TIMEOUT.
GROQ_TIMEOUT = float(os.environ.get("GROQ_TIMEOUT", 30))

# If the model's answer fails validation (bad JSON, unknown collection,
# banned operator, empty delete filter, etc.), it gets the concrete error
# handed back and a chance to correct itself, up to this many total tries.
MAX_LLM_ATTEMPTS = int(os.environ.get("MAX_LLM_ATTEMPTS", 3))