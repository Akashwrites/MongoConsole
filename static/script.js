const transcript = document.getElementById("transcript");
const emptyState = document.getElementById("empty-state");
const composer = document.getElementById("composer");
const input = document.getElementById("prompt-input");
const runBtn = document.getElementById("run-btn");
const dbSelect = document.getElementById("db-select");
const modelSelect = document.getElementById("model-select");

let currentDb = null;
let llmOptions = []; // parallel array: option index -> {provider, model}

// ---------------- VS Code Sidebar Explorer ----------------

const sidebarTree = document.getElementById("sidebar-tree");
const sidebarToggleBtn = document.getElementById("sidebar-toggle-btn");
const sidebarRefreshBtn = document.getElementById("sidebar-refresh-btn");
const vscodeSidebar = document.getElementById("vscode-sidebar");

if (sidebarToggleBtn && vscodeSidebar) {
  sidebarToggleBtn.addEventListener("click", () => {
    vscodeSidebar.classList.toggle("collapsed");
  });
}

if (sidebarRefreshBtn) {
  sidebarRefreshBtn.addEventListener("click", () => {
    if (currentDb) loadSchema(currentDb);
  });
}

async function loadSchema(dbName) {
  if (!sidebarTree || !dbName) return;
  sidebarTree.innerHTML = `<div class="tree-loading">Loading structure…</div>`;

  try {
    const res = await fetch(`/api/schema?db=${encodeURIComponent(dbName)}`);
    if (!res.ok) throw new Error("Could not load schema");
    const data = await res.json();
    renderSchemaTree(data);
  } catch (err) {
    sidebarTree.innerHTML = `<div class="tree-error">Could not load structure.</div>`;
  }
}

function renderSchemaTree(data) {
  if (!sidebarTree) return;
  sidebarTree.innerHTML = "";

  const dbNode = document.createElement("div");
  dbNode.className = "tree-db-node";
  dbNode.innerHTML = `
    <div class="tree-db-header">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
        <ellipse cx="12" cy="5" rx="9" ry="3"></ellipse>
        <path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"></path>
        <path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"></path>
      </svg>
      <span>${escapeHtml(data.database)}</span>
    </div>
  `;
  sidebarTree.appendChild(dbNode);

  if (!data.collections || data.collections.length === 0) {
    const empty = document.createElement("div");
    empty.className = "tree-empty";
    empty.textContent = "(no collections found)";
    sidebarTree.appendChild(empty);
    return;
  }

  data.collections.forEach((coll, idx) => {
    const collNode = document.createElement("div");
    collNode.className = "tree-coll-node";

    const isFirst = idx === 0;
    const header = document.createElement("div");
    header.className = `tree-coll-header${isFirst ? " expanded" : ""}`;
    header.innerHTML = `
      <span class="tree-chevron">&#8250;</span>
      <span class="tree-coll-icon">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path>
        </svg>
      </span>
      <span class="tree-coll-name" title="Click to ask about '${escapeHtml(coll.name)}'">${escapeHtml(coll.name)}</span>
      <span class="tree-coll-count">${coll.count}</span>
    `;

    const fieldsList = document.createElement("div");
    fieldsList.className = "tree-fields-list";

    if (coll.fields && coll.fields.length > 0) {
      coll.fields.forEach((field) => {
        const fieldItem = document.createElement("div");
        fieldItem.className = "tree-field-item";
        fieldItem.title = `Click to insert field '${escapeHtml(field.name)}' into prompt`;
        fieldItem.innerHTML = `
          <span class="tree-field-icon">&#9830;</span>
          <span class="tree-field-name">${escapeHtml(field.name)}</span>
          <span class="vsc-type-badge ${escapeHtml(field.type)}">${escapeHtml(field.type)}</span>
        `;
        fieldItem.addEventListener("click", (e) => {
          e.stopPropagation();
          insertFieldIntoPrompt(field.name);
        });
        fieldsList.appendChild(fieldItem);
      });
    } else {
      const emptyFields = document.createElement("div");
      emptyFields.className = "tree-empty";
      emptyFields.textContent = "(no fields sampled)";
      fieldsList.appendChild(emptyFields);
    }

    header.addEventListener("click", (e) => {
      header.classList.toggle("expanded");
    });

    collNode.appendChild(header);
    collNode.appendChild(fieldsList);
    sidebarTree.appendChild(collNode);
  });
}

