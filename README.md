# Mongo Console — ask your MongoDB data in plain English

A tiny local website: type a question, a hosted LLM (Gemini or Groq) turns it into a
MongoDB query, the query runs against your local MongoDB, and you see both
the generated query and the results.

```
Browser (static/index.html)
   │  "how many orders shipped last week?"
   ▼
FastAPI backend (app.py)
   │  1. reads your DB's collection/field names
   │  2. asks the LLM to translate the question into a JSON query
   │  3. validates + runs that query with pymongo
   ▼
MongoDB (localhost:27017)
```

## 1. Prerequisites

- **MongoDB** running locally (default `mongodb://localhost:27017`).
  Any edition works — Community Server installed natively, or via Docker:
  `docker run -d -p 27017:27017 --name local-mongo mongo`
- **An API key** for either Google Gemini (`GEMINI_API_KEY`) or Groq (`GROQ_API_KEY`).
- **Python 3.9+**

## 2. Install

```bash
cd mongo-ollama-nlq
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

## 3. Configure (optional)

Defaults assume MongoDB on localhost and use Gemini 2.0 Flash or Llama 3.3 70B (Groq).

```bash
export MONGO_URI="mongodb://localhost:27017"
export GEMINI_API_KEY="your_api_key_here"
export GROQ_API_KEY="your_api_key_here"
```

## 4. Run

```bash
uvicorn app:app --reload --port 8000
```

Open **http://localhost:8000** — the three status dots in the top bar show
whether Mongo, Groq, and Gemini are active and reachable. You can switch between models and providers from the UI dropdown.

## What it can (and can't) do

- **Reads run immediately:** `find`, `aggregate`, `count`, `distinct`.
- **Writes require you to confirm:** `create_collection`, `insert_many`,
  `update_many`, `delete_many`, and `drop_database`. The model can *propose* one of these,
  but it never runs automatically — you see the exact operation first and
  click **Confirm & run** yourself. Click Cancel and nothing happens.
- **Destructive operations show you the blast radius first.** Before you can
  confirm an `update_many`, `delete_many`, or `drop_database`, the app runs a read-only lookup
  of exactly which documents/collections it will affect — a count plus a sample —
  so you know what you're about to touch. A destructive preview is styled
  differently (red) to make it hard to miss.
- `update_many` only accepts a fixed set of update operators (`$set`,
  `$unset`, `$inc`, `$push`, `$pull`, `$addToSet`, `$rename`, `$min`, `$max`,
  `$mul`) — never a raw replacement document, so a generated update can't
  silently overwrite a document's whole shape.
- `delete_many` refuses an empty filter — it can never wipe an entire
  collection in one shot. `drop_database` permanently destroys an entire database.
- Both `update_many` and `delete_many` are capped at 500 matched documents;
  anything broader is rejected before it touches the database — narrow your
  filter instead.
- Blocks `$where`, `$function`, `$accumulator`, `$expr`, `$merge`, `$out` —
  operators that can run arbitrary JavaScript or write from inside a
  pipeline — even nested inside filters, pipelines, inserted documents, or
  updates.
- Caps reads at 50 results and inserts at 100 documents per request, so one
  broad or runaway request can't dump or flood a whole collection.
- Shows you the exact generated query before/alongside the results, so
  nothing runs invisibly.

## Multiple databases

The database selector in the top bar lists every non-system database on
your MongoDB server (`admin`/`local`/`config` are always excluded and
can't be targeted). Pick one and every question, write preview, and
confirm targets that database — no restart needed. If a database is dropped, the dropdown immediately refreshes and prompts you to select or create a new one.

## Tuning quality

Natural-language-to-query accuracy depends heavily on the model:
- `llama3.1` / `qwen2.5` (7-8B) are reasonable, fast starting points.
- Larger models (e.g. `llama3.1:70b`, if your machine can run it) will be
  noticeably more reliable on multi-step aggregations.
- If the model keeps guessing wrong field names, check that your collections
  actually have documents — the schema summary sent to the model is built
  from one sample document per collection.

## Extending it

- Chat-style follow-ups ("now filter to just the US ones"): keep the last
  query + a short conversation history and include it in the prompt sent to
  Ollama.
- `update_one`/`delete_one`: same pattern as the `_many` versions, just add
  a `limit=1` equivalent and a matching operation name — the affected-docs
  preview logic in `build_affected_preview` already works for either.
- Undo for deletes: since `delete_many` isn't reversible, you could snapshot
  matched documents (the affected-preview lookup already fetches a sample —
  extend it to fetch all matched docs) before deleting, and offer a
  one-click restore via `insert_many` from that snapshot.
- Raise `MAX_WRITE_DOCS` for trusted local use, or make it an env var if 500
  is too conservative for your dataset sizes.
