/* ════════════════════════════════════════════════════════════════
   Infinsight — infinsight-settings.js: user menu > Settings
   Personalization, Custom Instructions and the Gemini key are the account's own, shared with the Heros chat.
   Uses state, esc, notify, getCsrfToken, checkGeminiStatus, renderAuthUI and doLogout of infinsight.js.
   ════════════════════════════════════════════════════════════════ */

const _insBox = document.getElementById("insSettings");
const _insEl = (id) => document.getElementById(id);

function openInsSettings(page = "general") {
  if (!state.loggedIn) { showAuthModal(); return; }
  _insEl("userDropdown")?.classList.remove("open");
  showInsSettings(page);
  _insBox.classList.add("active");
  _loadInsProfile();
}

function closeInsSettings() { _insBox.classList.remove("active"); }

function showInsSettings(page) {
  _insBox.querySelectorAll("[data-page]").forEach(b => b.classList.toggle("active", b.dataset.page === page));
  _insBox.querySelectorAll("[data-panel]").forEach(p => p.classList.toggle("active", p.dataset.panel === page));
  if (page === "general") _markTheme();
  if (page === "skills") renderInsSkills();
  if (page === "account") {
    _insEl("insAccountName").textContent = state.user.name;
    _insEl("insAccountEmail").textContent = state.user.email;
    _insEl("insAccountFiles").textContent = state.sessions.length;
  }
  if (page === "apikeys") _showKeyState();
}

async function _insRequest(url, body) {
  const options = { credentials: "include", headers: {} };
  if (body) {
    options.method = "POST";
    options.headers["X-CSRFToken"] = getCsrfToken();
    if (body instanceof FormData) options.body = body;
    else { options.body = JSON.stringify(body); options.headers["Content-Type"] = "application/json"; }
  }
  const data = await (await fetch(url, options)).json().catch(() => ({}));
  if (data.status !== "success") throw new Error(data.message || "Something went wrong. Please try again.");
  return data;
}

/* Runs `work` with the button switched off, and shows what went wrong */
async function _insDo(btn, work) {
  if (btn) btn.disabled = true;
  try { await work(); }
  catch (err) { notify(err.message, "error"); }
  finally { if (btn) btn.disabled = false; }
}

// ── General ────────────────────────────────────────────────────
function _markTheme() {
  const now = document.documentElement.getAttribute("data-theme") || "light";
  _insBox.querySelectorAll("[data-theme-choice]").forEach(b => b.classList.toggle("active", b.dataset.themeChoice === now));
}

// ── Personalization and custom instructions ────────────────────
async function _loadInsProfile() {
  const fields = _insBox.querySelectorAll("form[data-save] [name]");
  const buttons = _insBox.querySelectorAll("form[data-save] [type=submit]");
  buttons.forEach(b => { b.disabled = true; });         // saving before it is loaded would empty the fields
  try {
    const { settings } = await _insRequest("/api/user/profile");
    fields.forEach(f => { f.value = settings[f.name] || ""; });
    _showInstructionsToggle(settings.enable_custom_instructions);
    buttons.forEach(b => { b.disabled = false; });
  } catch (_) { notify("Your settings could not be loaded.", "error"); }
}

function _showInstructionsToggle(on) {
  const toggle = _insEl("insUseInstructions");
  toggle.classList.toggle("on", on);
  toggle.setAttribute("aria-checked", on);
  localStorage.setItem("hero-custom-inst", on);         // where the chat's own switch is kept
}

// ── Skills ─────────────────────────────────────────────────────
const _INS_SOURCES = { infinsight: "Built in", chat: "From the chat", own: "Yours" };

async function renderInsSkills() {
  _insSkills = null;                                    // the / menu must show the change too
  const box = _insEl("insSkillList");
  HerosShell.fillSkeleton(box, "cards");
  let skills;
  try { skills = (await _insRequest("/infinsight/skills/")).skills; }
  catch (err) { box.textContent = err.message; return; }
  const row = (s) => `
    <div class="help-item">
      <div class="help-icon"><i class="fa-solid fa-wand-magic-sparkles"></i></div>
      <div class="help-text-group"><div class="help-title">/${esc(s.name)}</div><div class="help-desc">${esc(s.description)}</div></div>
      <span class="badge">${_INS_SOURCES[s.source]}</span>
      ${s.source === "infinsight" ? "" : `<button type="button" class="btn btn-sm btn-outline" data-delete="${esc(s.name)}">Delete</button>`}
    </div>`;
  box.innerHTML = [...skills.filter(s => s.source !== "infinsight"), ...skills.filter(s => s.source === "infinsight")].map(row).join("");
  if (_insEl("insChatSkills").open) _renderChatSkills();
}