function insertFieldIntoPrompt(fieldName) {
  if (!input) return;
  const val = input.value.trim();
  if (!val) {
    input.value = `show documents where ${fieldName} `;
  } else if (!val.includes(fieldName)) {
    input.value = `${val} ${fieldName} `;
  }
  input.dispatchEvent(new Event("input"));
  input.focus();
}

// ---------------- database selector ----------------

async function loadDatabases() {
  try {
    const res = await fetch("/api/databases");
    const data = await res.json();
    // Keep currentDb if it still exists, otherwise leave it empty (which selects the placeholder)
    if (currentDb && !data.databases.includes(currentDb)) {
      currentDb = "";
    }

    dbSelect.innerHTML = "";
    
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Select or create a database";
    placeholder.disabled = true;
    dbSelect.appendChild(placeholder);

    data.databases.forEach((name) => {
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      dbSelect.appendChild(opt);
    });
    dbSelect.value = currentDb || "";
  } catch (e) {
    // Fall back silently — requests will use the server's own default db.
  }
  pollHealth();
  if (currentDb) {
    loadSchema(currentDb);
  } else if (sidebarTree) {
    sidebarTree.innerHTML = `<div class="tree-empty">(no database selected)</div>`;
  }
}

dbSelect.addEventListener("change", () => {
  currentDb = dbSelect.value;
  pollHealth();
  if (currentDb) {
    loadSchema(currentDb);
  } else if (sidebarTree) {
    sidebarTree.innerHTML = `<div class="tree-empty">(no database selected)</div>`;
  }
});

// ---------------- health status ----------------

async function pollHealth() {
  try {
    const url = currentDb ? `/api/health?db=${encodeURIComponent(currentDb)}` : "/api/health";
    const res = await fetch(url);
    const data = await res.json();
    setDot("dot-mongo", data.mongo_ok);

    // Only the currently active provider is ever green — the other one is
    // always red, regardless of whether it happens to be reachable, so the
    // UI makes it obvious at a glance which backend is actually in use.
    const activeIsGemini = data.llm_provider === "gemini";
    setDot("dot-gemini", activeIsGemini && data.ollama_ok);
    setDot("dot-groq", !activeIsGemini && data.ollama_ok);

    document.getElementById("model-name").textContent = `${data.db} · ${data.model}`;
  } catch (e) {
    setDot("dot-mongo", false);
    setDot("dot-gemini", false);
    setDot("dot-groq", false);
  }
}

function setDot(id, ok) {
  const el = document.getElementById(id);
  el.classList.remove("ok", "bad");
  el.classList.add(ok ? "ok" : "bad");
}

// ---------------- model switcher ----------------

async function loadLLMOptions() {
  try {
    const res = await fetch("/api/llm/status");
    const data = await res.json();
    populateModelSelect(data);
  } catch (e) {
    // Leave whatever options are already there — pollHealth will still
    // keep the dots honest even if this richer call fails.
  }
}

function populateModelSelect(data) {
  llmOptions = [];
  modelSelect.innerHTML = "";

  const addGroup = (label, provider, models, fallbackModel) => {
    const group = document.createElement("optgroup");
    group.label = label;
    const list = models.length ? models : [fallbackModel];
    list.forEach((model) => {
      const idx = llmOptions.push({ provider, model }) - 1;
      const opt = document.createElement("option");
      opt.value = idx;
      opt.textContent = model;
      group.appendChild(opt);
    });
    modelSelect.appendChild(group);
  };

  addGroup("Groq (hosted)", "groq", data.groq.models, data.groq.default_model);
  addGroup("Gemini (hosted)", "gemini", data.gemini.models, data.gemini.default_model);

  const activeIdx = llmOptions.findIndex(
    (o) => o.provider === data.active_provider && o.model === data.active_model
  );
  if (activeIdx >= 0) {
    modelSelect.value = activeIdx;
  } else if (llmOptions.length > 0) {
    modelSelect.value = 0;
  }

  setDot("dot-groq", data.active_provider === "groq" && data.groq.reachable);
  setDot("dot-gemini", data.active_provider === "gemini" && data.gemini.reachable);
}

