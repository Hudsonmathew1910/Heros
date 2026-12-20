/* ══════════════════════════════════════════════════════════════
   Infinsight Frontend JS — v6 redesign (derived from v5 inf.js)
   Same endpoints & behaviour; UI now lives in the shared Heros app shell
   (sidebar #sidebar, theme via HerosTheme, user chip in the sidebar footer).
══════════════════════════════════════════════════════════════ */

/* ════════ CSRF TOKEN ════════ */
function getCsrfToken() {
  return document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
}

// ── State ──────────────────────────────────────────────────────
const state = {
  currentSessionId: null,
  currentSession: null,
  sessions: [],
  selectedFile: null,
  uploading: false,         // one upload at a time
  polling: null,
  // Auth state
  loggedIn: false,
  user: null,
  hasGeminiKey: false,
  // Guest (non-login) state — from /infinsight/guest/status/
  keySource: null,          // "user" | "guest" | "free" | null
  freeUploadsLeft: 0,
  freeMessagesLeft: 0,
  freeMaxMb: 5,
  guestTtlHours: 24,
};

const MAX_FILE_MB = 20;
function maxUploadMb() {
  return (!state.loggedIn && !state.hasGeminiKey) ? state.freeMaxMb : MAX_FILE_MB;
}

// ── Init ───────────────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", async () => {
  await bootstrapAuth();

  // Theme is restored by base.html (shared 'hero-theme' key)
  applyChartTheme();
  document.addEventListener("heros:theme", applyChartTheme);

  // Enter key in API key input
  const ki = document.getElementById("sidebarGeminiKey");
  if (ki) {
    ki.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); saveGeminiKey(); }
    });
  }
  // Enter key in auth forms
  ["signinEmail","signinPassword"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("keydown", (e) => { if (e.key === "Enter") doSignin(); });
  });
  ["signupName","signupEmail","signupPassword"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("keydown", (e) => { if (e.key === "Enter") doSignup(); });
  });
});

// ── Auth Logic ─────────────────────────────────────────────────
async function bootstrapAuth() {
  const urlSession = sessionIdFromUrl();
  // A link to a session: show that it is coming, not the start screen
  const uncover = urlSession ? HerosShell.coverWithSkeleton(document.getElementById("insWelcome")) : null;
  try {
    const res  = await fetch("/api/auth/check-session", { credentials: 'include' });
    const data = await res.json();

    if (data.logged_in) {
      state.loggedIn = true;
      state.user     = data.user;
    } else {
      state.loggedIn = false;
    }
  } catch (e) {
    console.error("Session check failed:", e);
  }
  await checkGeminiStatus();
  renderAuthUI();
  loadSessions();
  if (urlSession) { openSession(urlSession, { push: false }); uncover(); }
}

// ── Each session has its own address: /infinsight/c/<id>/ ───────
const SESSION_PATH = /^\/infinsight\/c\/([0-9a-f-]{36})\/?$/i;
function sessionIdFromUrl() {
  const m = location.pathname.match(SESSION_PATH);
  return m ? m[1].toLowerCase() : null;
}
function setSessionUrl(id, replace = false) {
  const want = id ? `/infinsight/c/${id}/` : "/infinsight/";
  if (location.pathname === want) return;
  history[replace ? "replaceState" : "pushState"]({ sessionId: id || null }, "", want);
}
window.addEventListener("popstate", () => {
  const id = sessionIdFromUrl();
  if (id) { if (id !== state.currentSessionId) openSession(id, { push: false }); }
  else if (state.currentSessionId) showWelcome();
});

// Back to the start screen (no session open)
function showWelcome() {
  stopPolling();
  state.currentSessionId = null;
  state.currentSession = null;
  const chatArea = document.getElementById("insChatArea");
  const welcome = document.getElementById("insWelcome");
  const title = document.getElementById("currentSessionTitle");
  const badge = document.getElementById("currentSessionBadge");
  const banner = document.getElementById("processingBanner");
  if (chatArea) chatArea.classList.remove("active");
  if (welcome) welcome.style.display = "flex";
  if (title) title.textContent = "Infinsight";
  if (badge) {
    badge.textContent = "AI Analyst";
    badge.className = "ins-session-badge none";
  }
  if (banner) banner.classList.remove("visible");
  renderSessionsList();
}

function renderAuthUI() {
  const area = document.getElementById("authArea");
  if (!area) return;
  _insSkills = null;            // the skills belong to whoever is logged in

  document.body.classList.toggle("is-authed", !!state.loggedIn);
  if (!state.loggedIn) {
    area.innerHTML = `<button class="btn btn-block ins-signin-btn" onclick="showAuthModal()">
      <i class="fa-solid fa-right-to-bracket"></i> <span class="account-text">Sign In</span>
    </button>`;
    // Guests may add a temporary Gemini key
    const apikeySection = document.getElementById("sidebarApikeySection");
    if (apikeySection) apikeySection.style.display = "block";
    const hint = document.getElementById("apikeyGuestHint");
    if (hint) hint.style.display = "block";
    updateApikeyDot();
    renderGuestBanner();
    return;
  }
  const hint = document.getElementById("apikeyGuestHint");
  if (hint) hint.style.display = "none";
  renderGuestBanner();

  const nameParts = (state.user.name || "?").trim().split(/\s+/);
  const initials = (nameParts.length > 1 ? nameParts[0][0] + nameParts[nameParts.length - 1][0] : (state.user.name || "?").slice(0, 2)).toUpperCase();
  area.innerHTML = `
    <div class="ins-user-menu" id="insUserMenu">
      <div class="menu ins-user-dropdown" id="userDropdown">
        <div class="ins-dd-head">
          <div class="ins-dd-name">${esc(state.user.name)}</div>
          <div class="ins-dd-email">${esc(state.user.email)}</div>
        </div>
        <a class="menu-item ins-dd-item" href="/"><i class="fa-regular fa-comment"></i> Chat</a>
        <a class="menu-item ins-dd-item" href="/platform/"><i class="fa-solid fa-terminal"></i> Platform</a>
        <a class="menu-item ins-dd-item" href="/landing/"><i class="fa-regular fa-compass"></i> Discover Heros</a>
        <button type="button" class="menu-item ins-dd-item" onclick="openInsSettings()"><i class="fa-solid fa-gear"></i> Settings</button>
        <div class="menu-sep"></div>
        <button class="menu-item ins-dd-item danger" id="logoutBtn">
          <i class="fa-solid fa-right-from-bracket"></i> Sign Out
        </button>
      </div>
      <div class="user-info-row ins-user-chip" onclick="toggleUserMenu(event)" role="button" tabindex="0">
        <div class="user-avatar ins-user-avatar">${esc(initials)}</div>
        <div class="user-details">
          <div class="user-name ins-user-name">${esc(state.user.name)}</div>
          <div class="user-email">${esc(state.user.email)}</div>
        </div>
        <i class="fa-solid fa-chevron-up user-chevron"></i>
      </div>
    </div>`;

  const apikeySection = document.getElementById("sidebarApikeySection");
  if (apikeySection) apikeySection.style.display = "block";
  updateApikeyDot();

  // Attach logout listener
  const logoutBtn = document.getElementById("logoutBtn");
  if (logoutBtn) {
    logoutBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      doLogout();
    });
  }
}

