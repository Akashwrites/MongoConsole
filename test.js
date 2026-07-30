const data = {"active_provider":"groq","active_model":"llama-3.3-70b-versatile","groq":{"reachable":true,"models":["llama-3.3-70b-versatile"],"default_model":"llama-3.3-70b-versatile"},"gemini":{"reachable":false,"models":["gemini-2.0-flash"],"default_model":"gemini-2.0-flash"}};

let llmOptions = [];
let modelSelect = { innerHTML: "", appendChild: function(el) { console.log("Appended", el.label || el); }, value: null };

function populateModelSelect(data) {
  llmOptions = [];
  modelSelect.innerHTML = "";

  const addGroup = (label, provider, models, fallbackModel) => {
    const group = { label: label, children: [], appendChild: function(el) { this.children.push(el); } };
    const list = models.length ? models : [fallbackModel];
    list.forEach((model) => {
      const idx = llmOptions.push({ provider, model }) - 1;
      const opt = { value: idx, textContent: model };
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
}

populateModelSelect(data);
console.log("llmOptions:", llmOptions);
console.log("modelSelect value:", modelSelect.value);