modelSelect.addEventListener("change", async () => {
  const choice = llmOptions[modelSelect.value];
  if (!choice) return;
  try {
    const res = await fetch("/api/llm/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider: choice.provider, model: choice.model }),
    });
    if (res.ok) {
      await pollHealth();
    }
  } catch (e) {
    // The select stays on the user's choice even if the switch call
    // failed to reach the server; the next pollHealth() tick will correct
    // the dots either way.
  }
});

// Load LLM options first so the model dropdown is populated before
// pollHealth runs (which loadDatabases triggers at the end).
loadLLMOptions().then(() => {
  loadDatabases();
  setInterval(pollHealth, 15000);
});

// ---------------- composer ----------------

input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 160) + "px";
});

input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    composer.requestSubmit();
  }
});

document.querySelectorAll(".example-chip").forEach((chip) => {
  chip.addEventListener("click", () => {
    input.value = chip.textContent;
    input.dispatchEvent(new Event("input"));
    input.focus();
  });
});

composer.addEventListener("submit", async (e) => {
  e.preventDefault();
  const prompt = input.value.trim();
  if (!prompt) return;

  emptyState.style.display = "none";
  const cell = renderPendingCell(prompt);
  input.value = "";
  input.style.height = "auto";
  setLoading(true);

  try {
    const res = await fetch("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt, database: currentDb }),
    });
    const data = await res.json();

    if (!res.ok) {
      fillError(cell, data.detail || "Something went wrong.");
    } else if (data.requires_confirmation) {
      fillWritePreview(cell, data.query, data);
    } else {
      fillSuccess(cell, data.query, data.results);
    }
  } catch (err) {
    fillError(cell, `Could not reach the server: ${err}`);
  } finally {
    setLoading(false);
    transcript.scrollTop = transcript.scrollHeight;
  }
});

function setLoading(isLoading) {
  runBtn.disabled = isLoading;
  runBtn.classList.toggle("loading", isLoading);
}

// ---------------- rendering ----------------

function renderPendingCell(prompt) {
  const cell = document.createElement("div");
  cell.className = "cell";

  const time = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  cell.innerHTML = `
    <div class="cell-meta">asked · ${time}</div>
    <div class="cell-question"></div>
    <div class="cell-body"><div class="result-empty">thinking…</div></div>
  `;
  cell.querySelector(".cell-question").textContent = prompt;

  transcript.appendChild(cell);
  transcript.scrollTop = transcript.scrollHeight;
  return cell;
}

function fillSuccess(cell, query, results) {
  const body = cell.querySelector(".cell-body");
  body.innerHTML = "";

  const queryBlock = document.createElement("div");
  queryBlock.className = "cell-query";
  queryBlock.innerHTML = `
    <div class="block-label">generated query</div>
    <pre><code></code></pre>
  `;
  queryBlock.querySelector("code").textContent = JSON.stringify(query, null, 2);
  body.appendChild(queryBlock);

  const resultBlock = document.createElement("div");
  resultBlock.className = "cell-result";
  resultBlock.innerHTML = `<div class="block-label">result</div>`;
  resultBlock.appendChild(renderResultValue(results));
  body.appendChild(resultBlock);
}

const DESTRUCTIVE_OPS = new Set(["update_many", "delete_many", "drop_database"]);