function toggleUserMenu(e) {
  e.stopPropagation();
  const dd = document.getElementById("userDropdown");
  if (dd) dd.classList.toggle("open");
}

document.addEventListener("click", () => {
  const dd = document.getElementById("userDropdown");
  if (dd) dd.classList.remove("open");
});

function showAuthModal() {
  const modal = document.getElementById("authModal");
  if (modal) modal.classList.add("active");
}

function hideAuthModal() {
  const modal = document.getElementById("authModal");
  if (modal) modal.classList.remove("active");
  clearAuthErrors();
}

// Backdrop check helper for modals
function handleBackdropClick(e, modalId, canClose) {
  if (e.target.id === modalId && canClose) {
    hideAuthModal();
  }
}

function switchAuthTab(tab) {
  clearAuthErrors();
  const signinTab = document.getElementById("tabSignin");
  const signupTab = document.getElementById("tabSignup");
  const signinForm = document.getElementById("signinForm");
  const signupForm = document.getElementById("signupForm");

  if (signinTab) signinTab.classList.toggle("active", tab === "signin");
  if (signupTab) signupTab.classList.toggle("active", tab === "signup");
  if (signinForm) signinForm.style.display = tab === "signin" ? "block" : "none";
  if (signupForm) signupForm.style.display = tab === "signup" ? "block" : "none";
}

function clearAuthErrors() {
  ["signinEmailErr","signinPassErr","signinGeneralErr",
   "signupNameErr","signupEmailErr","signupPassErr","signupGeneralErr"].forEach(id => {
    const el = document.getElementById(id);
    if (el) { el.textContent = ""; el.classList.remove("visible"); }
  });
  ["signinEmail","signinPassword","signupName","signupEmail","signupPassword"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.remove("error");
  });
}

function showFieldError(fieldId, errId, msg) {
  const field = document.getElementById(fieldId);
  const err   = document.getElementById(errId);
  if (field) field.classList.add("error");
  if (err)   { err.textContent = msg; err.classList.add("visible"); }
}

function showGeneralError(errId, msg) {
  const el = document.getElementById(errId);
  if (el) { el.textContent = msg; el.style.display = "block"; el.classList.add("visible"); }
}

async function doSignin() {
  clearAuthErrors();
  const email    = document.getElementById("signinEmail").value.trim();
  const password = document.getElementById("signinPassword").value;

  if (!email)    { showFieldError("signinEmail",    "signinEmailErr", "Email is required"); return; }
  if (!password) { showFieldError("signinPassword", "signinPassErr",  "Password is required"); return; }

  const btn = document.getElementById("signinBtn");
  btn.disabled = true;
  const origHtml = btn.innerHTML;
  btn.innerHTML = `<span class="spin"><i class="fa-solid fa-spinner"></i></span> Signing in…`;

  try {
    const res  = await fetch("/api/auth/login", {
      method:  "POST",
      headers: { 
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrfToken()
      },
      credentials: 'include',
      body:    JSON.stringify({ email, password }),
    });
    const data = await res.json();

    if (data.status === "success") {
      state.loggedIn = true;
      state.user     = data.user;
      await checkGeminiStatus();
      hideAuthModal();
      renderAuthUI();
      loadSessions();
      notify("Welcome back, " + data.user.name + "! 👋", "success");
    } else {
      showGeneralError("signinGeneralErr", data.message || "Invalid credentials");
    }
  } catch (e) {
    showGeneralError("signinGeneralErr", "Network error. Please try again.");
  } finally {
    btn.disabled = false;
    btn.innerHTML = origHtml;
  }
}

async function doSignup() {
  clearAuthErrors();
  const name     = document.getElementById("signupName").value.trim();
  const email    = document.getElementById("signupEmail").value.trim();
  const password = document.getElementById("signupPassword").value;

  let hasError = false;
  if (!name)     { showFieldError("signupName",     "signupNameErr", "Name is required"); hasError = true; }
  if (!email)    { showFieldError("signupEmail",    "signupEmailErr", "Email is required"); hasError = true; }
  if (!password) { showFieldError("signupPassword", "signupPassErr",  "Password is required"); hasError = true; }
  if (hasError)  return;

  const btn = document.getElementById("signupBtn");
  btn.disabled = true;
  const origHtml = btn.innerHTML;
  btn.innerHTML = `<span class="spin"><i class="fa-solid fa-spinner"></i></span> Creating account…`;

  try {
    const res  = await fetch("/api/auth/signup", {
      method:  "POST",
      headers: { 
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrfToken()
      },
      credentials: 'include',
      body:    JSON.stringify({ name, email, password }),
    });
    const data = await res.json();

    if (data.status === "success") {
      state.loggedIn = true;
      state.user     = data.user;
      await checkGeminiStatus();   // a guest key added before signup still works
      hideAuthModal();
      renderAuthUI();
      loadSessions();
      notify("Account created! Welcome, " + data.user.name + " 🎉", "success");
      setTimeout(() => focusApiKeyInput(), 600);
    } else {
      showGeneralError("signupGeneralErr", data.message || "Signup failed");
    }
  } catch (e) {
    showGeneralError("signupGeneralErr", "Network error. Please try again.");
  } finally {
    btn.disabled = false;
    btn.innerHTML = origHtml;
  }
}

async function doLogout() {

  try {
    const res = await fetch("/api/auth/logout", {
      method: "POST",
      headers: { "X-CSRFToken": getCsrfToken() },
      credentials: "include",
    });
    await res.json().catch(() => ({}));
  } catch (e) {
    console.error("Logout error:", e);
  }

  state.loggedIn = false;
  state.user = null;
  state.hasGeminiKey = false;
  state.currentSessionId = null;
  state.currentSession = null;
  state.sessions = [];
  setSessionUrl(null, true);

  await checkGeminiStatus();
  renderAuthUI();

  // UI cleanup
  const list = document.getElementById("sessionsList");
  if (list) list.querySelectorAll(".ins-session-item").forEach(el => el.remove());

  const empty = document.getElementById("sessionsEmpty");
  if (empty) empty.style.display = "block";

  const chat = document.getElementById("insChatArea");
  if (chat) chat.classList.remove("active");

  const welcome = document.getElementById("insWelcome");
  if (welcome) welcome.style.display = "flex";

  const title = document.getElementById("currentSessionTitle");
  if (title) title.textContent = "Infinsight";

  const badge = document.getElementById("currentSessionBadge");
  if (badge) {
    badge.textContent = "AI Analyst";
    badge.className = "ins-session-badge none";
  }

  showAuthModal();
  notify("Signed out successfully.", "info");
}

// Helper to get CSRF token
function getCookie(name) {
  // First try to get it from the meta tag (best for HttpOnly cookies)
  if (name === 'csrftoken') {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) return meta.getAttribute('content');
  }

  let cookieValue = null;
  if (document.cookie && document.cookie !== '') {
    const cookies = document.cookie.split(';');
    for (let i = 0; i < cookies.length; i++) {
      const cookie = cookies[i].trim();
      if (cookie.substring(0, name.length + 1) === (name + '=')) {
        cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
        break;
      }
    }
  }
  return cookieValue;
}