async function _renderChatSkills() {
  const box = _insEl("insChatSkillList"), all = _insEl("insImportAll");
  try {
    const { skills } = await _insRequest("/infinsight/skills/chat/");
    const left = skills.filter(s => !s.added);
    all.disabled = !left.length;
    all.onclick = () => _importChatSkills(all, left.map(s => s.name));
    box.innerHTML = skills.map(s => `
      <div class="help-item">
        <div class="help-text-group"><div class="help-title">/${esc(s.name)}${s.own ? ' <span class="tool-handle">your own</span>' : ""}</div><div class="help-desc">${esc(s.description)}</div></div>
        ${s.added ? '<span class="badge">Added</span>' : `<button type="button" class="btn btn-sm btn-outline" data-import="${esc(s.name)}">Import</button>`}
      </div>`).join("");
  } catch (err) { box.textContent = err.message; }
}

function _importChatSkills(btn, names) {
  return _insDo(btn, async () => {
    const { added } = await _insRequest("/infinsight/skills/import/", { names });
    notify(added.length === 1 ? `/${added[0]} added. Type / in a question to use it.` : `${added.length} skills added.`, "success");
    await renderInsSkills();
  });
}

// ── API key ────────────────────────────────────────────────────
function _showKeyState() {
  _insEl("insKeyState").textContent = state.hasGeminiKey ? "Saved" : "Not set";
  _insEl("insGeminiKey").placeholder = state.hasGeminiKey ? "Enter a new key to replace the saved one" : "Enter your Gemini API key";
}

// ── Events ─────────────────────────────────────────────────────
_insBox.addEventListener("click", (e) => {
  if (e.target === _insBox || e.target.closest("[data-close]")) { closeInsSettings(); return; }
  const btn = e.target.closest("button");
  if (!btn) return;
  const { page, themeChoice, delete: gone, import: name } = btn.dataset;
  if (page) showInsSettings(page);
  else if (themeChoice) { HerosTheme.set(themeChoice); _markTheme(); }
  else if (name) _importChatSkills(btn, [name]);
  else if (gone && confirm(`Delete the skill /${gone} from Infinsight?`)) {
    _insDo(btn, async () => {
      await _insRequest(`/infinsight/skills/${encodeURIComponent(gone)}/delete/`, {});
      notify(`/${gone} deleted.`, "info");
      await renderInsSkills();
    });
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && _insBox.classList.contains("active")) closeInsSettings();
});

_insBox.querySelectorAll("form[data-save]").forEach(form => form.addEventListener("submit", (e) => {
  e.preventDefault();
  _insDo(form.querySelector("[type=submit]"), async () => {
    const data = await _insRequest("/api/user/settings", Object.fromEntries(new FormData(form)));
    state.user.name = data.user_name;
    renderAuthUI();
    notify("Saved.", "success");
  });
}));

_insEl("insUseInstructions").addEventListener("click", (e) => {
  const toggle = e.currentTarget, on = !toggle.classList.contains("on");
  _insDo(toggle, async () => {
    await _insRequest("/api/user/settings", { enable_custom_instructions: on });
    _showInstructionsToggle(on);
  });
});

_insEl("insSkillAdd").addEventListener("click", () => _insEl("insSkillFile").click());
_insEl("insSkillFile").addEventListener("change", (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  e.target.value = "";                                  // so the same file can be chosen again
  _insDo(_insEl("insSkillAdd"), async () => {
    const data = await _insRequest("/infinsight/skills/upload/", form);
    const left = data.skipped.length ? ` Not used: ${data.skipped.slice(0, 3).join(", ")}${data.skipped.length > 3 ? "…" : ""}` : "";
    notify(`/${data.name} added. Type / in a question to use it.${left}`, "success");
    await renderInsSkills();
  });
});
_insEl("insChatSkills").addEventListener("toggle", (e) => { if (e.target.open) _renderChatSkills(); });

_insEl("insKeyForm").addEventListener("submit", (e) => {
  e.preventDefault();
  _insDo(e.target.querySelector("[type=submit]"), async () => {
    await _insRequest("/api/keys/save", { gemini: _insEl("insGeminiKey").value.trim() });
    _insEl("insGeminiKey").value = "";
    await checkGeminiStatus();
    _showKeyState();
    notify("Gemini API key saved.", "success");
  });
});

_insEl("insLogout").addEventListener("click", () => { closeInsSettings(); doLogout(); });