function fillWritePreview(cell, query, meta = {}) {
  const body = cell.querySelector(".cell-body");
  body.innerHTML = "";

  const wrap = document.createElement("div");
  wrap.className = "write-preview";
  if (DESTRUCTIVE_OPS.has(query.operation)) wrap.classList.add("write-preview-danger");

  wrap.innerHTML = `
    <div class="block-label">proposed write — confirm to run</div>
    <pre><code></code></pre>
  `;
  wrap.querySelector("code").textContent = JSON.stringify(query, null, 2);

  if (DESTRUCTIVE_OPS.has(query.operation)) {
    wrap.appendChild(renderAffectedPreview(query, meta));
  }

  const actions = document.createElement("div");
  actions.className = "write-actions";
  actions.innerHTML = `
    <button type="button" class="btn-confirm">Confirm &amp; run</button>
    <button type="button" class="btn-cancel">Cancel</button>
  `;
  wrap.appendChild(actions);
  body.appendChild(wrap);

  const confirmBtn = wrap.querySelector(".btn-confirm");
  const cancelBtn = wrap.querySelector(".btn-cancel");

  if (meta.affected_error) {
    confirmBtn.disabled = true;
    confirmBtn.title = "Can't confirm — see error above.";
  }

  function settle(className, text) {
    const actionsEl = wrap.querySelector(".write-actions");
    if (actionsEl) actionsEl.remove();
    const status = document.createElement("div");
    status.className = `write-status ${className}`;
    status.textContent = text;
    wrap.appendChild(status);
  }

  cancelBtn.addEventListener("click", () => settle("cancelled", "Cancelled — nothing was run."));

  confirmBtn.addEventListener("click", async () => {
    confirmBtn.disabled = true;
    cancelBtn.disabled = true;
    confirmBtn.textContent = "Running…";

    try {
      const res = await fetch("/api/execute", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query, database: currentDb }),
      });
      const data = await res.json();
      settle(res.ok ? "success" : "error", res.ok ? data.message : data.detail || "Failed.");
      if (res.ok && data.db_changed) await loadDatabases();
      if (res.ok && currentDb) loadSchema(currentDb);
    } catch (err) {
      settle("error", `Could not reach the server: ${err}`);
    }
  });
}

function renderAffectedPreview(query, meta) {
  const box = document.createElement("div");
  box.className = "affected-preview";

  if (meta.affected_error) {
    box.innerHTML = `<div class="block-label">affected documents</div>`;
    const err = document.createElement("div");
    err.className = "cell-error";
    err.textContent = meta.affected_error;
    box.appendChild(err);
    return box;
  }

  const count = meta.affected_count ?? 0;
  const verb = query.operation === "delete_many" ? "delete" : "modify";
  const label = document.createElement("div");
  label.className = "block-label";
  label.textContent = "affected documents";
  box.appendChild(label);

  const summary = document.createElement("div");
  summary.className = "affected-count" + (query.operation === "delete_many" && count > 0 ? " danger" : "");
  summary.textContent =
    count === 0
      ? `This matches 0 documents — nothing would ${verb === "delete" ? "be deleted" : "change"}.`
      : `This will ${verb} ${count} document${count === 1 ? "" : "s"}.`;
  box.appendChild(summary);

  if (meta.affected_sample && meta.affected_sample.length) {
    const sampleLabel = document.createElement("div");
    sampleLabel.className = "affected-sample-label";
    sampleLabel.textContent =
      count > meta.affected_sample.length ? `showing first ${meta.affected_sample.length} of ${count}` : "matching documents";
    box.appendChild(sampleLabel);
    box.appendChild(renderTable(meta.affected_sample));
  }

  return box;
}

function fillError(cell, message) {
  const body = cell.querySelector(".cell-body");
  body.innerHTML = `<div class="cell-error">${escapeHtml(message)}</div>`;
}

function renderResultValue(results) {
  if (Array.isArray(results)) {
    if (results.length === 0) {
      const div = document.createElement("div");
      div.className = "result-empty";
      div.textContent = "No matching documents.";
      return div;
    }
    if (typeof results[0] === "object" && results[0] !== null) {
      return renderTable(results);
    }
    // list of scalars, e.g. distinct values
    const div = document.createElement("div");
    div.className = "result-scalar";
    div.textContent = results.join(", ");
    return div;
  }

  const div = document.createElement("div");
  div.className = "result-scalar";
  div.textContent = String(results);
  return div;
}

function renderTable(rows) {
  const columns = [];
  rows.forEach((row) => {
    Object.keys(row).forEach((key) => {
      if (!columns.includes(key)) columns.push(key);
    });
  });

  const table = document.createElement("table");
  const thead = document.createElement("thead");
  thead.innerHTML = `<tr>${columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}</tr>`;
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  rows.forEach((row) => {
    const tr = document.createElement("tr");
    tr.innerHTML = columns
      .map((c) => `<td title="${escapeHtml(cellText(row[c]))}">${escapeHtml(cellText(row[c]))}</td>`)
      .join("");
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);

  const wrap = document.createElement("div");
  wrap.style.overflowX = "auto";
  wrap.appendChild(table);
  return wrap;
}

function cellText(value) {
  if (value === undefined) return "";
  if (value === null) return "null";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str;
  return div.innerHTML;
}