function googleLogin() {
  const next = window.location.pathname;
  window.location.href = `/auth/google?flow=signin&next=${encodeURIComponent(next)}`;
}

function togglePwd(inputId, btn) {
  const input = document.getElementById(inputId);
  if (!input) return;
  const isHidden = input.type === "password";
  input.type = isHidden ? "text" : "password";
  btn.querySelector("i").className = isHidden ? "fa-regular fa-eye-slash" : "fa-regular fa-eye";
}

// ── API Key Management ───────────────────────────────────────────
async function checkGeminiStatus() {
  try {
    const res  = await fetch("/infinsight/guest/status/", { credentials: 'include' });
    const data = await res.json();
    if (data.status === "success") {
      state.hasGeminiKey     = !!data.has_own_key;
      state.keySource        = data.key_source;
      state.freeUploadsLeft  = data.free_uploads_left;
      state.freeMessagesLeft = data.free_messages_left;
      state.freeMaxMb        = data.free_max_file_mb;
      state.guestTtlHours    = data.guest_ttl_hours;
    }
  } catch (e) {
    state.hasGeminiKey = false;
  }
  updateApikeyDot();
  renderGuestBanner();
}

/* Shown next to both upload boxes: what happens to the file */
function renderPrivacyNote() {
  const kept = state.loggedIn
    ? "It is kept until you delete its session."
    : `It is deleted with its chats after ${state.guestTtlHours} hours, unless you sign in before then.`;
  document.querySelectorAll("[data-privacy-note]").forEach(el => {
    el.innerHTML = `Your file is stored encrypted and other users cannot open it. ${kept} ` +
      `To answer you, its text goes to Google Gemini and a search index at Pinecone. ` +
      `<a href="/privacy" target="_blank" onclick="event.stopPropagation()">Privacy Policy</a>`;
  });
}

function renderGuestBanner() {
  renderPrivacyNote();
  const banner = document.getElementById("guestBanner");
  const text = document.getElementById("guestBannerText");
  const mb = maxUploadMb();
  const dh = document.getElementById("welcomeDropHint");
  if (dh) dh.textContent = `CSV, Excel, or PDF (max. ${mb}MB)`;
  const mh = document.getElementById("modalDropHint");
  if (mh) mh.textContent = `CSV, Excel (.xlsx/.xls), PDF — max ${mb}MB`;
  if (!banner || !text) return;
  if (state.loggedIn) { banner.classList.remove("visible"); return; }

  const ttl = state.guestTtlHours;
  if (state.hasGeminiKey) {
    text.innerHTML = `<strong>Guest mode</strong> with your API key — unlimited files &amp; chat. ` +
      `Your files and chats are deleted after ${ttl} hours. ` +
      `<button type="button" class="ins-nokey-link" onclick="showAuthModal()">Sign in</button> to keep your key.`;
  } else {
    const u = state.freeUploadsLeft, m = state.freeMessagesLeft;
    text.innerHTML = `<strong>Guest mode</strong> — ${u} free upload${u === 1 ? '' : 's'} (max ${state.freeMaxMb}MB) ` +
      `and ${m} free message${m === 1 ? '' : 's'} left. Data is deleted after ${ttl} hours. ` +
      `<button type="button" class="ins-nokey-link" onclick="showAuthModal()">Sign in</button> ` +
      `and add your Gemini key to continue for more.`;
  }
  banner.classList.add("visible");
}

function onFreeLimit(message) {
  notify(message || "Free limit reached. Add your Gemini API key or sign in.", "error");
  checkGeminiStatus();
  focusApiKeyInput();
}

function updateApikeyDot() {
  const dot   = document.getElementById("apikeyStatusDot");
  const input = document.getElementById("sidebarGeminiKey");
  const banner = document.getElementById("nokeyBanner");

  if (dot) dot.className = "ins-apikey-status" + (state.hasGeminiKey ? " ok" : "");
  if (input) input.placeholder = state.hasGeminiKey ? "••••••••••••••••" : "AIza…";
  if (banner) {
    if (!state.hasGeminiKey && state.loggedIn) {
      banner.classList.add("visible");
    } else {
      banner.classList.remove("visible");
    }
  }
}

async function saveGeminiKey() {
  const input = document.getElementById("sidebarGeminiKey");
  const btn   = document.getElementById("sidebarApikeySaveBtn");
  const key   = input.value.trim();

  if (!key) {
    notify("Please enter your Gemini API key.", "error");
    input.focus();
    return;
  }

  btn.disabled = true;
  const origText = btn.textContent;
  btn.textContent = "Saving…";

  try {
    const url = state.loggedIn ? "/api/keys/save" : "/infinsight/guest/key/";
    const res  = await fetch(url, {
      method:  "POST",
      headers: { 
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrfToken()
      },
      credentials: 'include',
      body:    JSON.stringify({ gemini: key }),
    });
    const data = await res.json();

    if (data.status === "success") {
      input.value = "";
      await checkGeminiStatus();
      notify(state.loggedIn ? "Gemini API key saved ✓" : "Key saved for this browser (24 hours) ✓", "success");
    } else {
      notify(data.message || "Failed to save key.", "error");
    }
  } catch (e) {
    notify("Network error. Please try again.", "error");
  } finally {
    btn.disabled = false;
    btn.textContent = origText;
  }
}

function focusApiKeyInput() {
  const input = document.getElementById("sidebarGeminiKey");
  if (input) {
    window.HerosShell?.openMobileSidebar();
    setTimeout(() => input.focus(), 100);
  }
}

// ── Theme ──────────────────────────────────────────────────────
function toggleInsTheme() {
  if (window.HerosTheme) { HerosTheme.toggle(); return; }
  const cur = document.documentElement.getAttribute("data-theme") || "dark";
  document.documentElement.setAttribute("data-theme", cur === "dark" ? "light" : "dark");
}

/* Chart.js colours follow the active theme */
function applyChartTheme() {
  document.querySelectorAll(".ins-diagram").forEach(drawDiagram);
  if (!window.Chart) return;
  const css = getComputedStyle(document.documentElement);
  Chart.defaults.color = css.getPropertyValue("--text-muted").trim() || "#686e62";
  Chart.defaults.borderColor = css.getPropertyValue("--border").trim() || "#dfe1d4";
  Chart.defaults.font.family = css.getPropertyValue("--font-sans").trim() || "Inter, sans-serif";
  document.querySelectorAll(".ins-auto-chart").forEach(drawChart);
}

// ── Sidebar ────────────────────────────────────────────────────
function toggleInsSidebar() {
  if (window.HerosShell) { HerosShell.toggleSidebar(); return; }
  const sb = document.getElementById("sidebar");
  const bd = document.getElementById("sidebarBackdrop");
  sb.classList.toggle("open");
  bd?.classList.toggle("visible", sb.classList.contains("open"));
}


// ── Notification ───────────────────────────────────────────────
function notify(msg, type = "info") {
  const el = document.getElementById("insNotif");
  if (!el) return;
  el.textContent = msg;
  el.className = `ins-notif show ${type}`;
  setTimeout(() => el.classList.remove("show"), 3500);
}

// ── Load sessions ──────────────────────────────────────────────
async function loadSessions() {
  try {
    const res = await fetch("/infinsight/sessions/", { credentials: 'include' });
    if (!res.ok) return;
    const data = await res.json();
    if (data.status !== "success") return;
    state.sessions = data.sessions;
    renderSessionsList();
  } catch (e) {
    console.error("Load sessions:", e);
  } finally {
    const skeleton = document.getElementById("sessionsSkeleton");
    if (skeleton) { skeleton.remove(); renderSessionsList(); }
  }
}

function renderSessionsList() {
  const list = document.getElementById("sessionsList");
  const empty = document.getElementById("sessionsEmpty");
  if (!list || !empty) return;

  // Remove all session items (keep empty state)
  list.querySelectorAll(".ins-session-item").forEach(el => el.remove());

  if (!state.sessions.length) {
    empty.style.display = document.getElementById("sessionsSkeleton") ? "none" : "block";
    return;
  }
  empty.style.display = "none";

  state.sessions.forEach(s => {
    const item = document.createElement("div");
    item.className = "ins-session-item" + (s.session_id === state.currentSessionId ? " active" : "");
    item.dataset.sessionId = s.session_id;

    const icon = fileIcon(s.file_type);
    const msgs = s.message_count;
    const when = new Date(s.updated_at).toLocaleDateString();
    let expiry = "";
    if (s.expires_at) {
      const hrs = Math.max(0, Math.ceil((new Date(s.expires_at) - Date.now()) / 3600000));
      expiry = ` · <span class="ins-session-expiry" title="Temporary guest session">deletes in ${hrs}h</span>`;
    }

    item.innerHTML = `
      <div class="ins-session-icon ${s.file_type}"><i class="${icon}"></i></div>
      <div class="ins-session-info">
        <div class="ins-session-name">${esc(s.session_name)}</div>
        <div class="ins-session-meta">${msgs} msg${msgs !== 1 ? 's' : ''} · ${when}${expiry}</div>
      </div>
      <div class="ins-status-dot ${s.status}"></div>
      <button class="ins-session-btn" onclick="renameSession('${s.session_id}', event)" title="Rename" aria-label="Rename session">
        <i class="fa-solid fa-pen"></i>
      </button>
      <button class="ins-session-btn ins-session-del" onclick="deleteSession('${s.session_id}', event)" title="Delete">
        <i class="fa-solid fa-trash"></i>
      </button>
    `;
    item.addEventListener("click", () => openSession(s.session_id));
    list.appendChild(item);
  });
}

function fileIcon(type) {
  const icons = { csv: "fa-solid fa-file-csv", excel: "fa-solid fa-file-excel", pdf: "fa-solid fa-file-pdf" };
  return icons[type] || "fa-solid fa-file";
}

// ── Open session ───────────────────────────────────────────────
async function openSession(sessionId, { push = true } = {}) {
  const uncover = HerosShell.coverWithSkeleton(document.getElementById(state.currentSession ? "insMessages" : "insWelcome"));
  try {
    const res = await fetch(`/infinsight/session/${sessionId}/`, { credentials: 'include' });
    const data = await res.json().catch(() => ({}));
    if (data.status !== "success") {
      notify("Could not load session.", "error");
      // A link to a session that is gone, or is someone else's
      if (sessionIdFromUrl() === String(sessionId).toLowerCase()) setSessionUrl(null, true);
      return;
    }
    if (push) setSessionUrl(sessionId);

    state.currentSessionId = sessionId;
    state.currentSession = data.session;

    // Update topbar
    const titleEl = document.getElementById("currentSessionTitle");
    if (titleEl) titleEl.textContent = data.session.session_name;
    const badge = document.getElementById("currentSessionBadge");
    if (badge) {
      badge.textContent = data.session.file_type.toUpperCase();
      badge.className = `ins-session-badge ${data.session.file_type}`;
    }

    // Show chat area
    const welcome = document.getElementById("insWelcome");
    if (welcome) welcome.style.display = "none";
    const chatArea = document.getElementById("insChatArea");
    if (chatArea) chatArea.classList.add("active");

    // Render messages
    const messagesEl = document.getElementById("insMessages");
    if (messagesEl) {
      messagesEl.innerHTML = "";
      data.messages.forEach(m => {
        appendMessage("user", m.user_message);
        appendMessage("ai", m.ai_response, m.model_used);
      });
      scrollToBottom();
    }

    // Processing banner
    if (data.session.status === "processing") {
      startPolling(sessionId);
    } else {
      stopPolling();
      const banner = document.getElementById("processingBanner");
      if (banner) banner.classList.remove("visible");
    }

    // Update sidebar active state
    renderSessionsList();

    // Close sidebar on mobile
    window.HerosShell?.closeMobileSidebar();

  } catch (e) {
    notify("Failed to load session.", "error");
  } finally {
    uncover();
  }
}

// ── Status polling (for processing sessions) ───────────────────
function startPolling(sessionId) {
  const banner = document.getElementById("processingBanner");
  if (banner) banner.classList.add("visible");
  stopPolling();
  state.polling = setInterval(async () => {
    try {
      const res = await fetch(`/infinsight/session/${sessionId}/status/`, { credentials: 'include' });
      const data = await res.json();
      if (data.session_status === "ready") {
        stopPolling();
        if (banner) banner.classList.remove("visible");
        notify("File indexed! You can now ask questions.", "success");
        // Refresh sessions list
        await loadSessions();
        renderSessionsList();
        // Update current session
        if (state.currentSession) state.currentSession.status = "ready";
      } else if (data.session_status === "error") {
        stopPolling();
        if (banner) banner.classList.remove("visible");
        notify("Indexing failed: " + (data.error || "Unknown error"), "error");
      }
    } catch (e) {}
  }, 4000);
}

function stopPolling() {
  if (state.polling) { clearInterval(state.polling); state.polling = null; }
}

// ── Message rendering ──────────────────────────────────────────
function appendMessage(role, content, model = "") {
  const messagesEl = document.getElementById("insMessages");
  if (!messagesEl) return;
  const row = document.createElement("div");
  row.className = "ins-msg-row";

  const isUser = role === "user";
  const avatarLabel = isUser ? "Y" : "<img src='/static/images/heros-face.png' alt='Infinsight'>";
  const senderLabel = isUser ? "You" : "Infinsight";

  row.innerHTML = `
    <div class="ins-avatar ${isUser ? 'user' : 'ai'}">${avatarLabel}</div>
    <div class="ins-msg-content ${isUser ? 'user' : 'ai'}">
      <div class="ins-sender-row">
        <div class="ins-sender ${isUser ? 'user' : 'ai'}">${senderLabel}</div>
        <button class="ins-copy-msg-btn" title="Copy" onclick="insCopyMsg(this)"><i class="fa-regular fa-copy"></i></button>
      </div>
      <div class="ins-bubble">${isUser ? esc(content) : renderMarkdown(content)}</div>
    </div>
  `;
  messagesEl.appendChild(row);

  row.querySelectorAll(".ins-auto-chart").forEach(drawChart);
  row.querySelectorAll(".ins-diagram").forEach(drawDiagram);
}

// ── Charts (Chart.js) and diagrams (Mermaid) ───────────────────
// Series colours in a fixed order that stays readable for colour-blind people, per theme
const CHART_COLORS = {
  light: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
  dark: ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
};

function isDarkTheme() {
  const set = document.documentElement.getAttribute("data-theme");
  return set ? set === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function drawChart(canvas) {
  try {
    const config = JSON.parse(decodeURIComponent(canvas.dataset.chartConfig));
    styleChart(config);
    const bars = config.options.indexAxis === "y" ? (config.data.labels || []).length : 0;
    canvas.parentElement.style.height = bars > 8 ? Math.min(bars * 30 + 90, 900) + "px" : "";
    Chart.getChart(canvas)?.destroy();
    new Chart(canvas, config);
  } catch (e) {
    console.error("Failed to draw the chart:", e);
    canvas.parentElement.outerHTML = codeBlock("chart", esc(decodeURIComponent(canvas.dataset.chartConfig)));
  }
}

/* The AI chooses the type and the numbers; the look is always ours */
function styleChart(config) {
  const colors = CHART_COLORS[isDarkTheme() ? "dark" : "light"];
  const round = ["pie", "doughnut", "polarArea"].includes(config.type);
  const surface = cssVar("--surface");
  const sets = config.data.datasets;
  sets.forEach((set, i) => {
    const color = colors[i % colors.length];
    const type = set.type || config.type;
    if (round) {
      Object.assign(set, { backgroundColor: set.data.map((_, n) => colors[n % colors.length]), borderColor: surface, borderWidth: 2 });
    } else if (type === "bar") {
      Object.assign(set, { backgroundColor: color, borderColor: surface, borderWidth: sets.length > 1 ? 1 : 0, borderRadius: 4, maxBarThickness: 44 });
    } else {
      Object.assign(set, {
        borderColor: color, borderWidth: 2, pointBackgroundColor: color, pointBorderColor: surface, pointHoverRadius: 6,
        pointRadius: type === "line" && set.data.length > 40 ? 0 : 4, backgroundColor: color + (type === "line" || type === "radar" ? "22" : "cc"),
      });
    }
  });
  const options = config.options = config.options || {};
  options.responsive = true;
  options.maintainAspectRatio = false;
  const points = ["scatter", "bubble"].includes(config.type);
  if (!round) options.interaction = { mode: points ? "nearest" : "index", intersect: points, axis: options.indexAxis === "y" ? "y" : "x" };
  options.plugins = options.plugins || {};
  options.plugins.legend = { ...options.plugins.legend, display: round || sets.length > 1, position: "bottom" };
}

let mermaidLoading = null;
let diagramCount = 0;

/* Mermaid is large, so it is loaded with the first diagram only */
function loadMermaid() {
  mermaidLoading = mermaidLoading || new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js";
    script.integrity = "sha384-EOXBFmc3gx5mb+vn0vPvvGqACToJD24hhacX5Yx+8NUUQrHIle/Qi5Bg9o3zKwW2";
    script.crossOrigin = "anonymous";
    script.onload = () => resolve(window.mermaid);
    script.onerror = () => { mermaidLoading = null; script.remove(); reject(new Error("Mermaid could not be loaded")); };
    document.head.appendChild(script);
  });
  return mermaidLoading;
}

/*
 * A file can hold hidden instructions for the AI, so a diagram may only draw text: no settings, pictures,
 * links to other sites or HTML (except <br>), which could send data out.
 */
function plainDiagram(source) {
  return source
    .replace(/^\s*---\n[\s\S]*?\n---\n/, "")
    .replace(/%%\{[\s\S]*?(\}%%|$)/g, "")
    .replace(/@\{[\s\S]*?(\}|$)/g, "")
    .replace(/url\s*\(/gi, "(")
    .replace(/<\s*\/?\s*(?!br\s*\/?>|\w+>>)[a-z][^>]*(>|$)/gi, "");
}

/* Mind maps and timelines take their colours from a numbered scale */
function diagramScale() {
  const scale = { git0: cssVar("--primary"), gitBranchLabel0: cssVar("--on-primary") };
  for (let i = 0; i < 12; i++) Object.assign(scale, { ["cScale" + i]: cssVar("--border-strong"), ["cScaleLabel" + i]: cssVar("--text") });
  return scale;
}

async function drawDiagram(box) {
  const source = plainDiagram(decodeURIComponent(box.dataset.diagram));
  try {
    const mermaid = await loadMermaid();
    mermaid.initialize({
      startOnLoad: false, securityLevel: "strict", suppressErrorRendering: true, theme: "base",
      fontFamily: cssVar("--font-sans") || "Inter, sans-serif",
      themeVariables: {
        darkMode: isDarkTheme(), background: cssVar("--surface"), primaryColor: cssVar("--surface-2"),
        primaryTextColor: cssVar("--text"), primaryBorderColor: cssVar("--accent"), lineColor: cssVar("--text-muted"),
        textColor: cssVar("--text"), secondaryColor: cssVar("--surface-2"), tertiaryColor: cssVar("--surface"),
        edgeLabelBackground: cssVar("--surface"), ...diagramScale(),
      },
    });
    const { svg } = await mermaid.render("insDiagram" + ++diagramCount, source);
    box.innerHTML = svg;
  } catch (e) {
    console.error("Failed to draw the diagram:", e);
    box.outerHTML = "<p>This diagram could not be drawn. Ask again, or use its text below.</p>" + codeBlock("mermaid", esc(source));
  }
}

function insCopyMsg(btn) {
  const bubble = btn.closest('.ins-msg-content')?.querySelector('.ins-bubble');
  if (!bubble) return;
  navigator.clipboard.writeText(bubble.innerText || bubble.textContent).then(() => {
    btn.innerHTML = '<i class="fa-solid fa-check"></i>';
    btn.style.color = 'var(--ins-success)';
    setTimeout(() => { btn.innerHTML = '<i class="fa-regular fa-copy"></i>'; btn.style.color = ''; }, 2000);
  }).catch(err => console.error('Copy failed:', err));
}

function insCopyCodeBlock(btn) {
  const code = btn.closest('.ins-code-block')?.querySelector('code');
  if (!code) return;
  navigator.clipboard.writeText(code.innerText).then(() => {
    btn.innerHTML = '<i class="fa-solid fa-check"></i>';
    btn.style.color = 'var(--ins-success)';
    setTimeout(() => { btn.innerHTML = '<i class="fa-regular fa-copy"></i>'; btn.style.color = ''; }, 2000);
  });
}

function updateTypingStatus(msg) {
  const statusEl = document.getElementById("insStatusText");
  if (statusEl) {
    statusEl.innerText = msg;
  }
}

function appendTyping() {
  const messagesEl = document.getElementById("insMessages");
  if (!messagesEl) return null;
  const row = document.createElement("div");
  row.className = "ins-msg-row";
  row.id = "ins-typing-row";
  row.innerHTML = `
    <div class="ins-avatar ai"><img src='/static/images/heros-face.png' alt='Infinsight'></div>
    <div class="ins-msg-content ai">
      <div class="ins-sender ai">Infinsight</div>
      <div class="ins-typing">
        <svg class="pl" viewBox="0 0 128 128" width="1.5em" height="1.5em" xmlns="http://www.w3.org/2000/svg">
          <g fill="none" stroke-linecap="round" stroke-width="8" stroke="var(--ins-accent2)">
            <circle class="pl__ring1" cx="64" cy="64" r="60" stroke-dasharray="376.237 376.237" />
            <circle class="pl__ring2" cx="64" cy="64" r="52.4" stroke-dasharray="329.207 329.207" />
            <circle class="pl__ring3" cx="64" cy="64" r="45.9" stroke-dasharray="288.448 288.448" />
            <circle class="pl__ring4" cx="64" cy="64" r="40.4" stroke-dasharray="253.960 253.960" />
            <circle class="pl__ring5" cx="64" cy="64" r="35.9" stroke-dasharray="225.742 225.742" />
            <circle class="pl__ring6" cx="64" cy="64" r="32.4" stroke-dasharray="203.795 203.795" />
          </g>
        </svg>
        <span class="ins-status-text" id="insStatusText">Starting analysis...</span>
      </div>
    </div>
  `;
  messagesEl.appendChild(row);
  scrollToBottom();
  return row;
}

function removeTyping() {
  const el = document.getElementById("ins-typing-row");
  if (el) el.remove();
}

function scrollToBottom() {
  const el = document.getElementById("insMessages");
  if (el) el.scrollTop = el.scrollHeight;
}

// ── Simple Markdown renderer ───────────────────────────────────
function renderMarkdown(text) {
  let html = esc(text);

  // Code blocks (before inline code)
  const unesc = (s) => s.replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#039;/g, "'");

  html = html.replace(/```([a-z0-9+# ]*)\n?([\s\S]*?)```/gi, (_, lang, code) => {
    const language = (lang || '').trim().toLowerCase();

    if (language === 'mermaid') {
      return `<div class="ins-diagram" data-diagram="${encodeData(unesc(code.trim()))}"></div>`;
    }

    // A chart: ```json chart, or plain ```json that holds one
    if (['json chart', 'chart', 'json'].includes(language)) {
      try {
        const rawJson = unesc(code.trim());
        const config = JSON.parse(rawJson);
        if (config.type && Array.isArray(config.data?.datasets)) {
          return `<div class="ins-chart-container"><canvas class="ins-auto-chart" data-chart-config="${encodeData(rawJson)}"></canvas></div>`;
        }
      } catch (e) {
        console.error("Invalid chart JSON:", e);
        // Fallback to normal rendering if JSON is invalid
      }
    }

    return codeBlock(language, code.trim());
  });
  // Inline code
  html = html.replace(/`([^`]+)`/g, '<code>$1</code>');
  // Bold
  html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  // Italic
  html = html.replace(/\*([^*]+)\*/g, '<em>$1</em>');
  // Headings
  html = html.replace(/^### (.+)$/gm, '<h3>$1</h3>');
  html = html.replace(/^## (.+)$/gm, '<h2>$1</h2>');
  html = html.replace(/^# (.+)$/gm, '<h1>$1</h1>');
  // Unordered list
  html = html.replace(/^\- (.+)$/gm, '<li>$1</li>');
  html = html.replace(/(<li>.*<\/li>(\n)?)+/g, m => `<ul>${m}</ul>`);
  // Ordered list
  html = html.replace(/^\d+\. (.+)$/gm, '<li>$1</li>');
  // Tables
  html = renderTable(html);
  // Line breaks
  html = html.replace(/\n\n/g, '</p><p>').replace(/\n/g, '<br>');
  html = '<p>' + html + '</p>';
  // Clean up empty p tags
  html = html.replace(/<p><\/p>/g, '');

  return html;
}

/* `code` is already escaped */
function codeBlock(language, code) {
  return `
      <div class="ins-code-block">
        <div class="ins-code-header">
          <span>${language || 'code'}</span>
          <button class="ins-copy-msg-btn" onclick="insCopyCodeBlock(this)" title="Copy code"><i class="fa-regular fa-copy"></i></button>
        </div>
        <pre><code class="language-${language}">${code}</code></pre>
      </div>`;
}

/* For a data- attribute; * would be read as bold by the rules after the code blocks */
function encodeData(text) {
  return encodeURIComponent(text).replace(/\*/g, "%2A");
}

function renderTable(html) {
  // Robust table detection: optional leading pipes, requires separator with at least one dash and at least one pipe
  const tableRegex = /^([ \t]*\|?.*\|.*)\n([ \t]*\|?[:\- ]*[-]+[:\- ]*\|[:\- |]*)\n((?:[ \t]*\|?.*\|.*\n?)*)/gm;
  return html.replace(tableRegex, tableText => {
    const rows = tableText.trim().split('\n');
    if (rows.length < 2) return tableText;

    const parseRow = (row) => {
      return row.trim().replace(/^\||\|$/g, '').split('|').map(c => {
        let cell = c.trim();
        // Restore <br> if it was escaped by esc() earlier
        cell = cell.replace(/&lt;br\s*\/?&gt;/gi, '<br>');
        return cell;
      });
    };

    const headers = parseRow(rows[0]).map(c => `<th>${c}</th>`).join('');
    const bodyRows = rows.slice(2).map(r => {
      const cells = parseRow(r).map(c => `<td>${c}</td>`).join('');
      return `<tr>${cells}</tr>`;
    }).join('');

    return `<div class="ins-table-wrap"><table><thead><tr>${headers}</tr></thead><tbody>${bodyRows}</tbody></table></div>`;
  });
}

function esc(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

// ── Send message ───────────────────────────────────────────────
async function sendInsMessage() {
  const input = document.getElementById("insInput");
  if (!input) return;
  const msg = input.value.trim();
  if (!msg || !state.currentSessionId) return;

  if (state.currentSession && state.currentSession.status === "processing") {
    notify("File is still being indexed. Please wait.", "info");
    return;
  }

  input.value = "";
  input.style.height = "auto";
  const sendBtn = document.getElementById("insSendBtn");
  if (sendBtn) sendBtn.disabled = true;

  appendMessage("user", msg);
  const typingRow = appendTyping();
  scrollToBottom();

  try {
    const res = await fetch("/infinsight/chat/", {
      method: "POST",
      headers: { 
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrfToken()
      },
      credentials: 'include',
      body: JSON.stringify({ session_id: state.currentSessionId, message: msg }),
    });

    if (!res.ok) {
      removeTyping();
      const err = await res.json().catch(() => ({}));
      appendMessage("ai", err.message || ("HTTP Error " + res.status));
      scrollToBottom();
      if (err.code === "free_limit" || err.code === "no_key") onFreeLimit(err.message);
      return;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let newlineIdx;
      while ((newlineIdx = buffer.indexOf("\n\n")) !== -1) {
        const chunk = buffer.slice(0, newlineIdx);
        buffer = buffer.slice(newlineIdx + 2);

        if (chunk.startsWith("data: ")) {
          try {
            const data = JSON.parse(chunk.substring(6));
            if (data.type === "status") {
              updateTypingStatus(data.message);
            } else if (data.type === "final") {
              removeTyping();
              if (data.skills && data.skills.length) appendSkillNote(data.skills);
              if (data.error && data.error !== "session_not_ready") {
                 appendMessage("ai", "" + data.reply);
              } else {
                 appendMessage("ai", data.reply, data.model);
              }
              if (typeof data.free_messages_left === "number") {
                state.freeMessagesLeft = data.free_messages_left;
                renderGuestBanner();
                if (data.free_messages_left === 0) onFreeLimit("That was your last free message. Add your Gemini key or sign in to continue.");
              }
              await loadSessions();
              renderSessionsList();

              const rows = document.querySelectorAll('.ins-msg-row');
              const lastRow = rows[rows.length - 1];
              const el = document.getElementById("insMessages");
              if (lastRow && el) el.scrollTo({ top: Math.max(0, lastRow.offsetTop - 20), behavior: 'smooth' });
            }
          } catch (e) {
            console.error("Error parsing SSE chunk:", e);
          }
        }
      }
    }
  } catch (e) {
    removeTyping();
    appendMessage("ai", "Network error. Please try again.");
    scrollToBottom();
  }
}

function handleInsKey(e) {
  if (insSkillKey(e)) return;
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendInsMessage();
  }
}

function insAutoResize(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 180) + "px";
}

function insToggleSend() {
  const input = document.getElementById("insInput");
  const sendBtn = document.getElementById("insSendBtn");
  if (input && sendBtn) {
    const val = input.value.trim();
    sendBtn.disabled = !val;
  }
}

// ── Upload gate (auth + API key checks) ──────────────────────────
// One file at a time: wait while one is uploading or still being processed
// (a session still processing after 10 minutes is taken as stuck, as on the server)
const processing = () => state.sessions.some(s =>
  s.status === "processing" && Date.now() - new Date(s.created_at).getTime() < 10 * 60 * 1000);

async function uploadBusy() {
  if (!state.uploading && processing()) {
    await loadSessions();          // the list may be older than the indexing
    renderSessionsList();
  }
  if (!state.uploading && !processing()) return false;
  notify("A file is still uploading or being processed. Please wait until it is ready.", "error");
  return true;
}

async function handleUploadClick() {
  if (await uploadBusy()) return;
  if (!state.loggedIn) {
    // Guest: own key → unlimited; otherwise the free upload
    if (state.hasGeminiKey || state.freeUploadsLeft > 0) { openUploadModal(); return; }
    onFreeLimit("You have used your free upload. Add your Gemini API key or sign in to upload more.");
    return;
  }
  if (!state.hasGeminiKey) {
    notify("Gemini API key not configured. Please provide your api key", "error");
    const banner = document.getElementById("nokeyBanner");
    if (banner) banner.classList.add("visible");
    focusApiKeyInput();
    return;
  }
  openUploadModal();
}

// ── Upload modal ───────────────────────────────────────────────
function openUploadModal() {
  const modal = document.getElementById("insUploadModal");
  if (modal) modal.classList.add("active");
}

function closeUploadModal() {
  const modal = document.getElementById("insUploadModal");
  if (modal) modal.classList.remove("active");
  clearSelectedFile();
}

function handleModalDrag(e) {
  e.preventDefault();
  const drop = document.getElementById("insFileDrop");
  if (drop) drop.classList.add("drag-over");
}

function handleModalDrop(e) {
  e.preventDefault();
  const drop = document.getElementById("insFileDrop");
  if (drop) drop.classList.remove("drag-over");
  const files = e.dataTransfer.files;
  if (files.length) applySelectedFile(files[0]);
}

function handleWelcomeDrag(e) { e.preventDefault(); const dz = document.getElementById("welcomeDropZone"); if (dz) dz.classList.add("drag-over"); }
function handleWelcomeDrop(e) {
  e.preventDefault();
  const dz = document.getElementById("welcomeDropZone");
  if (dz) dz.classList.remove("drag-over");
  const files = e.dataTransfer.files;
  if (files.length) uploadBusy().then(busy => { if (!busy) { openUploadModal(); setTimeout(() => applySelectedFile(files[0]), 100); } });
}

function handleFileSelect(input) {
  if (input.files.length) applySelectedFile(input.files[0]);
}

function applySelectedFile(file) {
  const allowed = ["csv", "xlsx", "xls", "pdf"];
  const ext = file.name.split(".").pop().toLowerCase();
  if (!allowed.includes(ext)) { notify(`File type ".${ext}" not supported.`, "error"); return; }
  const maxMb = maxUploadMb();
  if (file.size > maxMb * 1024 * 1024) {
    notify(maxMb < MAX_FILE_MB
      ? `Free upload is limited to ${maxMb}MB. Add your Gemini key for up to ${MAX_FILE_MB}MB.`
      : `File too large. Max ${maxMb}MB.`, "error");
    return;
  }

  state.selectedFile = file;

  const nameEl = document.getElementById("selectedFileName");
  const sizeEl = document.getElementById("selectedFileSize");
  const display = document.getElementById("selectedFileDisplay");
  const drop = document.getElementById("insFileDrop");
  const submit = document.getElementById("uploadSubmitBtn");

  if (nameEl) nameEl.textContent = file.name;
  if (sizeEl) sizeEl.textContent = formatBytes(file.size);
  if (display) display.classList.add("visible");
  if (drop) drop.classList.add("has-file");
  if (submit) submit.disabled = false;
}

function clearSelectedFile() {
  state.selectedFile = null;
  const display = document.getElementById("selectedFileDisplay");
  const drop = document.getElementById("insFileDrop");
  const submit = document.getElementById("uploadSubmitBtn");
  const input = document.getElementById("insFileInput");
  const progress = document.getElementById("uploadProgress");
  const bar = document.getElementById("uploadProgressBar");

  if (display) display.classList.remove("visible");
  if (drop) drop.classList.remove("has-file");
  if (submit) {
    submit.disabled = true;
    submit.innerHTML = '<i class="fa-solid fa-rocket"></i> Start Analysis';
  }
  if (input) input.value = "";
  if (progress) progress.classList.remove("visible");
  if (bar) bar.style.width = "0%";
}

async function submitUpload() {
  if (!state.selectedFile || state.uploading) return;
  state.uploading = true;

  const btn = document.getElementById("uploadSubmitBtn");
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Uploading…';
  }

  // Show progress
  const progress = document.getElementById("uploadProgress");
  if (progress) progress.classList.add("visible");
  animateProgress();

  const formData = new FormData();
  formData.append("file", state.selectedFile);

  try {
    const res = await fetch("/infinsight/upload/", { 
      method: "POST", 
      headers: { "X-CSRFToken": getCsrfToken() },
      credentials: 'include',
      body: formData 
    });
    const data = await res.json();

    if (data.status === "success") {
      notify("File uploaded! Indexing started…", "success");
      closeUploadModal();
      checkGeminiStatus();
      await loadSessions();
      renderSessionsList();
      // Auto-open the new session
      openSession(data.session.session_id);
    } else {
      if (data.code === "free_limit") { closeUploadModal(); onFreeLimit(data.message); }
      else notify(data.message || "Upload failed.", "error");
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = '<i class="fa-solid fa-rocket"></i> Start Analysis';
      }
      if (progress) progress.classList.remove("visible");
    }
  } catch (e) {
    notify("Network error. Please try again.", "error");
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = '<i class="fa-solid fa-rocket"></i> Start Analysis';
    }
  } finally {
    state.uploading = false;
  }
}

function animateProgress() {
  const bar = document.getElementById("uploadProgressBar");
  if (!bar) return;
  let w = 0;
  const iv = setInterval(() => {
    w = Math.min(w + Math.random() * 8, 90);
    bar.style.width = w + "%";
    if (w >= 90) clearInterval(iv);
  }, 200);
}

// ── Delete session ─────────────────────────────────────────────
function renameSession(sessionId, e) {
  e.stopPropagation();
  const nameEl = e.target.closest(".ins-session-item").querySelector(".ins-session-name");
  HerosShell.inlineRename(nameEl, async (title) => {
    try {
      const res = await fetch(`/infinsight/session/${sessionId}/rename/`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
        credentials: 'include',
        body: JSON.stringify({ title })
      });
      const data = await res.json();
      if (data.status === "success") {
        const s = state.sessions.find(x => x.session_id === sessionId);
        if (s) s.session_name = data.session_name;
        if (state.currentSessionId === sessionId) {
          document.getElementById("currentSessionTitle").textContent = data.session_name;
        }
      } else {
        notify(data.message || "Rename failed.", "error");
      }
    } catch (err) {
      notify("Network error.", "error");
    }
    renderSessionsList();   // also puts the old name back if it failed
  });
}

async function deleteSession(sessionId, e) {
  e.stopPropagation();
  if (!confirm("Delete this analysis session? This cannot be undone.")) return;
  try {
    const res = await fetch(`/infinsight/session/${sessionId}/delete/`, { 
      method: "POST",
      headers: { "X-CSRFToken": getCsrfToken() },
      credentials: 'include'
    });
    const data = await res.json();
    if (data.status === "success") {
      notify("Session deleted.", "info");
      if (state.currentSessionId === sessionId) {
        showWelcome();
        setSessionUrl(null);
      }
      await loadSessions();
      renderSessionsList();
    } else {
      notify("Delete failed.", "error");
    }
  } catch (e) {
    notify("Network error.", "error");
  }
}

// ── Helpers ────────────────────────────────────────────────────
function formatBytes(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
}


// ── Skills: type / in a question ("/trend of sales by month") ─────────────
// The menu shows the skills that fit the open file (tables or PDF); the server adds their instructions.
let _insSkills = null, _skillItems = [], _skillIndex = 0, _skillStart = 0;

async function loadInsSkills() {
  if (!_insSkills) {
    try {
      const res = await fetch("/infinsight/skills/", { credentials: "include" });
      const data = await res.json();
      _insSkills = data.status === "success" ? data.skills : [];
    } catch (_) { return []; }
  }
  return _insSkills;
}

function _skillWordAtCursor(input) {
  const before = input.value.slice(0, input.selectionStart);
  const m = before.match(/(?:^|\s)\/([a-z0-9-]*)$/i);
  return m ? { word: m[1].toLowerCase(), start: before.length - m[1].length - 1 } : null;
}

function _skillFits(skill) {
  const type = state.currentSession && state.currentSession.file_type;
  const kind = type === "pdf" ? "document" : type ? "table" : "";
  return skill.files === "any" || !kind || skill.files === kind;
}

async function updateSkillMenu() {
  const input = document.getElementById("insInput");
  if (!input || !_skillWordAtCursor(input)) return closeSkillMenu();
  const skills = await loadInsSkills();
  const at = _skillWordAtCursor(input);
  if (!at) return closeSkillMenu();
  _skillStart = at.start;
  _skillItems = skills.filter(s => _skillFits(s) && (!at.word || s.name.includes(at.word) || s.description.toLowerCase().includes(at.word)));
  if (!_skillItems.length) return closeSkillMenu();
  _skillIndex = Math.min(_skillIndex, _skillItems.length - 1);
  let menu = document.getElementById("insSkillMenu");
  if (!menu) {
    menu = document.createElement("div");
    menu.id = "insSkillMenu";
    menu.className = "ins-skill-menu";
    menu.setAttribute("role", "listbox");
    menu.addEventListener("mousedown", (e) => {
      const row = e.target.closest(".ins-skill-item");
      if (row) { e.preventDefault(); pickSkill(+row.dataset.n); }
    });
    document.querySelector(".ins-input-wrap").prepend(menu);
  }
  menu.innerHTML = _skillItems.map((s, n) => `
    <div class="ins-skill-item${n === _skillIndex ? " active" : ""}" role="option" data-n="${n}" aria-selected="${n === _skillIndex}">
      <i class="fa-solid fa-wand-magic-sparkles"></i><b>/${esc(s.name)}</b><span>${esc(s.description)}</span>
    </div>`).join("");
  menu.hidden = false;
  menu.querySelector(".active")?.scrollIntoView({ block: "nearest" });
}

function closeSkillMenu() {
  const menu = document.getElementById("insSkillMenu");
  if (menu) menu.hidden = true;
  _skillItems = []; _skillIndex = 0;
}

function pickSkill(n) {
  const input = document.getElementById("insInput"), skill = _skillItems[n];
  if (!input || !skill) return;
  input.setRangeText(`/${skill.name} `, _skillStart, input.selectionStart, "end");
  closeSkillMenu();
  input.focus();
  insAutoResize(input); insToggleSend();
}

/* Arrow keys, Enter and Tab work in the menu while it is open. True when the key was used. */
function insSkillKey(e) {
  if (!_skillItems.length) return false;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    _skillIndex = (_skillIndex + (e.key === "ArrowDown" ? 1 : -1) + _skillItems.length) % _skillItems.length;
    updateSkillMenu();
  } else if (e.key === "Enter" || e.key === "Tab") {
    const at = _skillWordAtCursor(e.target);
    // The whole name is already typed: Enter sends the question as usual
    if (e.key === "Enter" && at && _skillItems[_skillIndex].name === at.word) { closeSkillMenu(); return false; }
    pickSkill(_skillIndex);
  } else if (e.key === "Escape") {
    closeSkillMenu();
  } else return false;
  e.preventDefault();
  return true;
}

/* A small line above the reply: which skills it used */
function appendSkillNote(names) {
  const el = document.getElementById("insMessages");
  if (!el) return;
  const note = document.createElement("div");
  note.className = "ins-skill-note";
  note.innerHTML = `<i class="fa-solid fa-wand-magic-sparkles"></i> Used ${names.map(n => "/" + esc(n)).join(", ")}`;
  el.appendChild(note);
}

(function initSkillMenu() {
  const input = document.getElementById("insInput");
  if (!input) return;
  input.addEventListener("input", updateSkillMenu);
  input.addEventListener("click", updateSkillMenu);
  input.addEventListener("blur", () => setTimeout(closeSkillMenu, 150));
})();
