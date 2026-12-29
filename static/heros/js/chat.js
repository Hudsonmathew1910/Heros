/* ════════════════════════════════════════════════════════════════
   Heros Chat — chat.js  (v6 redesign; derived from the v5 app.js)
   All v5 behaviour, endpoints and public function names are preserved.
   UI changes: class-based styling (no hard-coded colours), new message
   layout, shell integration (sidebar rail, model picker, empty state).
   ────────────────────────────────────────────────────────────────
   v5 notes:
   1. TTS / STT:  strips emojis AND links before speaking
   2. Toggle / Save animations fixed in Personalization modal
   3. Voice-chat AI reply panel is scrollable for long text
   4. AI waits 3 s of silence after user stops speaking, THEN replies
   5. TTS disabled for coding & file_handle modes
   6. Mute button added near input (default muted, no effect on voice chat)
   7. URLs in AI replies are rendered as clickable links
   8. Web search "Here is what I found for / Wikipedia:" prefix stripped
   ════════════════════════════════════════════════════════════════ */

/* ════════ GLOBAL STATE ════════ */

// --- CSRF Fetch Wrapper ---
(function() {
    const originalFetch = window.fetch;
    window.fetch = async function() {
        let [resource, config] = arguments;
        if (!config) config = {};
        const method = (config.method || 'GET').toUpperCase();
        if (['POST', 'PUT', 'DELETE', 'PATCH'].includes(method)) {
            const csrfMeta = document.querySelector('meta[name="csrf-token"]');
            if (csrfMeta) {
                if (!config.headers) config.headers = {};
                if (config.headers instanceof Headers) {
                    if (!config.headers.has('X-CSRFToken')) config.headers.append('X-CSRFToken', csrfMeta.content);
                } else {
                    if (!config.headers['X-CSRFToken']) config.headers['X-CSRFToken'] = csrfMeta.content;
                }
            }
        }
        return originalFetch(resource, config);
    };
})();
// --------------------------

let messages = [];
let attachedFiles = [];
let isLoading = false;
let currentModel = 'Baymax';
let inlineMicOn = false;
let inlineRecog = null;
let userMenuOpen = false;
let currentUser = null;
let plusMenuOpen = false;
let activeMode = null;
let isSearchMode = true;
let isCodeMode = false;
let tempChatActive = false;
let currentSessionId = null;

/* Mute state — default MUTED */
let isMuted = true;

/* ════════ CSRF TOKEN ════════ */
function getCsrfToken() {
  return document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
}

/* User Settings State */
let userSettings = {
  autoReadResponses: false,
  compactLayout: false,
  rememberHistory: false,
  syntaxHighlighting: true,
  enableCustomInstructions: true
};

/* Voice State */
let voiceActive = false;
let voiceRecog = null;
let audioCtx = null;
let analyser = null;
let animFrame = null;
let mediaStream = null;
let ballPhase = 0;
let isListening = false;
const VOICE_STATE = { IDLE: 'idle', LISTENING: 'listening', THINKING: 'thinking', SPEAKING: 'speaking' };
let voiceState = VOICE_STATE.IDLE;
let voiceFinalText = '';
let voiceInterimText = '';
let ignoreVoiceUntil = 0;
let currentAITextClean = '';

/* 3-second silence timer before sending to AI (natural response) */
let silenceTimer = null;
const SILENCE_DELAY_MS = 3000;

/* API Keys State */
let hasExistingApiKeys = false;
let hasGroqKey = false;

/* ════════ DOM HELPERS ════════ */
const $ = (id) => document.getElementById(id);
const $$ = (selector) => document.querySelectorAll(selector);

/* ── Helper to safely parse JSON from a response ── */
async function getJsonResponse(res) {
  const contentType = res.headers.get('content-type');
  if (!contentType || !contentType.includes('application/json')) {
    const text = await res.text();
    // Log for debugging but throw a clean user-facing error
    console.error(`Expected JSON but got ${contentType || 'unknown'}:`, text.slice(0, 500));
    throw new Error('Server returned an unexpected response format (HTML)');
  }
  return await res.json();
}

/* Each saved chat has its own address: /chat/<id>. "/" is a new chat. */
const CHAT_PATH = /^\/chat\/([0-9a-f-]{36})\/?$/i;
function _chatIdFromUrl() {
  const m = location.pathname.match(CHAT_PATH);
  return m ? m[1].toLowerCase() : null;
}
function _setChatUrl(id, replace = false) {
  const want = id ? `/chat/${id}` : '/';
  if (location.pathname === want) return;
  history[replace ? 'replaceState' : 'pushState']({ chatId: id || null }, '', want);
}
window.addEventListener('popstate', () => {
  if (!currentUser) return;
  const id = _chatIdFromUrl();
  if (id) { if (id !== currentSessionId) loadChatMessages(id, { push: false }); }
  else if (currentSessionId) newChat({ push: false });
});

/* ════════ NOTIFICATION SYSTEM ════════ */
function showNotification(message, type = 'info', action = null, duration = 3000) {
  const existing = document.querySelector('.custom-notification');
  if (existing) existing.remove();
  const notification = document.createElement('div');
  notification.className = `custom-notification ${type}`;
  notification.textContent = message;
  if (action) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'notif-action';
    btn.textContent = action.label;
    btn.onclick = () => { notification.remove(); action.run(); };
    notification.appendChild(btn);
  }
  document.body.appendChild(notification);
  setTimeout(() => notification.classList.add('show'), 10);
  setTimeout(() => {
    notification.classList.remove('show');
    setTimeout(() => notification.remove(), 300);
  }, duration);
}

/* ════════ CUSTOM CONFIRM DIALOG ════════ */
function showConfirm(message, onConfirm, onCancel, confirmText = 'Yes', cancelText = 'No') {
  const existing = document.querySelector('.custom-confirm');
  if (existing) existing.remove();
  const overlay = document.createElement('div');
  overlay.className = 'custom-confirm-overlay';
  const dialog = document.createElement('div');
  dialog.className = 'custom-confirm';
  dialog.innerHTML = `
    <div class="confirm-icon"><i class="fa-solid fa-circle-question"></i></div>
    <div class="confirm-message">${message}</div>
    <div class="confirm-buttons">
      <button class="confirm-btn cancel">${cancelText}</button>
      <button class="confirm-btn confirm">${confirmText}</button>
    </div>`;
  overlay.appendChild(dialog);
  document.body.appendChild(overlay);
  setTimeout(() => overlay.classList.add('show'), 10);
  const confirmBtn = dialog.querySelector('.confirm-btn.confirm');
  const cancelBtn  = dialog.querySelector('.confirm-btn.cancel');
  const close = (callback) => {
    overlay.classList.remove('show');
    setTimeout(() => { overlay.remove(); callback?.(); }, 300);
  };
  confirmBtn.onclick = () => close(onConfirm);
  cancelBtn.onclick  = () => close(onCancel);
  overlay.onclick    = (e) => { if (e.target === overlay) close(onCancel); };
}

/* ════════ SETTINGS MANAGEMENT ════════ */
async function loadUserSettings() {
  if (!currentUser) return;
  try {
    const res = await fetch('/api/user/profile', { method: 'GET', credentials: 'include' });
    const data = await getJsonResponse(res);
    if (data.status === 'success' && data.settings) {
      const s = data.settings;
      if ($('aboutName'))           $('aboutName').value           = s.user_name        || '';
      if ($('aboutRole'))           $('aboutRole').value           = s.user_role        || '';
      if ($('aboutInterests'))      $('aboutInterests').value      = s.user_interests   || '';
      if ($('instructionContext'))   $('instructionContext').value  = s.user_about_me    || '';
      if ($('instructionBehavior')) $('instructionBehavior').value = s.user_instruction || '';
      _loadDisplaySettings();
    }
  } catch (err) {
    console.error('Failed to load settings:', err);
    _loadDisplaySettings();
  }
}

function _loadDisplaySettings() {
  userSettings.autoReadResponses        = JSON.parse(localStorage.getItem('hero-auto-read')        ?? 'false');
  userSettings.compactLayout            = JSON.parse(localStorage.getItem('hero-compact-layout')   ?? 'false');
  userSettings.rememberHistory          = JSON.parse(localStorage.getItem('hero-remember-history') ?? 'false');
  userSettings.syntaxHighlighting       = JSON.parse(localStorage.getItem('hero-syntax-highlight') ?? 'true');
  userSettings.enableCustomInstructions = JSON.parse(localStorage.getItem('hero-custom-inst')      ?? 'true');
  userSettings.developerOption          = JSON.parse(localStorage.getItem('hero-developer-option') ?? 'false');
  userSettings.useHerosDefaultKey       = JSON.parse(localStorage.getItem('hero-use-heros-default-key') ?? 'false');

  isMuted = !userSettings.autoReadResponses;
  _syncMuteBtn();
  _syncSettingsUI();
}

function _syncSettingsUI() {
  const map = {
    'autoReadResponses':       'autoReadResponses',
    'compactLayout':           'compactLayout',
    'rememberHistory':         'rememberHistory',
    'syntaxHighlighting':      'syntaxHighlighting',
    'enableCustomInstructions':'enableCustomInstructions',
    'developerOption':         'developerOption',
    'useHerosDefaultKey':      'useHerosDefaultKey',
  };
  Object.entries(map).forEach(([attr, key]) => {
    const btn = document.querySelector(`[data-setting="${attr}"]`);
    if (btn) btn.classList.toggle('on', !!userSettings[key]);
  });
  document.body.classList.toggle('compact-mode', userSettings.compactLayout);

  // Handle Developer Option in model selects
  const devSelects = [document.getElementById('modelSelect'), document.getElementById('devModelSelect'), document.getElementById('sideDevModelSelect')];
  devSelects.forEach(select => {
    if (!select) return;
    let opt = select.querySelector('option[value="Developer"]');
    if (userSettings.developerOption && currentUser) {
      if (!opt) {
        opt = document.createElement('option');
        opt.value = 'Developer';
        opt.textContent = 'Developer Mode';
        select.appendChild(opt);
      }
    } else {
      if (opt) {
        if (select.value === 'Developer') {
          select.value = select.options[0].value;
          if (select.onchange) select.onchange();
        }
        opt.remove();
      }
    }
  });
}

function toggleSetting(settingName) {
  userSettings[settingName] = !userSettings[settingName];
  if (settingName === 'autoReadResponses') {
    isMuted = !userSettings.autoReadResponses;
    _syncMuteBtn();
    if (isMuted) stopReading();
  }
  if (settingName === 'compactLayout') {
    document.body.classList.toggle('compact-mode', userSettings.compactLayout);
  }
  if (settingName === 'syntaxHighlighting') {
    if (userSettings.syntaxHighlighting && window.hljs) {
      document.querySelectorAll('#messages pre code').forEach((block) => {
        try { hljs.highlightElement(block); } catch(e) {}
      });
    } else {
      loadChatHistory();
    }
  }
  // Same names _loadDisplaySettings reads
  const storageKey = { autoReadResponses: 'hero-auto-read', syntaxHighlighting: 'hero-syntax-highlight',
    enableCustomInstructions: 'hero-custom-inst' }[settingName]
    || 'hero-' + settingName.replace(/([A-Z])/g, (m) => '-' + m.toLowerCase());
  localStorage.setItem(storageKey, JSON.stringify(userSettings[settingName]));
  if (settingName === 'enableCustomInstructions' && currentUser) {
    // The server builds the prompt, so it must know
    fetch('/api/user/settings', {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
      body: JSON.stringify({ enable_custom_instructions: userSettings.enableCustomInstructions })
    }).catch(() => showNotification('Could not save this setting', 'error'));
  }
  const btn = document.querySelector(`[data-setting="${settingName}"]`);
  if (btn) {
    btn.style.transition = 'background 0.22s, transform 0.12s';
    btn.style.transform = 'scale(0.88)';
    setTimeout(() => { btn.style.transform = 'scale(1)'; }, 120);
  }
  _syncSettingsUI();
  showNotification(
    `${_getSettingLabel(settingName)} ${userSettings[settingName] ? 'enabled' : 'disabled'}`,
    'success'
  );
}

function _getSettingLabel(key) {
  const labels = {
    'autoReadResponses':       'Auto-read responses',
    'compactLayout':           'Compact layout',
    'rememberHistory':         'Conversation history',
    'syntaxHighlighting':      'Syntax highlighting',
    'enableCustomInstructions':'Custom instructions',
    'developerOption':         'Developer option',
    'useHerosDefaultKey':      'Heros default API key',
  };
  return labels[key] || key;
}

/* ════════ THEME MANAGEMENT ════════ */
function setTheme(theme, btn) {
  if (window.HerosTheme) HerosTheme.set(theme);
  else { document.documentElement.setAttribute('data-theme', theme); localStorage.setItem('hero-theme', theme); }
  $$('.theme-btn').forEach(b => b.classList.remove('active'));
  btn?.classList.add('active');
  _syncThemeSwitch(theme);
}

function _syncThemeSwitch(theme) {
  // Keeping this function for backwards compatibility with the Settings menu buttons
  const db = $('theme-dark-btn'), lb = $('theme-light-btn');
  if (theme === 'light') { lb?.classList.add('active'); db?.classList.remove('active'); }
  else                   { db?.classList.add('active'); lb?.classList.remove('active'); }
}

function toggleThemeSimple() {
  const current = document.documentElement.getAttribute('data-theme') || 'dark';
  setTheme(current === 'dark' ? 'light' : 'dark');
}

(function () {
  const saved = document.documentElement.getAttribute('data-theme') || 'light';
  setTimeout(() => _syncThemeSwitch(saved), 50);
})();

/* ════════ MUTE BUTTON ════════ */
function toggleMute() {
  isMuted = !isMuted;
  userSettings.autoReadResponses = !isMuted;
  localStorage.setItem('hero-auto-read', JSON.stringify(userSettings.autoReadResponses));
  _syncMuteBtn();
  _syncSettingsUI();
  if (isMuted) stopReading();
  showNotification(isMuted ? 'AI voice muted' : 'AI voice unmuted', 'info');
}

function _syncMuteBtn() {
  const btn = $('muteBtn');
  if (!btn) return;
  const icon = $('muteIcon'), state = $('muteState');
  if (icon) icon.className = isMuted ? 'fa-solid fa-volume-xmark' : 'fa-solid fa-volume-high';
  if (state) state.textContent = isMuted ? 'Off' : 'On';
  btn.classList.toggle('unmuted', !isMuted);
  btn.title = isMuted ? 'AI voice muted — click to unmute' : 'AI voice on — click to mute';
}

/* ════════ AUTHENTICATION ════════ */
function handleGoogleAuth(flow) {
  window.location.href = `/auth/google?flow=${flow || 'signin'}${_afterLogin ? '&next=' + encodeURIComponent(_afterLogin) : ''}`;
}

// Handle auth page loads with URL parameters
window.addEventListener('DOMContentLoaded', () => {
  const urlParams = new URLSearchParams(window.location.search);
  const action = urlParams.get('action');
  const error = urlParams.get('error');

  if (action === 'google_setup') {
    showAuthScreen();
    const tabLogin = $('tabLogin');
    const tabSignup = $('tabSignup');
    if (tabLogin) tabLogin.style.display = 'none';
    if (tabSignup) tabSignup.style.display = 'none';

    const loginForm = $('loginForm');
    const signupForm = $('signupForm');
    const googleSetupForm = $('googleSetupForm');

    if (loginForm) loginForm.style.display = 'none';
    if (signupForm) signupForm.style.display = 'none';
    if (googleSetupForm) googleSetupForm.style.display = 'flex';

    // Remove query param cleanly
    window.history.replaceState({}, document.title, location.pathname);
  } else if (error) {
    showNotification(error.replace(/\+/g, ' '), 'error');
    window.history.replaceState({}, document.title, location.pathname);
    showAuthScreen();
    switchAuthTab('signup');
  }
});

async function handleGoogleSetup() {
  const username = $('googleSetupName')?.value.trim();
  const password = $('googleSetupPassword')?.value;

  if (!username || !password) { showNotification('Please fill in all fields', 'error'); return; }

  try {
    const res = await fetch('/api/auth/google/complete-signup', {
      method: 'POST', 
      headers: { 
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken()
      }, 
      credentials: 'include',
      body: JSON.stringify({ username, password })
    });
    const data = await getJsonResponse(res);
    if (data.status === 'success') {
      showNotification('Account setup complete!', 'success');
      loginUser(data.user);
      if (data.redirect_url && data.redirect_url !== '/') {
        window.location.href = data.redirect_url;
        return;
      }
      if ($('googleSetupName')) $('googleSetupName').value = ''; 
      if ($('googleSetupPassword')) $('googleSetupPassword').value = '';

      // Restore tabs
      if ($('tabLogin')) $('tabLogin').style.display = 'block';
      if ($('tabSignup')) $('tabSignup').style.display = 'block';
      if ($('googleSetupForm')) $('googleSetupForm').style.display = 'none';
      switchAuthTab('login');

      hasExistingApiKeys = false;
      hasGroqKey = false;
      setTimeout(() => {
        showConfirm('API keys are required to use Heros. Would you like to configure them now?',
          () => openApiKeys(), null, 'Configure Keys', 'Later');
      }, 500);
    } else { showNotification(data.message || 'Setup failed', 'error'); }
  } catch (err) { showNotification('Error: ' + err.message, 'error'); }
}

async function checkSession() {
  // A link to a chat: show that a chat is coming, not the welcome screen
  let uncover = null;
  if (_chatIdFromUrl()) { _setEmptyState(false); uncover = HerosShell.coverWithSkeleton(document.querySelector('.chat-stage')); }
  try {
    const res  = await fetch('/api/auth/check-session', { method: 'GET', credentials: 'include' });
    const data = await getJsonResponse(res);
    if (data.logged_in && data.user) {
      loginUser(data.user);
      hasExistingApiKeys = data.user.has_api_keys;
      hasGroqKey = data.user.has_groq_key;
      updateFastModeDefault();

      if (!data.user.has_api_keys) {
        setTimeout(() => {
          showConfirm(
            'API keys are required to use Heros. Would you like to configure them now?',
            () => openSettings('apikeys'), null, 'Configure Keys', 'Later'
          );
        }, 3000);
      }
    } else {
      handleLoggedOutState();
    }
  } catch (err) {
    console.error('Session check failed:', err);
    handleLoggedOutState();
  }
  if (uncover) { uncover(); if (!currentUser) _setEmptyState(true); }
  _askLoginFromUrl();
  const searchBtn = $('searchToggleBtn');
  if (searchBtn) {
    searchBtn.classList.toggle('active', isSearchMode);
  }
  onModelChange(); // Init UI based on default model
}

/* Zuno and Platform send guests here with "/?login=zuno": say why, and go there after the sign-in */
let _afterLogin = '';
function _askLoginFromUrl() {
  const page = { zuno: ['Zuno', '/zuno/'], platform: ['the Heros Platform', '/platform/'] }[new URLSearchParams(location.search).get('login')];
  if (!page) return;
  history.replaceState(history.state, '', location.pathname);
  if (currentUser) return;
  showAuthScreen(`Sign in or create a free account to open ${page[0]}.`);
  switchAuthTab('login');
  _afterLogin = page[1];
}

function _setAuthedUI(isAuthed) {
  document.body.classList.toggle('is-authed', !!isAuthed);
  document.body.classList.remove('session-loading');
  window.HerosShell?.syncModelPicker();
}

function handleLoggedOutState() {
  _setAuthedUI(false);
  renderChatHistory([]);
  const rowIn = $('userInfoRowLoggedIn'); if (rowIn) rowIn.style.display = 'none';
  const rowOut = $('userInfoRowLoggedOut'); if (rowOut) rowOut.style.display = 'flex';

  // Guests: Baymax only, plain chat only (no search / code / files / fast / developer)
  _resetGuestTools();
  const modelSelect = $('modelSelect');
  if (modelSelect) {
      Array.from(modelSelect.options).forEach(opt => {
          opt.disabled = opt.value !== 'Baymax';
      });
      if (modelSelect.value !== 'Baymax') {
          modelSelect.value = 'Baymax';
          onModelChange();
      }
  }
  window.HerosShell?.syncModelPicker();
}

function _resetGuestTools() {
  isSearchMode = false; isCodeMode = false; isFastMode = false; activeMode = null;
  attachedFiles = [];
  const ap = $('attachPreviewRow'); if (ap) ap.innerHTML = '';
  ['searchToggleBtn', 'codeToggleBtn', 'fastModeBtn'].forEach(id => $(id)?.classList.remove('active'));
  if (isDeveloperMode) {
    isDeveloperMode = false;
    const devSidebar = $('developerSidebar'); if (devSidebar) devSidebar.style.display = 'none';
    const toggleBtn = $('devSidebarToggleBtn'); if (toggleBtn) toggleBtn.style.display = 'none';
  }
}

/* Guests trying a login-only feature */
function requireLogin(feature, needs = '') {
  if (currentUser) return false;
  closePlusMenu?.();
  showAuthScreen(`${feature} needs a free account${needs}.`); switchAuthTab('login');
  return true;
}

/* reason: shown under the title instead of the usual text */
function showAuthScreen(reason = '') {
  const auth = $('authScreen'), sub = $('authSub');
  if (sub) { sub.dataset.usual ||= sub.textContent; sub.textContent = reason || sub.dataset.usual; }
  if (auth) {
    auth.classList.add('active');
    setTimeout(() => (auth.querySelector('.auth-form:not([style*="none"]) input') || {}).focus?.(), 60);
  }
}

function hideAuthScreen() {
  _afterLogin = '';
  const auth = $('authScreen');
  if (auth) auth.classList.remove('active');
}

async function handleSignup() {
  const name     = $('signupName')?.value.trim();
  const email    = $('signupEmail')?.value.trim();
  const password = $('signupPassword')?.value;
  if (!name || !email || !password) { showNotification('Please fill in all fields', 'error'); return; }
  if (password.length < 10) { showNotification('Password must be at least 10 characters', 'error'); return; }
  try {
    const res  = await fetch('/api/auth/signup', {
      method: 'POST', 
      headers: { 
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken()
      }, 
      credentials: 'include',
      body: JSON.stringify({ name, email, password })
    });
    const data = await getJsonResponse(res);
    if (data.status === 'success') {
      showNotification('Account created successfully!', 'success');
      loginUser(data.user);
      $('signupName').value = ''; $('signupEmail').value = ''; $('signupPassword').value = '';
      hasExistingApiKeys = false;
      hasGroqKey = false;
      updateFastModeDefault();
      setTimeout(() => {
        showConfirm('API keys are required to use Heros. Would you like to configure them now?',
          () => openApiKeys(), null, 'Configure Keys', 'Later');
      }, 500);
    } else { showNotification(data.message || 'Signup failed', 'error'); }
  } catch (err) { showNotification('Error: ' + err.message, 'error'); }
}

async function handleLogin() {
  const email    = $('loginEmail')?.value.trim();
  const password = $('loginPassword')?.value;
  if (!email || !password) { showNotification('Please enter your email and password', 'error'); return; }
  try {
    const res  = await fetch('/api/auth/login', {
      method: 'POST', 
      headers: { 
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken()
      }, 
      credentials: 'include',
      body: JSON.stringify({ email, password })
    });
    const data = await getJsonResponse(res);
    if (data.status === 'success') {
      showNotification('Login successful!', 'success');
      loginUser(data.user);
      $('loginEmail').value = ''; $('loginPassword').value = '';
      hasExistingApiKeys = data.user.has_api_keys;
      hasGroqKey = data.user.has_groq_key;
      updateFastModeDefault();
      if (!data.user.has_api_keys) {
        setTimeout(() => {
          showConfirm('API keys are required to use Heros. Would you like to configure them now?',
            () => openApiKeys(), null, 'Configure Keys', 'Later');
        }, 500);
      }
    } else { showNotification(data.message || 'Login failed', 'error'); }
  } catch (err) { showNotification('Error: ' + err.message, 'error'); }
}

function loginUser(user) {
  if (_afterLogin) { window.location.href = _afterLogin; return; }
  hasExistingApiKeys = !!user.has_api_keys;
  hasGroqKey = !!user.has_groq_key;

  const rowIn = $('userInfoRowLoggedIn'); if (rowIn) rowIn.style.display = 'flex';
  const rowOut = $('userInfoRowLoggedOut'); if (rowOut) rowOut.style.display = 'none';

  // Restore the logged-in default (web search on)
  isSearchMode = true; $('searchToggleBtn')?.classList.add('active');

  const modelSelect = $('modelSelect');
  if (modelSelect) {
      Array.from(modelSelect.options).forEach(opt => opt.disabled = false);
      if (modelSelect.value.startsWith('Halo')) {
          modelSelect.value = 'Baymax';
          onModelChange();
      }
  }

  const parts = user.name.trim().split(' ');
  user.initials = parts.length >= 2
    ? (parts[0][0] + parts[parts.length - 1][0]).toUpperCase()
    : parts[0].slice(0, 2).toUpperCase();
  currentUser = user;
  const sn = $('sidebarUserName'), se = $('sidebarUserEmail'), av = $('userAvatarInitials');
  if (sn) sn.textContent = user.name;
  if (se) se.textContent = user.email;
  if (av) av.textContent = user.initials;
  const me = $('userMenuEmail'); if (me) me.textContent = user.email || 'Account';
  const greet = document.querySelector('.welcome-title[data-greeting]');
  if (greet) { greet.setAttribute('data-greeting', user.name); _refreshGreeting(); }
  _setAuthedUI(true);
  hideAuthScreen();
  _loadDisplaySettings();
  loadUserSettings();
  loadChatHistory();
  const urlChat = _chatIdFromUrl();
  if (urlChat && urlChat !== currentSessionId) loadChatMessages(urlChat, { push: false });
  _syncMuteBtn();
  _openSettingsFromUrl();
}

/* "/?settings=memory" opens that page of the settings; Infinsight links here */
function _openSettingsFromUrl() {
  const [page, tab] = (new URLSearchParams(location.search).get('settings') || '').split('-');
  if (!page) return;
  history.replaceState(history.state, '', location.pathname);
  if (!/^[a-z]+$/.test(page) || !$('spanel-' + page)) return;
  openSettings(page);
  if (page === 'tools' && ['skills', 'connectors', 'mcp'].includes(tab)) switchToolsTab(tab);
}

async function handleLogout() {
  showConfirm('Are you sure you want to logout?', async () => {
    try {
      await _finishDelete();      // while we are still logged in
      const res  = await fetch('/api/auth/logout', { 
        method: 'POST', 
        headers: { 'X-CSRFToken': getCsrfToken() },
        credentials: 'include' 
      });
      const data = await getJsonResponse(res);
      if (data.status === 'success') {
        _resetToLoggedOut();
        const inp = $('chatInput');
        if (inp) { inp.value = ''; toggleSendBtn(); }     // also forgets the saved draft
        showNotification('Logged out successfully', 'success');
      }
    } catch (err) { showNotification('Error: ' + err.message, 'error'); }
  }, null, 'Logout', 'Cancel');
}

/* Clears the page after a logout or an expired session */
function _resetToLoggedOut() {
  currentUser = null; closeUserMenu();
  handleLoggedOutState();
  _syncSettingsUI();
  messages = []; attachedFiles = []; chatList = []; hasExistingApiKeys = false; hasGroqKey = false;
  updateFastModeDefault();
  currentSessionId = null;
  _setChatUrl(null, true);
  const md = $('messages'), ws = $('welcomeScreen'), ap = $('attachPreviewRow');
  if (md) { md.innerHTML = ''; md.style.display = 'none'; }
  if (ws) { ws.classList.remove('chat-bg'); ws.style.display = ''; }
  if (ap) ap.innerHTML = '';
  _setEmptyState(true);
  _setTempChat(false);
  showAuthScreen();
  const le = $('loginEmail'), lp = $('loginPassword');
  if (le) le.value = ''; if (lp) lp.value = '';
}

function switchAuthTab(tab) {
  $('tabLogin')?.classList.toggle('active', tab === 'login');
  $('tabSignup')?.classList.toggle('active', tab === 'signup');
  const lf = $('loginForm'), sf = $('signupForm');
  if (lf) lf.style.display = tab === 'login'  ? 'flex' : 'none';
  if (sf) sf.style.display = tab === 'signup' ? 'flex' : 'none';
}

/* ════════ API KEYS ════════ */
async function updateApiKeysPlaceholders() {
  try {
    const res  = await fetch('/api/keys/check', { method: 'GET', credentials: 'include' });
    const data = await getJsonResponse(res);
    if (data.status === 'success') {
      hasExistingApiKeys = data.has_api_keys;
      hasGroqKey = data.has_groq_key;
      updateFastModeDefault();
      const gi = $('geminiApiKey'), oi = $('openrouterApiKey'), gri = $('groqApiKey'), hfi = $('huggingfaceApiKey');
      if (gi)  gi.placeholder  = data.keys.gemini      ? 'Modify your Gemini API key'     : 'Enter your Gemini API key';
      if (oi)  oi.placeholder  = data.keys.openrouter  ? 'Modify your OpenRouter API key'  : 'Enter your OpenRouter API key';
      if (gri) gri.placeholder = data.keys.groq        ? 'Modify your Groq API key'        : 'Enter your Groq API key (optional)';
      if (hfi) hfi.placeholder = data.keys.huggingface ? 'Modify your Hugging Face API key': 'Enter your Hugging Face API key (optional)';
    }
  } catch (err) { console.error('Failed to check API keys:', err); }
}

async function openApiKeys() {
  closeUserMenu();
  await updateApiKeysPlaceholders();
  openSettings('apikeys');
}

async function saveApiKeys() {
  const gemini      = $('geminiApiKey')?.value.trim()      || '';
  const openrouter  = $('openrouterApiKey')?.value.trim()  || '';
  const groq        = $('groqApiKey')?.value.trim()        || '';
  const huggingface = $('huggingfaceApiKey')?.value.trim() || '';
  if (!gemini && !openrouter && !groq && !huggingface) {
    showNotification('Please enter at least one API key', 'error'); return;
  }
  try {
    const res  = await fetch('/api/keys/save', {
      method: 'POST', 
      headers: { 
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken()
      }, 
      credentials: 'include',
      // Send only what was typed: a blank field keeps the key saved before
      body: JSON.stringify(Object.fromEntries(
        Object.entries({ gemini, openrouter, groq, huggingface }).filter(([, key]) => key)))
    });
    const data = await getJsonResponse(res);
    if (data.status === 'success') {
      const saveBtn = $('saveApiKeysBtn');
      if (saveBtn) {
        const orig = saveBtn.innerHTML;
        saveBtn.innerHTML = '<i class="fa-solid fa-check"></i> Saved Successfully!';
        saveBtn.classList.add('is-success');
        setTimeout(() => {
          saveBtn.innerHTML = orig; saveBtn.classList.remove('is-success');
          closeModal('personalizationModal');
          showNotification('API keys saved successfully!', 'success');
          // Re-evaluate API keys state from inputs
          hasExistingApiKeys = hasExistingApiKeys || !!(gemini || openrouter);
          hasGroqKey = hasGroqKey || !!groq;
          updateFastModeDefault();
          updateApiKeysPlaceholders();
          if ($('geminiApiKey'))      $('geminiApiKey').value      = '';
          if ($('openrouterApiKey'))  $('openrouterApiKey').value  = '';
          if ($('groqApiKey'))        $('groqApiKey').value        = '';
          if ($('huggingfaceApiKey')) $('huggingfaceApiKey').value = '';
        }, 1500);
      } else {
        closeModal('personalizationModal');
        showNotification('API keys saved successfully!', 'success');
        hasExistingApiKeys = hasExistingApiKeys || !!(gemini || openrouter);
        hasGroqKey = hasGroqKey || !!groq;
        updateFastModeDefault();
        updateApiKeysPlaceholders();
      }
    } else { showNotification(data.message || 'Failed to save API keys', 'error'); }
  } catch (err) { showNotification('Error: ' + err.message, 'error'); }
}

/* ════════ PERSONALIZATION ════════ */
async function savePersonalization(btnEl) {
  const saveBtn = (btnEl && btnEl.tagName) ? btnEl : document.querySelector('#spanel-personalization .modal-save-btn');
  const payload = {
    user_name:         $('aboutName')?.value.trim()            || '',
    user_role:         $('aboutRole')?.value.trim()            || '',
    user_interests:    $('aboutInterests')?.value.trim()       || '',
    user_about_me:     $('instructionContext')?.value.trim()   || '',
    user_instruction:  $('instructionBehavior')?.value.trim()  || '',
    enable_custom_instructions: userSettings.enableCustomInstructions,
  };
  if (saveBtn) { saveBtn.disabled = true; saveBtn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Saving…'; }
  try {
    const res  = await fetch('/api/user/settings/save', {
      method: 'POST', 
      headers: { 
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken()
      }, 
      credentials: 'include',
      body: JSON.stringify(payload)
    });
    const data = await getJsonResponse(res);
    if (data.status === 'success') {
      if (saveBtn) { saveBtn.innerHTML = '<i class="fa-solid fa-check"></i> Saved!'; saveBtn.classList.add('is-success'); }
      showNotification('Settings saved successfully!', 'success');
      setTimeout(() => {
        if (saveBtn) { saveBtn.disabled = false; saveBtn.innerHTML = '<i class="fa-solid fa-floppy-disk"></i> Save'; saveBtn.classList.remove('is-success'); }
        closeModal('personalizationModal');
      }, 1400);
    } else {
      showNotification(data.message || 'Failed to save settings', 'error');
      if (saveBtn) { saveBtn.disabled = false; saveBtn.innerHTML = '<i class="fa-solid fa-floppy-disk"></i> Save'; }
    }
  } catch (err) {
    showNotification('Error: ' + err.message, 'error');
    if (saveBtn) { saveBtn.disabled = false; saveBtn.innerHTML = '<i class="fa-solid fa-floppy-disk"></i> Save'; }
  }
}

/* ════════ MODEL SELECTION ════════ */
function syncFastModeVisibility(model) {
  const fastBtn = $('fastModeBtn');
  if (fastBtn) {
    const hideFast = ['Halo', 'Halo v2.2', 'ZORVIN', 'Developer'].includes(model);
    fastBtn.style.display = hideFast ? 'none' : 'flex';
    if (hideFast) {
      isFastMode = false;
      fastBtn.classList.remove('active');
    }
  }
}

function toggleSearchMode() {
  if (requireLogin('Web search')) return;
  isSearchMode = !isSearchMode;
  const btn = $('searchToggleBtn');
  if (btn) {
    btn.classList.toggle('active', isSearchMode);
  }
}

function onModelChange() {
  const select = $('modelSelect'); if (!select) return;
  const newModel = select.value;
  if (newModel === 'ZORVIN') {
    showConfirm('Download Heros for ZORVIN Offline',
      () => {
        showNotification('Currently in development status', 'info');
        select.value = currentModel;
        syncFastModeVisibility(currentModel);
        window.HerosShell?.syncModelPicker();
      },
      () => {
        select.value = currentModel;
        syncFastModeVisibility(currentModel);
        window.HerosShell?.syncModelPicker();
      },
      'Download', 'Cancel');
  } else if (newModel === 'Developer') {
    openDeveloperModal();
    syncFastModeVisibility('Developer');
  } else {
    if (isDeveloperMode) {
      isDeveloperMode = false;
      const devSidebar = $('developerSidebar');
      if (devSidebar) devSidebar.style.display = 'none';
      const toggleBtn = $('devSidebarToggleBtn');
      if (toggleBtn) toggleBtn.style.display = 'none';
      newChat();
    }
    currentModel = newModel;
    const chip = $('modelChipName');
    if (chip) chip.textContent = currentModel;

    const voiceModelSpan = $('voiceModelName');
    if (voiceModelSpan) {
      voiceModelSpan.textContent = select.options[select.selectedIndex].text;
    }

    if (currentModel === 'Baymax' && currentUser && !hasExistingApiKeys) {
        showNotification('Please add Gemini or OpenRouter API key in profile / settings / api key to use Baymax.', 'info');
    }

    syncFastModeVisibility(currentModel);
    updateFastModeDefault();
    addSystemNote('Switched to ' + select.options[select.selectedIndex].text);
  }
  window.HerosShell?.syncModelPicker();
}

/* ════════ WELCOME SCREEN ════════ */
function _setEmptyState(isEmpty) {
  $('main')?.classList.toggle('is-empty', !!isEmpty);
}

function activateChatBg() {
  const ws = $('welcomeScreen'), md = $('messages');
  if (!ws || !md) return;
  _setEmptyState(false);
  ws.classList.add('chat-bg');
  ws.style.display = 'none';
  md.style.display = 'block';
}

/* ════════ CHAT ════════ */
let isFastMode = false;

function toggleFastModeBtn(btn) {
  if (requireLogin('Fast mode', ' and your own Groq API key')) return;
  if (!isFastMode && !hasGroqKey) {
    showNotification('Please add Groq API key in profile / settings / api key for Fast response.', 'error');
    return;
  }
  isFastMode = !isFastMode;
  if (isFastMode) {
    btn.classList.add('active');
    showNotification('Fast mode enabled', 'info');
  } else {
    btn.classList.remove('active');
  }
}

function updateFastModeDefault() {
  const fastBtn = $('fastModeBtn');
  if (fastBtn) {
    // Default fast mode to OFF. User must manually toggle it ON.
    isFastMode = false;
    fastBtn.classList.remove('active');
  }
}

let currentAbortController = null;

/* Guest quota feedback from /api/chat */
function _handleGuestQuota(data) {
  if (currentUser || !data) return;
  if (data.limit_reached) {
    setTimeout(() => { showAuthScreen(); switchAuthTab('login'); }, 1200);
  } else if (typeof data.guest_remaining === 'number' && data.guest_remaining <= 2) {
    const n = data.guest_remaining;
    showNotification(n === 0
      ? 'That was your last free message. Log in and add your own AI key to keep chatting.'
      : `${n} free message${n === 1 ? '' : 's'} left. Log in and add your own AI key to chat without this limit.`, 'info');
  }
}

async function sendMessage() {
  if (isLoading) return;
  const inp = $('chatInput'); if (!inp) return;
  const text = inp.value.trim();
  if (!text && attachedFiles.length === 0) return;
  if (attachedFiles.some(f => !f.dataUrl && !f.id)) { showNotification('Your file is still loading. Try again in a moment.', 'info'); return; }

  const files = [...attachedFiles];
  inp.value = ''; inp.style.height = 'auto'; attachedFiles = [];
  const ap = $('attachPreviewRow'); if (ap) ap.innerHTML = '';
  await _dispatchMessage(text, files);
}

/* A file that the server has is sent as its id only */
function _fileToSend(f) {
  return f.id ? { id: f.id, name: f.name, type: f.type } : { name: f.name, type: f.type, dataUrl: f.dataUrl };
}

/* The chat so far, without the message being sent now */
function _historyToSend() {
  return messages.slice(0, -1).map(m => ({ role: m.role, content: m.content, mode: m.mode,
    files: (m.files || []).filter(f => f.id || (m.role === 'user' && !m.failed)).map(_fileToSend) }));
}

/* The reply came back: the files of its message are now stored with the chat */
function _filesSaved(msg, saved) {
  if (!saved?.length) return;
  const row = [...$$('#messages .user-row')].pop();
  msg.files = msg.files.map((f, i) => saved[i]?.id ? { ...f, ...saved[i] } : f);
  if (messages.includes(msg) && row) row.querySelector('.msg-files')?.replaceWith(_filesRow(msg.files));
  const lost = saved.filter(f => !f.id && f.why !== 'choice');
  if (lost.length) showNotification(`${lost.map(f => f.name).join(', ')}: ${lost[0].why === 'full' ? 'not stored, because your storage is full (Settings > File manager)' : 'too big to keep with the chat (10 MB at most)'}. It is gone when you reload the page.`, 'info', null, 7000);
}

function _filesRow(files) {
  const box = document.createElement('div');
  box.className = 'msg-files';
  box.innerHTML = files.map(f => {
    const src = f.dataUrl || (f.id && f.available ? `/api/files/${f.id}` : '');
    const mark = f.id ? `data-file="${escHtml(f.id)}"` : '';
    if (f.type === 'video/mp4' && src) return `<div class="msg-video" ${mark}><video controls playsinline preload="metadata" src="${escHtml(src)}" aria-label="${escHtml(f.name)}"></video>
        <button type="button" data-view="${escHtml(f.name)}" title="Open" aria-label="Open ${escHtml(f.name)}"><i class="fa-solid fa-expand"></i></button></div>`;
    if (f.type?.startsWith('audio/') && src) {
      // Several at once, such as the tracks of a song: say which is which
      const part = files.filter(x => x.type?.startsWith('audio/')).length > 1 ? `<span class="msg-audio-name">${escHtml(f.name.replace(/^heros-/, '').replace(/-[a-z0-9]{6}\.\w+$|\.\w+$/, '').replace(/-/g, ' '))}</span>` : '';
      return `<div class="msg-audio" ${mark}>${part}<audio controls preload="metadata" src="${escHtml(src)}" aria-label="${escHtml(f.name)}"></audio>
        <a href="${escHtml(src)}" download="${escHtml(f.name)}" title="Download ${escHtml(f.name)}" aria-label="Download ${escHtml(f.name)}"><i class="fa-solid fa-download"></i></a></div>`;
    }
    if (f.type?.startsWith('image/') && src) {
      return `<button type="button" class="img-link" ${mark} data-view="${escHtml(f.name)}" title="Open ${escHtml(f.name)}"><img class="img-preview" src="${escHtml(src)}" alt="${escHtml(f.name)}"/></button>`;
    }
    const inside = `<span class="file-badge-icon"><i class="fa-regular fa-file-lines"></i></span><span class="file-badge-name">${escHtml(f.name)}</span>`;
    if (f.id && f.available) return `<a class="file-badge" ${mark} href="/api/files/${f.id}" download title="Download ${escHtml(f.name)}">${inside}</a>`;
    return f.id ? `<div class="file-badge gone" title="${escHtml(f.name)} is no longer stored"><span class="file-badge-icon"><i class="fa-regular fa-trash-can"></i></span><span class="file-badge-name">File deleted</span></div>` : `<div class="file-badge">${inside}</div>`;
  }).join('');
  return box;
}

/* Show a message and get the reply. `editId` is the id of the saved message this one replaces. */
async function _dispatchMessage(text, files, editId = null, saveFiles = true) {
  activateChatBg();

  let taskType = activeMode;
  if (isDeveloperMode) {
    taskType = 'developer';
  } else {
    const hasFile = files.length > 0;
    if (isSearchMode && isCodeMode && hasFile) taskType = 'search_code_file';
    else if (isSearchMode && isCodeMode) taskType = 'search_code';
    else if (isSearchMode && hasFile) taskType = 'search_file';
    else if (isCodeMode && hasFile) taskType = 'code_file';
    else if (hasFile) taskType = 'file_handle';
    else if (isSearchMode) taskType = 'websearch';
    else if (isCodeMode) taskType = 'coding';
    else if (!taskType) taskType = 'text';
  }

  // Transient modes: Reset after use so the next message defaults to text
  if (activeMode === 'voice_message') {
    activeMode = null;
  }

  const userMsg = { role: 'user', content: text, files, mode: taskType, id: editId };
  messages.push(userMsg);
  renderMessage(userMsg);

  const active = document.querySelector('.history-item.active');
  if (active && !active.dataset.sessionId && (active.textContent.includes('New chat') || active.textContent.includes('Welcome chat')) && text) {
    const icon = taskType === 'coding' ? 'fa-code' : taskType === 'websearch' ? 'fa-magnifying-glass' : 'fa-message';
    active.innerHTML = `<i class="fa-solid ${icon}"></i><span class="history-preview">${escHtml(text.slice(0, 40))}</span>`;
  }

  isLoading = true; toggleSendBtn();
  const typingRow = showTyping(taskType);
  const live = _liveReply(typingRow);

  try {
    let sessionHistory = [];
    if (messages.length > 1) {
      sessionHistory = _historyToSend();
    }

    // Initialize abort controller with a unique request ID
    const req_id = Date.now().toString() + Math.random().toString(36).substring(7);
    currentAbortController = new AbortController();
    currentAbortController.req_id = req_id;

    // FIX: Send temporary_chat (not temporary) matching backend expectations
    const res = await fetch('/api/chat/stream', {
      method: 'POST',
      signal: currentAbortController.signal,
      headers: { 
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken()
      },
      credentials: 'include',
      body: JSON.stringify({
        message:          text,
        model:            currentModel,
        mode:             taskType,
        session_id:       (tempChatActive || isDeveloperMode) ? null : currentSessionId,
        temporary_chat:   isDeveloperMode ? true : tempChatActive,
        is_fast:          isFastMode,
        has_files:        userMsg.files.length > 0,
        file_count:       userMsg.files.length,
        files:            userMsg.files.map(_fileToSend),
        save_files:       saveFiles,        // the server then says when there is no room (storage.js)
        is_developer:     isDeveloperMode,
        dev_provider:     isDeveloperMode ? devConfig.provider : '',
        dev_model_name:   isDeveloperMode ? devConfig.model : '',
        send_history:     sessionHistory,
        edit_message_id:  editId,
        remember_history: !!userSettings.rememberHistory,
        req_id:           req_id
      })
    });

    const { code, data } = await _readReplyStream(res, live);

    if (!messages.includes(userMsg)) {
      // Another chat was opened while waiting: the reply belongs to the old one, where it is saved
      live.end();
      isLoading = false; toggleSendBtn(); loadChatHistory();
      return;
    }

    if (data.status === 'success') {
      userMsg.id = data.message_id || editId;
      _filesSaved(userMsg, data.files);
      if (data.skills_added?.length && typeof loadTools === 'function') loadTools(true).catch(() => {});
      // FIX: Don't update currentSessionId if this was a temporary chat
      if (data.session_id && !currentSessionId && !tempChatActive && !isDeveloperMode) {
        currentSessionId = data.session_id;
        _setChatUrl(currentSessionId, true);
        loadChatHistory();
      }
      const aiMsg = { 
        role: 'assistant', 
        content: data.reply,
        is_developer: isDeveloperMode,
        status_code: data.status_code,
        error: data.error,
        dev_model: data.dev_model,
        time_taken: data.time_taken,
        web_evidence: data.web_evidence,
        steps: data.steps,
        files: data.pictures || [],
        storage_full: data.storage_full,
        connect: data.connect
      };
      messages.push(aiMsg);
      live.end(aiMsg);
      _handleGuestQuota(data);

      /* Auto-read AI responses aloud when enabled in settings */
      const ttsBlockedModes = ['coding', 'file_handle'];
      if (userSettings.autoReadResponses && !ttsBlockedModes.includes(taskType)) {
        speakText(data.reply);
      }

      // FIX: Only reload chat history if it's not a temporary chat
      if ((data.is_new_chat || editId) && !tempChatActive && !isDeveloperMode) {
        loadChatHistory();
      }
    } else {
      userMsg.failed = true;            // its files are not sent again with every later message
      live.end();
      if (code === 401) {
        showNotification('Session expired. Please login again', 'error');
        _resetToLoggedOut();
      } else {
        renderMessage(data.storage_full ? { role: 'assistant', content: data.message, storage_full: data.storage_full }
          : { role: 'assistant', content: `Error: ${data.message || 'Something went wrong'}` });
      }
    }
  } catch (err) {
    if (!messages.includes(userMsg)) {
      live.end();                       // that chat is no longer open
    } else if (err.name === 'AbortError') {
      // Keep what was already written, so the next message can refer to it
      const partial = { role: 'assistant', content: live.text(), steps: live.steps().filter(s => s && s.state !== 'running') };
      if (partial.content) { messages.push(partial); live.end(partial); addSystemNote('Stopped'); }
      else live.end({ role: 'assistant', content: '— Request cancelled —' });
    } else {
      live.end();
      let userMsg = err.message;
      if (userMsg.includes('is not valid JSON') || userMsg.includes('unexpected response format')) {
        userMsg = "Heros encountered a server processing error. Please try again or check your settings.";
      }
      renderMessage({ role: 'assistant', content: `Error: ${userMsg}` });
    }
  }

  isLoading = false; toggleSendBtn();
}

/* ── Reply shown while it is being written ── */

/* Reads the lines sent by /api/chat/stream (see backend/streaming.py); returns the same data /api/chat gives */
async function _readReplyStream(res, live) {
  if (!(res.headers.get('content-type') || '').includes('x-ndjson')) {
    return { code: res.status, data: await getJsonResponse(res) };
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let pending = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) throw new Error('The connection was lost. Please try again.');
    pending += decoder.decode(value, { stream: true });
    const lines = pending.split('\n');
    pending = lines.pop();
    for (const line of lines) {
      if (!line.trim()) continue;
      const event = JSON.parse(line);
      if (event.type === 'delta') live.add(event.text);
      else if (event.type === 'reset') live.reset();
      else if (event.type === 'step') live.step(event.step);
      else if (event.type === 'final') return event;
    }
  }
}

/* Swaps the typing row for a growing reply. end(msg) puts the finished message in its place. */
function _liveReply(typingRow) {
  const container = $('messages');
  let text = '', shown = 0, row = null, frame = 0, last = 0, stepRow = null;
  const steps = [];
  const atBottom = () => container.scrollHeight - container.scrollTop - container.clientHeight < 120;
  const toBottom = () => container.scrollTo({ top: container.scrollHeight, behavior: 'instant' });

  const draw = (now) => {
    frame = requestAnimationFrame(draw);
    if (now - last < 40 || shown >= text.length) return;
    last = now;
    // Models send text in lumps: reveal it evenly, faster when a lot is waiting
    shown = Math.min(text.length, shown + Math.max(3, Math.ceil((text.length - shown) / 6)));
    const follow = atBottom();
    if (!row) {
      row = renderMessage({ role: 'assistant', content: '' }, false);
      row.classList.add('streaming');
      row.setAttribute('aria-busy', 'true');
      typingRow.style.display = 'none';
    }
    let part = text.slice(0, shown).replace(/【[^】]*(】|$)/g, '');
    if ((part.match(/```/g) || []).length % 2) part += '\n```';      // a code block that is still open
    row.querySelector('.bubble').innerHTML = formatContent(part, true);
    if (follow) toBottom();
  };
  frame = requestAnimationFrame(draw);

  return {
    text: () => text,
    add(piece) { text += piece; },
    steps: () => steps,
    step(step) {
      steps[step.id] = step;
      const shown = steps.filter(Boolean);        // they can arrive in any order
      const follow = atBottom();
      if (stepRow) updateSteps(stepRow, shown);
      else {
        stepRow = stepsRow(shown);
        typingRow.before(stepRow);
      }
      if (follow) toBottom();
    },
    reset() {
      text = ''; shown = 0;
      row?.remove(); row = null;
      typingRow.style.display = '';
    },
    end(msg) {
      cancelAnimationFrame(frame);
      typingRow.remove();
      // The finished message goes in before the live one leaves, so the page does not jump
      const follow = !!row && atBottom();
      if (msg) renderMessage(msg, !row);
      row?.remove();
      stepRow?.remove();
      if (follow) toBottom();
    }
  };
}

/* ── Edit the last message: the new text replaces it and its reply, and Heros answers again ── */
function startEditMessage(btn) {
  if (isLoading || voiceActive) { showNotification('Wait for the reply to finish first', 'info'); return; }
  const msg = messages.findLast(m => m.role === 'user');
  const row = btn.closest('.msg-row');
  if (!msg || !row) return;
  const content = row.querySelector('.msg-content');

  const box = document.createElement('div');
  box.className = 'msg-edit';
  box.innerHTML = `
    <textarea aria-label="Edit message"></textarea>
    <div class="msg-edit-btns">
      <button type="button" class="btn btn-sm btn-ghost">Cancel</button>
      <button type="button" class="btn btn-sm">Send</button>
    </div>`;
  const input = box.querySelector('textarea');
  const [cancelBtn, sendBtn] = box.querySelectorAll('button');
  const fit = () => { input.style.height = 'auto'; input.style.height = input.scrollHeight + 'px'; };
  const close = () => { box.remove(); content.classList.remove('editing'); };
  const send = () => {
    const text = input.value.trim();
    if (!text && !msg.files?.length) return;
    if (!_resendLastMessage(msg, text)) close();
  };
  cancelBtn.onclick = close;
  sendBtn.onclick = send;
  input.oninput = fit;
  input.onkeydown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
    else if (e.key === 'Escape') close();
  };

  content.classList.add('editing');
  content.appendChild(box);
  input.value = msg.content || '';
  fit(); input.focus();
}

/* Replace the last message and its reply with a new try. False when `msg` is no longer the last message. */
function _resendLastMessage(msg, text, saveFiles = true) {
  const at = messages.indexOf(msg);
  if (isLoading || voiceActive || at === -1 || messages.slice(at + 1).some(m => m.role === 'user')) return false;
  const row = [...$$('#messages .user-row')].pop();
  messages.length = at;                                   // the old message and reply leave the history
  while (row.nextSibling) row.nextSibling.remove();
  row.remove();
  _dispatchMessage(text, msg.files || [], msg.id || null, saveFiles);
  return true;
}

function regenerateReply() {
  const msg = messages.findLast(m => m.role === 'user');
  if (!msg || !_resendLastMessage(msg, msg.content)) showNotification('Wait for the reply to finish first', 'info');
}

/* ── Export the open chat ── */
function _chatTitle() {
  return chatList.find(c => c.session_id === currentSessionId)?.preview
    || (messages.find(m => m.role === 'user')?.content || 'Heros chat').slice(0, 50);
}

function exportMarkdown() {
  if (!messages.length) return;
  const title = _chatTitle();
  const body = messages.map(m => {
    const files = (m.files || []).map(f => `_Attached: ${f.name}_\n\n`).join('');
    return `**${m.role === 'user' ? 'You' : 'Heros'}:**\n\n${files}${m.content || ''}`;
  }).join('\n\n---\n\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([`# ${title}\n\n${body}\n`], { type: 'text/markdown' }));
  a.download = (title.replace(/[\\/:*?"<>|\n]+/g, ' ').trim() || 'Heros chat') + '.md';
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/* Uses the browser's own "Save as PDF", which keeps code, tables and maths as they look here */
function exportPdf() {
  if (!messages.length) return;
  const root = document.documentElement;
  const theme = root.getAttribute('data-theme'), pageTitle = document.title;
  root.setAttribute('data-theme', 'light');
  document.title = _chatTitle();          // becomes the suggested file name
  window.addEventListener('afterprint', () => {
    root.setAttribute('data-theme', theme);
    document.title = pageTitle;
  }, { once: true });
  setTimeout(() => window.print(), 50);   // lets the menu close first
}

/* ── Voice → Chat thread ── */
function pushVoiceToChat(userText, aiText, data, filesPayload = []) {
  if (!userText) return;
  activateChatBg();
  const userMsg = { role: 'user', content: userText, files: filesPayload ? [...filesPayload] : [], mode: 'voice' };
  messages.push(userMsg); renderMessage(userMsg);
  if (aiText) {
    const aiMsg = { role: 'assistant', content: aiText, mode: 'voice' };
    messages.push(aiMsg); renderMessage(aiMsg);
  }
  const active = document.querySelector('.history-item.active');
  if (active && !active.dataset.sessionId && (active.textContent.includes('Welcome chat') || active.textContent.includes('New chat'))) {
    active.innerHTML = '<i class="fa-solid fa-microphone"></i><span class="history-preview">' + escHtml(userText.slice(0, 40)) + '</span>';
  }
}

/* ════════ RENDER MESSAGE ════════ */
function renderMessage(msg, scroll = true) {
  const container = $('messages'); if (!container) return;
  const isUser     = msg.role === 'user';
  const row = document.createElement('div');
  row.className = 'msg-row' + (isUser ? ' user-row' : ' ai-row');

  const initials   = (currentUser && isUser) ? currentUser.initials : (isUser ? 'U' : '');
  const avatarHTML = isUser
    ? initials
    : '<img src="/static/images/heros-face.png" alt="Heros">';

  let filesHTML = '';
  if (msg.files?.length > 0) {
    filesHTML = _filesRow(msg.files).outerHTML;
  }

  let modeTag = '';
  // Removed modeTag rendering per user request

  const displayName = isUser ? (currentUser ? currentUser.name.split(' ')[0] : 'You') : (msg.is_developer ? 'Developer AI' : "Heros");

  let devFooter = '';
  if (msg.is_developer) {
    const ok = msg.status_code === 200;
    devFooter = `<div class="dev-footer">
      <div><span class="dev-k">Model</span><span class="dev-v">${escHtml(msg.dev_model || 'Unknown')}</span></div>
      <div><span class="dev-k">Status</span><span class="dev-v ${ok ? 'ok' : 'bad'}">${msg.status_code || 'Unknown'}</span></div>
      <div><span class="dev-k">Time</span><span class="dev-v">${msg.time_taken ? msg.time_taken + 's' : 'Unknown'}</span></div>
      <div><span class="dev-k">Error</span><span class="dev-v">${msg.error ? escHtml(msg.error) : 'None'}</span></div>
    </div>`;
  }

  const sourceBtn = msg.web_evidence ? `
        <button class="msg-action source-btn" onclick="showWebEvidenceModal(this)" data-evidence="${escHtml(msg.web_evidence)}" title="${escHtml(extractWebEvidenceTitles(msg.web_evidence).join(', ') + '...')}">
          <i class="fa-solid fa-globe"></i> Sources
        </button>` : '';
  const voiceBadge = (msg.mode === 'voice') ? '<span class="voice-msg-badge"><i class="fa-solid fa-microphone-lines"></i> Voice</span>' : '';

  row.innerHTML = `
    ${isUser ? '' : `<div class="msg-avatar ai">${avatarHTML}</div>`}
    <div class="msg-content ${isUser ? 'user' : 'ai'}">
      <div class="sender-row"><span class="sender">${escHtml(displayName)}</span>${voiceBadge}</div>
      ${modeTag}${filesHTML}
      <div class="bubble">${formatContent(msg.content || '')}${devFooter}</div>
      <div class="msg-actions">
        <button class="msg-action copy-msg-btn" title="Copy" onclick="copyMsg(this)"><i class="fa-regular fa-copy"></i></button>
        ${isUser ? '' : '<button class="msg-action regen-btn" title="Regenerate" aria-label="Regenerate reply" onclick="regenerateReply()"><i class="fa-solid fa-rotate-right"></i></button>'}
        ${isUser ? '<button class="msg-action edit-msg-btn" title="Edit" aria-label="Edit message" onclick="startEditMessage(this)"><i class="fa-solid fa-pen"></i></button>' : ''}
        ${sourceBtn}
      </div>
    </div>`;

  // If the reply is a login-required alert, inject navigation buttons into the bubble
  if (!isUser && msg.content && msg.content.includes('Login Required')) {
    const bubble = row.querySelector('.bubble');
    if (bubble) {
      const btnRow = document.createElement('div');
      btnRow.className = 'bubble-cta-row';
      btnRow.innerHTML = `
        <a href="/" class="btn btn-sm">
          <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" fill="currentColor" viewBox="0 0 16 16"><path d="M8.354 1.146a.5.5 0 0 0-.708 0l-6 6A.5.5 0 0 0 1.5 7.5v7a.5.5 0 0 0 .5.5h4.5a.5.5 0 0 0 .5-.5v-4h2v4a.5.5 0 0 0 .5.5H14a.5.5 0 0 0 .5-.5v-7a.5.5 0 0 0-.146-.354L13 5.793V2.5a.5.5 0 0 0-.5-.5h-1a.5.5 0 0 0-.5.5v1.293L8.354 1.146z"/></svg>
          Go to Home
        </a>
        <button type="button" class="btn btn-sm btn-outline" onclick="showAuthScreen(); switchAuthTab('login')">
          <i class="fa-solid fa-right-to-bracket"></i> Log in
        </button>`;
      bubble.appendChild(btnRow);
    }
  }

  if (msg.storage_full) row.querySelector('.bubble').after(storageCard(msg.storage_full));
  if (msg.connect?.length) row.querySelector('.bubble').after(connectCard(msg.connect));
  if (!isUser && msg.steps?.length) container.appendChild(stepsRow(msg.steps, true));
  container.appendChild(row);

  if (isUser) {
    container.scrollTop = container.scrollHeight;
  } else {
    if (scroll) container.scrollTo({ top: Math.max(0, row.offsetTop - 20), behavior: 'smooth' });
    // Render math in the new bubble using KaTeX auto-render
    const bubble = row.querySelector('.bubble');
    if (bubble && window.renderMathInElement) {
      try {
        // Only what formatContent found: prices and code stay as they are
        bubble.querySelectorAll('.math-inline, .math-block').forEach(math => renderMathInElement(math, {
          delimiters: [
            { left: '$$', right: '$$', display: true },
            { left: '$',  right: '$',  display: false }
          ],
          throwOnError: false
        }));
      } catch(e) {}
    }
    // Highlight code blocks if syntax highlighting is enabled
    if (bubble && userSettings.syntaxHighlighting && window.hljs) {
      bubble.querySelectorAll('pre code').forEach((block) => {
        try { hljs.highlightElement(block); } catch(e) {}
      });
    }
  }
  return row;
}


/* ════════ TYPING INDICATOR ════════ */
function showTyping(mode) {
  const container = $('messages');
  if (!container) return document.createElement('div');
  const row = document.createElement('div');
  row.className = 'msg-row';

  // Decide the list of task words
  let tasks = ['Processing query', 'Identifying task', 'Formulating response', 'Finalizing response'];
  if (mode === 'websearch' || mode === 'voice_search') {
    tasks = ['Processing query', 'Identifying task', 'Searching the web', 'Synthesizing search data', 'Finalizing response'];
  } else if (mode === 'coding' || mode === 'search_code') {
    tasks = ['Processing query', 'Identifying task', 'Generating code', 'Finalizing response'];
  } else if (mode === 'file_handle' || mode === 'code_file' || mode === 'voice_file') {
    tasks = ['Processing query', 'Identifying task', 'Reading attachments', 'Analyzing file data', 'Finalizing response'];
  } else if (mode === 'search_file' || mode === 'search_code_file' || mode === 'voice_search_file') {
    tasks = ['Processing query', 'Identifying task', 'Reading attachments', 'Searching the web', 'Analyzing file data', 'Finalizing response'];
  } else if (mode === 'Voice Chat' || mode === 'voice_message' || mode === 'zeno_voice') {
    tasks = ['Processing query', 'Formulating response', 'Finalizing response'];
  }

  row.className = 'msg-row ai-row typing-row';
  row.innerHTML = `
    <div class="msg-avatar ai thinking">
      <img src="/static/images/heros-face.png" alt="Heros">
    </div>
    <div class="msg-content ai">
      <div class="sender-row"><span class="sender">Heros</span></div>
      <div class="typing-inline">
        <div class="spinnerContainer">
          <div class="spinner"></div>
          <div class="loader">
            <div class="words-wrapper">
              <span class="word active-word">Processing query</span>
              <span class="word next-word"></span>
            </div>
          </div>
        </div>
      </div>
    </div>`;

  // Animation controller
  const wrapper = row.querySelector('.words-wrapper');
  const activeWord = row.querySelector('.active-word');
  const nextWord = row.querySelector('.next-word');

  if (wrapper && activeWord && nextWord) {
    let index = 0;
    activeWord.textContent = tasks[0];

    const intervalId = setInterval(() => {
      if (index >= tasks.length - 1) {
        clearInterval(intervalId);
        return;
      }
      index++;

      nextWord.textContent = tasks[index];
      wrapper.classList.remove('no-transition');
      wrapper.classList.add('slide-up');

      setTimeout(() => {
        activeWord.textContent = tasks[index];
        wrapper.classList.add('no-transition');
        wrapper.classList.remove('slide-up');
      }, 350); // Matches CSS transition duration
    }, 1500); // Shift every 1.5s

    row._loaderInterval = intervalId;
  }

  // Override remove to clean up the interval automatically
  const originalRemove = row.remove;
  row.remove = function() {
    if (row._loaderInterval) {
      clearInterval(row._loaderInterval);
    }
    originalRemove.call(row);
  };

  container.appendChild(row);
  container.scrollTop = container.scrollHeight;
  return row;
}

function copyMsg(btn) {
  const bubble = btn.closest('.msg-content')?.querySelector('.bubble');
  if (!bubble) return;
  navigator.clipboard.writeText(bubble.innerText || bubble.textContent).then(() => {
    btn.innerHTML = '<i class="fa-solid fa-check"></i>';
    btn.style.color = 'var(--accent)';
    setTimeout(() => { btn.innerHTML = '<i class="fa-regular fa-copy"></i>'; btn.style.color = ''; }, 2000);
  }).catch(err => console.error('Copy failed:', err));
}

/* ════════════════════════════════════════════════════════════════
   FORMAT CONTENT
   — FIX 1: Strip web-search boilerplate prefix lines
   — FIX 2: Convert bare URLs into clickable <a> tags
   ════════════════════════════════════════════════════════════════ */

function copyCodeBlock(btn) {
  const code = btn.closest('.code-block')?.querySelector('code');
  if (!code) return;
  navigator.clipboard.writeText(code.innerText).then(() => {
    btn.innerHTML = '<i class="fa-solid fa-check"></i>';
    btn.style.color = 'var(--accent)';
    setTimeout(() => { btn.innerHTML = '<i class="fa-regular fa-copy"></i>'; btn.style.color = ''; }, 2000);
  });
}

/* ── FIX 1: Strip web-search boilerplate prefix ──────────────────
   Removes lines like:
     "Here is what I found for: ..."
     "Wikipedia:"
     "DuckDuckGo:"
     "Search results:"
   These are injected by perform_web_search() in web_search.py.
   We strip them client-side so no backend change is required,
   though the backend fix below is the cleaner solution.
─────────────────────────────────────────────────────────────────── */
function _stripWebSearchPrefix(text) {
  return text
    // "Here is what I found for: <query>" — any capitalisation
    .replace(/^here\s+is\s+what\s+i\s+found\s+for\s*:\s*.+\n?/im, '')
    // Source labels on their own line: "Wikipedia:", "DuckDuckGo:", "Search results:"
    .replace(/^(wikipedia|duckduckgo|search\s+results?)\s*:\s*\n?/gim, '')
    // Trim any leading blank lines left behind
    .replace(/^\s*\n/, '')
    .trimStart();
}

/* ── FIX 2: Convert bare URLs to clickable links ─────────────────
   Runs BEFORE HTML escaping so we work on raw text.
   Produces safe anchor tags with rel="noopener noreferrer".
   Supports http/https and www. URLs.
   Skips URLs already inside markdown []() links.
─────────────────────────────────────────────────────────────────── */
function _linkifyUrls(text) {
  // \x01 separates address and label: "|" would split table cells
  const link = (href, label) => `\x00LINK:${href}\x01${label}\x00`;
  text = text.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, href) => link(href, label));

  return text.replace(/(?<![\x00:\x01\w])((https?:\/\/|www\.)[^\s<>"')\]|\x00\x01]+)/g, (match, _full, _proto, offset, all) => {
    if (all.slice(0, offset).lastIndexOf('\x00LINK:') >= Math.max(0, all.slice(0, offset).lastIndexOf('\x00'))) return match; // already in a link
    const trail = match.match(/[.,;:!?*]+$/)?.[0] || '';      // end of the sentence, not of the address
    const url = match.slice(0, match.length - trail.length);
    const href = url.startsWith('www.') ? 'https://' + url : url;
    let display = url;
    try {
      const u = new URL(href);
      display = u.hostname + (u.pathname !== '/' ? u.pathname.slice(0, 30) + (u.pathname.length > 30 ? '…' : '') : '');
    } catch (_) { }
    return link(href, display) + trail;
  });
}

/* Restore link placeholders after HTML escaping */
function _restoreLinks(text) {
  return text.replace(/\x00LINK:([^\x00\x01]+)\x01([^\x00]+)\x00/g, (_, href, display) => {
    let safeHref = href;
    try {
      if (!/^https?:$/.test(new URL(safeHref).protocol)) return display;     // never javascript:
    } catch (_) {
      return display;
    }
    return `<a href="${safeHref.replace(/"/g, '&quot;')}" target="_blank" rel="noopener noreferrer" class="msg-link">${display}</a>`;
  });
}

/* $x^2$ is maths, "$200, though you said $100" is not: the text may not start or end with a space, and no digit may follow */
const BLOCK_MATH = /\$\$([\s\S]+?)\$\$/g;
const INLINE_MATH = /(?<![\\$\w])\$(?![\s$])([^$\n]*[^\s$\\])\$(?![$\d])/g;

/* "$20 a month in US$" has words after the number, which a formula writes as \text{} */
function _isPrice(inner) { return /^\d.*[a-z]{3,}/i.test(inner) && !/[\\^_=]/.test(inner); }

function formatContent(raw, streaming = false) {
  let text = (raw || '').replace(/[\u2010\u2011]/g, '-');     // look-alike dashes in older replies break web addresses

  // ── Files Heros made become cards (see tools.js) ──────────────
  const fileCards = [];
  if (streaming) text = text.replace(/<(?:h(?:e(?:r(?:o(?:s(?:-[^>]*)?)?)?)?)?)?$/, '');      // a tag that is still being written
  text = text.replace(FILE_TAG, (_, name, content, end) => {
    fileCards.push(fileCard(name, content, !!end, streaming));
    return `\n%%FILECARD_${fileCards.length - 1}%%\n`;
  });

  // ── Step 0: strip web-search boilerplate prefix ──────────────
  text = _stripWebSearchPrefix(text);

  // ── Protect code blocks (extract before escaping) ─────────────
  const codeBlocks = [];
  text = text.replace(/```(\w+)?\n?([\s\S]*?)```/g, (_, lang, code) => {
    const i = codeBlocks.length;
    const safeCode = code.trim()
      .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
    const highlightClass = userSettings.syntaxHighlighting ? `language-${lang || 'text'}` : '';
    codeBlocks.push(
      `<div class="code-block">
        <div class="code-lang-bar">
          <span class="code-lang">${lang || 'code'}</span>
          <button class="code-copy-btn" onclick="copyCodeBlock(this)" title="Copy code">
            <i class="fa-regular fa-copy"></i>
          </button>
        </div>
        <pre><code class="${highlightClass}">${safeCode}</code></pre>
      </div>`
    );
    return `%%CODEBLOCK_${i}%%`;
  });

  // ── Protect inline code ───────────────────────────────────────
  const inlineCodes = [];
  text = text.replace(/`([^`]+)`/g, (_, code) => {
    const i = inlineCodes.length;
    const safeCode = code.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
    inlineCodes.push(`<code class="inline-code">${safeCode}</code>`);
    return `%%INLINE_${i}%%`;
  });

  // ── Linkify (after code is protected, so URLs inside code stay as written) ──
  text = _linkifyUrls(text);

  // ── Protect LaTeX math, also inside tables ─────────────────────
  const mathBlocks = [];
  const keepMath = (html) => `%%MATHBLOCK_${mathBlocks.push(html) - 1}%%`;
  text = text.replace(BLOCK_MATH, (_, inner) => keepMath(`<span class="math-block">$$${escHtml(inner)}$$</span>`));
  text = text.replace(INLINE_MATH, (all, inner) => _isPrice(inner) ? all : keepMath(`<span class="math-inline">$${escHtml(inner)}$</span>`));
  text = text.replace(/\\\$/g, () => '$');        // "\$5" is a plain price

  // ── Protect tables ────────────────────────────────────────────
  const tables = [];
  // Updated regex: optional leading pipes, requires a separator line with at least one dash AND at least one pipe
  text = text.replace(/^([ \t]*\|?.*\|.*)\n([ \t]*\|?[:\- ]*[-]+[:\- ]*\|[:\- |]*)\n((?:[ \t]*\|?.*\|.*\n?)*)/gm,
    (_, header, _sep, body) => {
      const i = tables.length;
      const parseRow = (row) => {
        // Remove leading/trailing pipes and split by pipe
        return row.trim().replace(/^\||\|$/g, '').split('|').map(c => {
          let cell = c.trim();
          // Escape HTML for security but preserve <br> tags
          cell = cell.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
          cell = cell.replace(/&lt;br\s*\/?&gt;/gi, '<br>');

          // Apply basic markdown formatting within cells
          cell = cell.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');
          cell = cell.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
          cell = cell.replace(/\*([^*]+?)\*/g, '<em>$1</em>');
          cell = cell.replace(/`([^`]+)`/g, '<code class="inline-code">$1</code>');
          return cell;
        });
      };
      const ths = parseRow(header).map(c => `<th>${c}</th>`).join('');
      const trs = body.trim().split('\n').filter(r => r.trim())
        .map(r => `<tr>${parseRow(r).map(c => `<td>${c}</td>`).join('')}</tr>`).join('');
      tables.push(
        `<div class="msg-table-wrap"><table class="msg-table">` +
        `<thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`
      );
      return `%%TABLE_${i}%%`;
    }
  );

  // ── HTML-escape everything else ───────────────────────────────
  text = text
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;').replace(/'/g,'&#39;');

  // ── Markdown: headings ────────────────────────────────────────
  text = text.replace(/^###### (.+)$/gm, '<h6 class="msg-h6">$1</h6>');
  text = text.replace(/^##### (.+)$/gm,  '<h5 class="msg-h5">$1</h5>');
  text = text.replace(/^#### (.+)$/gm,   '<h4 class="msg-h4">$1</h4>');
  text = text.replace(/^### (.+)$/gm,    '<h3 class="msg-h3">$1</h3>');
  text = text.replace(/^## (.+)$/gm,     '<h2 class="msg-h2">$1</h2>');
  text = text.replace(/^# (.+)$/gm,      '<h1 class="msg-h1">$1</h1>');

  // ── Markdown: bold / italic ───────────────────────────────────
  text = text.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');
  text = text.replace(/\*\*(.+?)\*\*/g,     '<strong>$1</strong>');
  text = text.replace(/\*([^*\n]+?)\*/g,    '<em>$1</em>');

  // ── Markdown: lists ───────────────────────────────────────────
  // First: fix "number on its own line" pattern — join `1.\nText` into `1. Text`
  text = text.replace(/^([ \t]*\d+\.)\n+(?=\S)/gm, '$1 ');
  text = text.replace(/^[ \t]*[-•*]\s+(.+)$/gm, '<li>$1</li>');
  text = text.replace(/((<li>(?!.*class=).*?<\/li>\n?)+)/gs, '<ul class="msg-list">$1</ul>');
  text = text.replace(/^[ \t]*\d+\.\s+(.+)$/gm, '<li class="ol-item">$1</li>');
  text = text.replace(/((<li class="ol-item">.*?<\/li>\n?)+)/gs, '<ol class="msg-list msg-ol">$1</ol>');

  // ── Horizontal rule ───────────────────────────────────────────
  text = text.replace(/^---$/gm, '<hr class="msg-hr">');

  // ── Newlines → <br> ──────────────────────────────────────────
  text = text.replace(/\n/g, '<br>');

  // ── Clean up double <br> around block elements ────────────────
  text = text.replace(/<br>\s*(<\/?(?:ul|ol|li|h[123]|hr|div|pre|table|thead|tbody|tr|th|td))/g, '$1');
  text = text.replace(/(<\/(?:ul|ol|h[123]|hr|div|pre|table|tbody|tr|th|td)>)\s*<br>/g, '$1');

  // ── Restore protected blocks ──────────────────────────────────
  tables.forEach((block, i)      => { text = text.replace(`%%TABLE_${i}%%`,    () => block); });
  codeBlocks.forEach((block, i) => { text = text.replace(`%%CODEBLOCK_${i}%%`, () => block); });
  inlineCodes.forEach((block, i) => { text = text.replace(`%%INLINE_${i}%%`,   () => block); });
  mathBlocks.forEach((block, i)    => { text = text.replace(`%%MATHBLOCK_${i}%%`, () => block); });

  // ── v6: drop stray line breaks hugging block elements ─────────
  text = text.replace(/(?:<br>\s*)+(?=<div class="(?:code-block|msg-table-wrap)")/g, '');
  text = text.replace(/(<\/code><\/pre>\s*<\/div>|<\/table><\/div>)(?:\s*<br>)+/g, '$1');

  // ── FIX 2: Restore clickable link placeholders ────────────────
  text = _restoreLinks(text);
  fileCards.forEach((card, i) => { text = text.replace(new RegExp(`(?:<br>\\s*)*%%FILECARD_${i}%%(?:\\s*<br>)*`), () => card); });

  return text;
}

function escHtml(str) {
  return (str || '')
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}

/* ════════ UI CONTROLS ════════ */
function _setTempChat(on) {
  tempChatActive = on;
  $('tempChatBtn')?.classList.toggle('active', on);
  $('tempBanner')?.classList.toggle('visible', on);
}

function toggleTempChat() {
  if (isLoading) { showNotification('Wait for the reply to finish first', 'info'); return; }
  _setTempChat(!tempChatActive);
  // Saved and temporary messages never share a chat, and a temporary one is not in Recents
  if (messages.length || currentSessionId) newChat();
  if (tempChatActive) $$('.history-item').forEach(i => i.dataset.sessionId ? i.classList.remove('active') : i.remove());

  // Provide user feedback
  if (tempChatActive) {
    showNotification('Temporary chat enabled — messages won\'t be saved', 'info');
  } else {
    showNotification('Temporary chat disabled — messages will be saved', 'info');
  }
}

function togglePlusMenu(e) {
  e?.stopPropagation();
  plusMenuOpen = !plusMenuOpen;
  $('plusMenu')?.classList.toggle('open', plusMenuOpen);
  $('plusBtn')?.classList.toggle('open', plusMenuOpen);
}

function closePlusMenu() {
  plusMenuOpen = false;
  $('plusMenu')?.classList.remove('open');
  $('plusBtn')?.classList.remove('open');
}

document.addEventListener('click', (e) => {
  const wrap = $('plusWrap');
  if (wrap && !wrap.contains(e.target)) closePlusMenu();
});

function triggerAttach() {
  if (requireLogin('File upload')) return;
  closePlusMenu();
  $('fileInput')?.click();
}

function toggleCodingMode() {
  if (requireLogin('Coding mode')) return;
  isCodeMode = !isCodeMode;
  const btn = $('codeToggleBtn');
  if (btn) {
    btn.classList.toggle('active', isCodeMode);
  }
}

function setMode(mode) {
  closePlusMenu();
  if ((mode === 'websearch' || mode === 'coding') && requireLogin(mode === 'coding' ? 'Coding mode' : 'Web search')) return;
  if (mode === 'websearch') {
    isSearchMode = true;
    $('searchToggleBtn')?.classList.add('active');
  } else if (mode === 'coding') {
    isCodeMode = true;
    $('codeToggleBtn')?.classList.add('active');
  } else {
    activeMode = mode;
  }
  $('chatInput')?.focus();
}

function clearMode() {
  activeMode = null;
  isSearchMode = false;
  isCodeMode = false;
  const badge = $('modeBadge');
  if (badge) { badge.classList.remove('visible'); badge.className = 'mode-badge'; }
  const searchBtn = $('searchToggleBtn');
  if (searchBtn) {
    searchBtn.classList.remove('active');
  }
  const codeBtn = $('codeToggleBtn');
  if (codeBtn) {
    codeBtn.classList.remove('active');
  }
}

function switchSettingsNav(name) {
  document.querySelectorAll('.settings-nav-item').forEach(i => i.classList.remove('active'));
  document.querySelectorAll('.settings-panel').forEach(p => p.classList.remove('active'));
  $('snav-' + name)?.classList.add('active');
  $('spanel-' + name)?.classList.add('active');
  if (name === 'tools') renderToolsPanel();
  if (name === 'memory') renderMemoryPanel();
  if (name === 'storage') renderStoragePanel();
  if (name === 'apikeys') {
    updateApiKeysPlaceholders();
  }
}

async function sendHomeSupportMessage() {
  const catEl = document.getElementById('home-help-category');
  const subjEl = document.getElementById('home-help-subject');
  const msgEl = document.getElementById('home-help-message');
  const btnEl = document.getElementById('home-help-submit-btn');

  const category = catEl ? catEl.value : 'General Support';
  const rawSubject = subjEl ? subjEl.value.trim() : '';
  const message = msgEl ? msgEl.value.trim() : '';

  if (!message) {
    showNotification('Please enter a message before sending your support request.', 'error');
    return;
  }

  const subject = rawSubject ? `[${category}] ${rawSubject}` : `[${category}] Support Inquiry`;

  if (btnEl) {
    btnEl.disabled = true;
    btnEl.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Sending...';
  }

  try {
    const res = await fetch('/api/platform/help/send', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken()
      },
      credentials: 'include',
      body: JSON.stringify({ subject, message })
    });
    const data = await getJsonResponse(res);
    if (res.ok && data.success) {
      showNotification(data.message || 'Support message submitted successfully!', 'success');
      if (subjEl) subjEl.value = '';
      if (msgEl) msgEl.value = '';
    } else {
      showNotification(data.error || 'Failed to send support message.', 'error');
    }
  } catch (err) {
    console.error('Support message error:', err);
    showNotification('Network error while sending support message.', 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.innerHTML = '<i class="fa-solid fa-paper-plane"></i> Submit Support Message';
    }
  }
}

/* Legacy tab switcher kept for any old references */
function switchPTab(name, btn) {
  const map = { interface: 'general', about: 'personalization', instructions: 'instructions' };
  switchSettingsNav(map[name] || name);
}

function toggleUserMenu() {
  userMenuOpen = !userMenuOpen;
  $('userDropdown')?.classList.toggle('open', userMenuOpen);
  $('userChevron')?.classList.toggle('open', userMenuOpen);
}

function closeUserMenu() {
  userMenuOpen = false;
  $('userDropdown')?.classList.remove('open');
  $('userChevron')?.classList.remove('open');
}

async function openPersonalization() { openSettings('personalization'); }

async function openSettings(panel) {
  closeUserMenu();
  loadUserSettings();
  switchSettingsNav(panel || 'general');
  $('personalizationModal')?.classList.add('active');
}


function openHelp()       { openSettings('help'); }
function openAboutHeros() { openSettings('about'); }
function closeModal(id)   { $(id)?.classList.remove('active'); }

document.querySelectorAll('.modal-overlay').forEach(overlay => {
  overlay.addEventListener('click', (e) => { if (e.target === overlay) closeModal(overlay.id); });
});

function toggleSidebar() {
  if (window.HerosShell) { HerosShell.toggleSidebar(); return; }
  const sb = $('sidebar');
  const bd = $('sidebarBackdrop');
  sb?.classList.toggle('open');
  bd?.classList.toggle('visible', sb?.classList.contains('open'));
}


function newChat({ push = true } = {}) {
  if (push) _setChatUrl(null);
  messages = []; attachedFiles = []; clearMode();
  isSearchMode = true; $('searchToggleBtn')?.classList.add('active');
  currentSessionId = null;
  const md = $('messages'), ws = $('welcomeScreen'), ap = $('attachPreviewRow');
  if (md) { md.innerHTML = ''; md.style.display = 'none'; }
  if (ws) { ws.classList.remove('chat-bg'); ws.style.display = ''; }
  if (ap) ap.innerHTML = '';
  _setEmptyState(true);
  setTimeout(() => $('chatInput')?.focus(), 30);
  const hist = $('historyList');
  if (hist && currentUser) {
    hist.querySelectorAll('.history-item').forEach(i => i.dataset.sessionId ? i.classList.remove('active') : i.remove());
    if (tempChatActive) return;
    const el = document.createElement('div');
    el.className = 'history-item active';
    el.innerHTML = '<i class="fa-regular fa-message"></i><span class="history-preview">New chat</span>';
    hist.insertBefore(el, hist.firstChild);
  }
}

function addSystemNote(text) {
  const md = $('messages');
  if (!md || md.style.display === 'none') return;
  const note = document.createElement('div');
  note.className = 'system-note';
  note.textContent = text;
  md.appendChild(note);
}

function fillSuggestion(text) {
  const inp = $('chatInput'); if (!inp) return;
  inp.value = text; autoResize(inp); toggleSendBtn(); inp.focus();
}

function handleKey(e) {
  if (toolMenuKey(e)) return;
  if (e.key === 'ArrowUp' && !e.target.value && !isLoading) {
    const btn = [...$$('#messages .edit-msg-btn')].pop();
    if (btn) { e.preventDefault(); startEditMessage(btn); }
    return;
  }
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    const inp = $('chatInput');
    const hasContent = (inp && (inp.value.trim().length > 0 || attachedFiles.length > 0));
    if (hasContent && !isLoading) sendMessage();
  }
}

function autoResize(el) {
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 200) + 'px';
}

function handleSendMicClick() {
  if (isLoading) {
    if (currentAbortController) {
      const abortReqId = currentAbortController.req_id;
      currentAbortController.abort();
      currentAbortController = null;

      if (abortReqId) {
        fetch('/api/chat/abort', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ req_id: abortReqId })
        }).catch(e => console.error(e));
      }
    }
    return;
  }
  const inp = $('chatInput');
  const hasContent = (inp && (inp.value.trim().length > 0 || attachedFiles.length > 0));
  if (hasContent) {
    sendMessage();
  } else {
    toggleInlineMic();
  }
}

/* Unsent text survives a page reload. It stays in this tab only and goes when the tab is closed. */
const DRAFT_KEY = 'heros_draft';
function _saveDraft(text) {
  try { text ? sessionStorage.setItem(DRAFT_KEY, text) : sessionStorage.removeItem(DRAFT_KEY); } catch (_) {}
}
(function restoreDraft() {
  const inp = $('chatInput');
  let text = null;
  try { text = sessionStorage.getItem(DRAFT_KEY); } catch (_) {}
  if (inp && text && !inp.value) { inp.value = text; setTimeout(() => { autoResize(inp); toggleSendBtn(); }, 0); }
})();

function toggleSendBtn() {
  const inp = $('chatInput'), btn = $('sendMicBtn'), icon = $('sendMicIcon');
  if (!inp || !btn || !icon) return;
  _saveDraft(inp.value);

  const hasContent = (inp.value.trim().length > 0 || attachedFiles.length > 0);

  btn.style.background = ''; btn.style.color = '';
  if (isLoading) {
    btn.className = 'stop-btn';
    btn.title = 'Stop generating';
    icon.className = 'fa-solid fa-stop';
    btn.disabled = false;
  } else if (hasContent) {
    btn.className = 'send-btn';
    btn.title = 'Send message';
    icon.className = 'fa-solid fa-arrow-up';
    btn.disabled = false;
  } else {
    btn.className = inlineMicOn ? 'mic-btn listening' : 'mic-btn';
    btn.title = inlineMicOn ? 'Listening...' : 'Dictate';
    icon.className = 'fa-solid fa-microphone';
    btn.disabled = false;
  }
  $('inputBox')?.classList.toggle('has-content', hasContent);
}

const MAX_ATTACHED = 14 * 1024 * 1024;      // the server takes 20 MB, and sending makes a file a third bigger
const MAX_PICTURE_SIDE = 2000;

/* A phone photo has far more pixels than an AI looks at. Gives a smaller copy, or the file itself when it is fine. */
async function _shrinkPicture(file) {
  if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) return file;
  try {
    const picture = await createImageBitmap(file);
    const scale = Math.min(1, MAX_PICTURE_SIDE / Math.max(picture.width, picture.height));
    if (scale === 1 && file.size < 1024 * 1024) return file;
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(picture.width * scale); canvas.height = Math.round(picture.height * scale);
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(picture, 0, 0, canvas.width, canvas.height);
    const small = await new Promise(done => canvas.toBlob(done, 'image/jpeg', 0.88));
    return small && small.size < file.size ? small : file;
  } catch (e) {
    return file;                              // the browser cannot open it: the server says what is wrong
  }
}

function handleFiles(files) {
  if (!files?.length) return;
  if (requireLogin('File upload')) return;
  Array.from(files).forEach(file => {
    if (attachedFiles.length >= 5) { showNotification('Maximum 5 files allowed', 'warning'); return; }
    const item = { name: file.name, type: file.type, size: file.size, dataUrl: null };
    attachedFiles.push(item);
    _shrinkPicture(file).then(small => {
      if (small !== file) { item.name = file.name.replace(/\.\w+$/, '') + '.jpg'; item.type = 'image/jpeg'; }
      item.size = small.size;
      const total = attachedFiles.reduce((sum, f) => sum + f.size, 0);
      if (total > MAX_ATTACHED) {
        attachedFiles = attachedFiles.filter(f => f !== item);
        toggleSendBtn();
        showNotification(`${file.name}: too big. All files of a message together can have 14 MB.`, 'error', null, 7000);
        return;
      }
      const reader = new FileReader();
      reader.onload = (e) => {
        item.dataUrl = e.target.result;
        renderChip(item);
        // trigger toggleSendBtn after file is loaded
        toggleSendBtn();
      };
      reader.readAsDataURL(small);
    });
  });
  const fileInput = $('fileInput'); if (fileInput) fileInput.value = '';
}

function renderChip(item) {
  const row = $('attachPreviewRow'); if (!row) return;
  const chip = document.createElement('div');
  chip.className = 'attach-chip'; chip.dataset.name = item.name; chip.dataset.id = item.id || '';
  const icon = { image: 'fa-image', audio: 'fa-file-audio', video: 'fa-file-video' }[item.type.split('/')[0]] || 'fa-file';
  chip.innerHTML = `<i class="fa-regular ${icon}" style="font-size:0.75rem;flex-shrink:0;"></i>
    <span>${escHtml(item.name)}</span>
    <i class="fa-solid fa-xmark rm-chip" ></i>`;
  chip.querySelector('.rm-chip').addEventListener('click', () => removeChip(chip, item));
  row.appendChild(chip);
}

function removeChip(chip, item) {
  chip.remove();
  attachedFiles = attachedFiles.filter(f => f !== item);
  toggleSendBtn();
}

function toggleInlineMic() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { showNotification('Speech recognition not supported. Try Chrome', 'error'); return; }
  if (inlineMicOn) {
    inlineRecog?.stop(); inlineMicOn = false;
    toggleSendBtn(); return;
  }
  inlineRecog = new SR();
  inlineRecog.lang = 'en-US'; inlineRecog.continuous = false; inlineRecog.interimResults = true;
  inlineRecog.onresult = (e) => {
    const transcript = Array.from(e.results).map(r => r[0].transcript).join('');
    const inp = $('chatInput');
    if (inp) { 
      inp.value = transcript; 
      autoResize(inp); 
      toggleSendBtn(); 
      if (!activeMode) activeMode = 'voice_message'; 
    }
  };
  inlineRecog.onerror = (e) => {
    if (e.error === 'aborted' || e.error === 'no-speech') return;
    showNotification(e.error === 'not-allowed'
      ? 'Microphone permission denied. Allow it from the icon next to the address bar.'
      : 'Voice typing does not work in this browser. Try Chrome or Edge, or use Talk.', 'error');
  };
  inlineRecog.onend = () => { inlineMicOn = false; toggleSendBtn(); };
  inlineRecog.start();
  inlineMicOn = true;
  toggleSendBtn();
}

/* ══════════════════════════════════════════════════════
   TTS HELPERS
   ══════════════════════════════════════════════════════ */
function _sanitiseForTTS(raw) {
  let t = (raw || '').replace(FILE_TAG, ' ');    // a file is not read aloud
  t = t.replace(/<[^>]+>/g, ' ');          // strip HTML tags
  t = t.replace(/```[\s\S]*?```/g, ' code block. ');  // code blocks → spoken label
  t = t.replace(/`([^`]+)`/g, '$1');       // inline code → just text
  t = t.replace(BLOCK_MATH, ' ');  // strip block math
  t = t.replace(INLINE_MATH, (all, inner) => _isPrice(inner) ? all : ' ').replace(/\\\$/g, () => '$');  // strip inline math
  t = t.replace(/https?:\/\/[^\s)>\]"']+/gi, '');  // strip URLs
  t = t.replace(/www\.[^\s)>\]"']+/gi, '');
  t = t.replace(/\*\*(.*?)\*\*/g, '$1');   // bold → plain
  t = t.replace(/\*(.*?)\*/g, '$1');       // italic → plain
  t = t.replace(/^#+\s*/gm, '');          // headings → plain
  t = t.replace(/[-*_]{2,}/g, ' ');       // horizontal rules / decorations
  t = t.replace(/[\u{1F600}-\u{1F64F}\u{1F300}-\u{1F5FF}\u{1F680}-\u{1F6FF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}]/gu, '');
  t = t.replace(/\s+/g, ' ').trim();
  return t;
}

let readingAudio = null;
let readingId = 0;          // changes whenever reading is stopped or replaced

function stopReading() {
  readingId++;
  if (readingAudio) { readingAudio.pause(); URL.revokeObjectURL(readingAudio.src); readingAudio = null; }
  window.speechSynthesis?.cancel();
}

/* Reads a chat reply aloud with the server voice, so every browser sounds the same.
   The browser's own voice is only the backup: Chrome's online voices can stay silent. */
async function speakText(raw) {
  stopReading();
  if (isMuted) return;
  const clean = _sanitiseForTTS(raw).slice(0, 500);
  if (!clean) return;
  const id = readingId;
  try {
    const res = await fetch('/api/tts', {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: clean })
    });
    if (!res.ok) throw new Error('TTS ' + res.status);
    const blob = await res.blob();
    if (id !== readingId) return;
    readingAudio = new Audio(URL.createObjectURL(blob));
    await readingAudio.play();
  } catch (err) {
    if (id !== readingId) return;
    console.warn('Server voice failed, using the browser voice:', err);
    if (!(await _speakWithBrowser(clean)) && id === readingId) {
      showNotification('Could not play the voice. Check that this tab is not muted.', 'error');
    }
  }
}

/* ════════ VOICE MODAL STATE ════════ */
function _setVoiceState(state) {
  voiceState = state;
  const statusEl = $('voiceStatus'), speakBtn = $('speakBtn'), pauseBtn = $('pauseVoiceBtn'), waitBtn = $('waitVoiceBtn'), mainWaitBtn = $('mainWaitBtn');
  switch (state) {
    case VOICE_STATE.IDLE:
      if (statusEl) statusEl.textContent = '';
      if (speakBtn) { speakBtn.innerHTML = '<i class="fa-solid fa-microphone"></i> Speak'; speakBtn.classList.remove('recording'); }
      if (pauseBtn) pauseBtn.disabled = true;
      if (waitBtn) waitBtn.disabled = true;
      if (mainWaitBtn) { mainWaitBtn.disabled = true; mainWaitBtn.style.display = 'none'; }
      isListening = false; break;
    case VOICE_STATE.LISTENING:
      if (statusEl) statusEl.innerHTML = '<span class="vs vs-listening"><span class="vs-dot"></span>Listening…</span>';
      if (speakBtn) { speakBtn.innerHTML = '<i class="fa-solid fa-stop"></i> Stop'; speakBtn.classList.add('recording'); }
      if (pauseBtn) pauseBtn.disabled = true;
      if (waitBtn) waitBtn.disabled = true;
      if (mainWaitBtn) { mainWaitBtn.disabled = true; mainWaitBtn.style.display = 'none'; }
      isListening = true; 
      restartMicStream();
      break;
    case VOICE_STATE.THINKING:
      if (statusEl) statusEl.innerHTML = '<span class="vs vs-thinking"><span class="typing-dots"><span></span><span></span><span></span></span> Thinking…</span>';
      if (pauseBtn) pauseBtn.disabled = true;
      if (waitBtn) waitBtn.disabled = true;
      if (mainWaitBtn) { mainWaitBtn.disabled = true; mainWaitBtn.style.display = 'none'; }
      isListening = false; 
      stopMicStream();
      break;
    case VOICE_STATE.SPEAKING:
      if (statusEl) statusEl.innerHTML = '<span class="vs vs-speaking"><i class="fa-solid fa-volume-high"></i> Speaking… <kbd>Space</kbd> to interrupt</span>';
      if (pauseBtn) pauseBtn.disabled = false;
      if (waitBtn) waitBtn.disabled = false;
      if (mainWaitBtn) { mainWaitBtn.disabled = false; mainWaitBtn.style.display = 'inline-flex'; }
      isListening = true; 
      stopMicStream();
      break;
  }
}

function handleWaitButtonClick(e) {
  if (e) {
    try { e.preventDefault(); e.stopPropagation(); } catch(_) {}
  }
  if (voiceActive && voiceState === VOICE_STATE.SPEAKING) {
    try {
      stopCurrentTTSAudio(true);
    } catch(err) {
      console.warn('Error during TTS interruption:', err);
    }
    _setVoiceState(VOICE_STATE.LISTENING);
    const el = $('voiceTranscript'); if (el) el.textContent = 'Speak now…';
    ignoreVoiceUntil = Date.now() + 200;
    restartMicStream().finally(() => {
      if (voiceActive && voiceState === VOICE_STATE.LISTENING) {
        _startRecognition();
      }
    });
  }
}

document.addEventListener('keydown', (e) => {
  if (e.code === 'Space' || e.key === ' ' || e.keyCode === 32) {
    if (voiceActive && voiceState === VOICE_STATE.SPEAKING) {
      const tag = document.activeElement ? document.activeElement.tagName : '';
      if (['INPUT', 'TEXTAREA'].includes(tag) || document.activeElement?.isContentEditable) {
        return;
      }
      e.preventDefault();
      e.stopPropagation();
      handleWaitButtonClick(e);
    }
  }
}, true);

function setModeCodingAndPrompt() {
  setMode('coding');
  if (!currentUser) return;          // setMode asked to sign in
  const inp = $('chatInput');
  if (inp) {
    inp.value = 'Generate code: ';
    autoResize(inp); toggleSendBtn(); inp.focus();
    setTimeout(() => { inp.selectionStart = inp.selectionEnd = inp.value.length; }, 0);
  }
}

function _showTranscript(userText, aiText) {
  const el = $('voiceTranscript'); if (!el) return;
  if (!userText && !aiText) { el.textContent = 'Speak now…'; return; }

  const isInline = el.classList.contains('inline-mode');
  let html = '';

  if (userText) {
    if (isInline) {
      html += `<div class="vt-inline">${escHtml(userText)}</div>`;
    } else {
      html += `<div class="vt-block vt-user"><div class="vt-who">You</div><div class="vt-text">${escHtml(userText)}</div></div>`;
    }
  }

  if (aiText && !isInline) {
    html += `<div class="vt-block vt-ai"><div class="vt-who">Heros</div><div class="vt-text">${formatContent(aiText)}</div></div>`;
  }

  el.innerHTML = html;
  requestAnimationFrame(() => { el.scrollTop = el.scrollHeight; });
}

function _showInterim(text) {
  const el = $('voiceTranscript'); if (!el || !text) return;
  const isInline = el.classList.contains('inline-mode');

  if (isInline) {
    el.innerHTML = `<div class="vt-inline interim">${escHtml(text)}</div>`;
  } else {
    el.innerHTML = `<div class="vt-block vt-user interim"><div class="vt-who">You</div><div class="vt-text">${escHtml(text)}</div></div>`;
  }
  el.scrollTop = el.scrollHeight;
}

function openVoiceModal()  { $('voiceOverlay')?.classList.add('active'); initBallCanvas(); }
function closeVoiceModal() { stopVoiceSession(); $('voiceOverlay')?.classList.remove('active'); }
function toggleVoiceSession() { voiceActive ? stopVoiceSession() : startVoiceSession(); }
function pauseVoiceReply() {
  if (!voiceActive || voiceState !== VOICE_STATE.SPEAKING) return;
  stopCurrentTTSAudio(true);
  _setVoiceState(VOICE_STATE.LISTENING);
  const el = $('voiceTranscript'); if (el) el.textContent = 'Speak now...';
  _startRecognition();
}

async function startVoiceSession() {
  stopReading();
  if (!navigator.mediaDevices?.getUserMedia) {
    showNotification('Voice needs a secure (https) page and a browser with microphone support.', 'error'); return;
  }
  if (!(window.SpeechRecognition || window.webkitSpeechRecognition)) {
    if (!_canRecord()) return;
    useRecorder = true;
  }
  // Create and resume audio inside the click. Later, the browser may keep it silent.
  audioCtx  = new (window.AudioContext || window.webkitAudioContext)();
  audioCtx.resume().catch(() => {});
  try { mediaStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } }); }
  catch (err) {
    audioCtx?.close().catch(() => {}); audioCtx = null;
    showNotification(
      err.name === 'NotFoundError'    ? 'No microphone was found.' :
      err.name === 'NotReadableError' ? 'Another app is using the microphone.' :
      'Microphone permission denied. Allow it from the icon next to the address bar.', 'error');
    return;
  }
  if (!audioCtx) { closeMicStream(); return; }        // closed while the permission box was open
  analyser  = audioCtx.createAnalyser();
  analyser.fftSize = 512; analyser.smoothingTimeConstant = 0.8;
  audioCtx.createMediaStreamSource(mediaStream).connect(analyser);
  voiceActive = true; voiceFinalText = ''; voiceInterimText = '';
  _setVoiceState(VOICE_STATE.LISTENING);
  _startRecognition();
  _watchRecognition();
  const el = $('voiceTranscript'); if (el) el.textContent = 'Speak now…';
}

/* Server transcription needs an account, because it uses the user's Groq or Gemini key */
function _canRecord() {
  if (!window.MediaRecorder || !currentUser) {
    showNotification(currentUser
      ? 'This browser cannot record voice. Please use Chrome or Edge.'
      : 'Voice input does not work in this browser. Use Chrome or Edge, or log in to use it here.', 'error');
    return false;
  }
  return true;
}

/* Loudness detector that adapts to background noise. Each call returns true while someone speaks. */
function _speechDetector() {
  const samples = new Uint8Array(analyser.fftSize);
  let noise = null;
  return () => {
    analyser.getByteTimeDomainData(samples);
    const level = Math.sqrt(samples.reduce((sum, v) => sum + ((v - 128) / 128) ** 2, 0) / samples.length);
    noise = noise === null ? Math.min(level, 0.02) : Math.min(level, noise * 1.01 + 0.00005);
    return level > Math.max(0.015, noise * 3);
  };
}

/* Speech recognition sometimes hears nothing and reports no error (for example when the browser gives it
   another microphone). If the user clearly spoke and no text came for 5 seconds, record instead. */
function _watchRecognition() {
  clearInterval(recognitionWatch);
  if (useRecorder || !window.MediaRecorder || !currentUser || !(hasGroqKey || hasExistingApiKeys)) return;
  const speaking = _speechDetector();
  let loud = 0, firstLoud = 0;
  recognitionHeard = false;
  recognitionWatch = setInterval(() => {
    if (!voiceActive || recognitionHeard || useRecorder) { clearInterval(recognitionWatch); return; }
    if (voiceState !== VOICE_STATE.LISTENING) return;
    if (speaking()) { loud++; firstLoud = firstLoud || Date.now(); }
    if (loud < 8 || Date.now() - firstLoud < 5000) return;
    clearInterval(recognitionWatch);
    if (voiceRecog) { voiceRecog.onend = null; voiceRecog.onerror = null; voiceRecog.onresult = null; try { voiceRecog.abort(); } catch (_) {} voiceRecog = null; }
    useRecorder = true;
    const el = $('voiceTranscript'); if (el) el.textContent = 'Sorry, I missed that. Please say it again…';
    _startRecorder();
  }, 100);
}

/* Backup for browsers whose speech recognition is missing or blocked (Brave, Firefox):
   record one sentence, then let /api/transcribe turn it into text. */
async function _startRecorder() {
  voiceRecorder?.cancel();
  await unmuteMicStream();
  if (!voiceActive || voiceState !== VOICE_STATE.LISTENING || !mediaStream || !analyser) return;

  const recorder = new MediaRecorder(mediaStream);
  const chunks = [], speaking = _speechDetector();
  const started = Date.now();
  let heardAt = 0, keep = false;

  const timer = setInterval(() => {
    if (Date.now() < ignoreVoiceUntil) return;
    if (speaking()) heardAt = Date.now();
    const silent = Date.now() - heardAt, length = Date.now() - started;
    if (heardAt && (silent > 1500 || length > 60000)) { keep = true; finish(); }
    else if (!heardAt && length > 20000) { finish(); _startRecorder(); }     // only silence: start a fresh clip
  }, 100);
  const finish = () => {
    clearInterval(timer);
    if (voiceRecorder === handle) voiceRecorder = null;
    if (recorder.state !== 'inactive') recorder.stop();
  };
  const handle = voiceRecorder = { cancel: () => { keep = false; finish(); } };

  recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
  recorder.onstop = async () => {
    if (!keep || !voiceActive) return;
    _setVoiceState(VOICE_STATE.THINKING);
    const form = new FormData();
    form.append('audio', new Blob(chunks, { type: recorder.mimeType || 'audio/webm' }), 'voice.webm');
    try {
      const res  = await fetch('/api/transcribe', { method: 'POST', headers: { 'X-CSRFToken': getCsrfToken() }, credentials: 'include', body: form });
      const data = await getJsonResponse(res);
      if (!voiceActive) return;
      if (data.status === 'success' && data.text) { _sendToAI(data.text); return; }
      if (data.status !== 'success') {
        showNotification(data.message || 'Could not understand the audio.', 'error');
        if (res.status === 400 || res.status === 401) { stopVoiceSession(); return; }
      }
    } catch (err) {
      showNotification('Could not send your voice. Check your connection.', 'error');
    }
    if (voiceActive) { _setVoiceState(VOICE_STATE.LISTENING); _startRecognition(); }
  };
  recorder.start();
}

function _startRecognition() {
  if (!voiceActive) return;
  if (useRecorder) { _startRecorder(); return; }
  if (voiceRecog) {
    try { voiceRecog.onend = null; voiceRecog.onerror = null; voiceRecog.abort(); } catch (_) {}
    voiceRecog = null;
  }
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return;
  voiceRecog = new SR();
  voiceRecog.lang = 'en-US'; voiceRecog.continuous = true; voiceRecog.interimResults = true;

  voiceRecog.onresult = (event) => {
    recognitionHeard = true;
    if (Date.now() < ignoreVoiceUntil) return;

    let interim = '', final = '';
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const t = event.results[i][0].transcript;
      event.results[i].isFinal ? (final += t + ' ') : (interim += t);
    }

    // While model is THINKING, allow user to modify / add to their spoken message
    if (voiceState === VOICE_STATE.THINKING) {
      const added = (final + interim).trim();
      if (added.length > 0) {
        const lastMsg = messages[messages.length - 1];
        if (lastMsg && lastMsg.role === 'user') {
          lastMsg.content = (lastMsg.content + ' ' + added).trim();
          const bubbles = document.querySelectorAll('.msg-row.user-row .bubble');
          if (bubbles.length > 0) {
            bubbles[bubbles.length - 1].innerHTML = formatContent(lastMsg.content);
          }
        }
        const currentPrompt = messages[messages.length - 1]?.content || added;
        _showTranscript(currentPrompt, 'Thinking…');
      }
      return;
    }

    // Mic is OFF while AI is SPEAKING — ignore any residual events
    if (voiceState === VOICE_STATE.SPEAKING) {
      return;
    }

    if (voiceState !== VOICE_STATE.LISTENING) return;
    if (final.trim()) voiceFinalText += final;
    voiceInterimText = interim;
    _showInterim((voiceFinalText + voiceInterimText).trim());
    clearTimeout(silenceTimer);
    if ((voiceFinalText + voiceInterimText).trim()) {
      silenceTimer = setTimeout(() => {
        const text = (voiceFinalText + voiceInterimText).trim();
        if (text && voiceState === VOICE_STATE.LISTENING && voiceActive) {
          try { voiceRecog.stop(); } catch (_) {}
          _setVoiceState(VOICE_STATE.THINKING);
          _sendToAI(text);
        }
      }, SILENCE_DELAY_MS);
    }
  };

  voiceRecog.onspeechend = () => {};
  voiceRecog.onend = () => {
    if (voiceActive && (voiceState === VOICE_STATE.LISTENING || voiceState === VOICE_STATE.SPEAKING)) {
      setTimeout(() => {
        if (voiceActive) _startRecognition();
      }, 150);
    }
  };
  voiceRecog.onerror = (e) => {
    if (e.error === 'aborted' || e.error === 'no-speech') return;
    console.warn('Speech recognition error:', e.error);
    // The microphone itself works (the session is open), so the browser's speech service is the problem.
    voiceRecog.onend = null; voiceRecog = null;
    if (!_canRecord()) { stopVoiceSession(); return; }
    useRecorder = true;
    _startRecorder();
  };
  try { voiceRecog.start(); } catch (_) {}
}

function muteMicStream() {
  if (mediaStream) {
    try { mediaStream.getAudioTracks().forEach(t => t.enabled = false); } catch(_) {}
  }
}

async function unmuteMicStream() {
  if (!mediaStream) {
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      if (audioCtx && analyser) {
        audioCtx.createMediaStreamSource(mediaStream).connect(analyser);
      }
    } catch (e) {
      console.warn('Failed to get mic stream:', e);
    }
  } else {
    try { mediaStream.getAudioTracks().forEach(t => t.enabled = true); } catch(_) {}
  }
}

function stopMicStream() {
  muteMicStream();
}

function closeMicStream() {
  if (mediaStream) {
    try { mediaStream.getTracks().forEach(t => t.stop()); } catch(_) {}
    mediaStream = null;
  }
}

async function restartMicStream() {
  await unmuteMicStream();
}

async function _sendToAI(userText) {
  if (!voiceActive || !userText) return;
  if (voiceState !== VOICE_STATE.THINKING) _setVoiceState(VOICE_STATE.THINKING);
  _showTranscript(userText, '');
  voiceFinalText = ''; voiceInterimText = '';

  let mode = 'Voice Chat';
  let filesPayload = [];
  const hasFile = attachedFiles.length > 0;
  if (hasFile) {
    filesPayload = [...attachedFiles];
    attachedFiles = [];
    const ap = $('attachPreviewRow'); if (ap) ap.innerHTML = '';
    toggleSendBtn();
  }

  if (isSearchMode && isCodeMode && hasFile) mode = 'voice_search_code_file';
  else if (isSearchMode && isCodeMode) mode = 'voice_search_code';
  else if (isSearchMode && hasFile) mode = 'voice_search_file';
  else if (isCodeMode && hasFile) mode = 'voice_code_file';
  else if (isCodeMode) mode = 'voice_code';
  else if (isSearchMode) mode = 'voice_search';
  else if (hasFile) mode = 'voice_file';

  // Render user message to the main chat screen immediately
  activateChatBg();
  const userMsg = { role: 'user', content: userText, files: filesPayload ? [...filesPayload] : [], mode: 'voice' };
  messages.push(userMsg);
  renderMessage(userMsg);

  const active = document.querySelector('.history-item.active');
  if (active && !active.dataset.sessionId && (active.textContent.includes('Welcome chat') || active.textContent.includes('New chat'))) {
    active.innerHTML = '<i class="fa-solid fa-microphone"></i><span class="history-preview">' + escHtml(userText.slice(0, 40)) + '</span>';
  }

  // Show thinking typing row in chat interface
  const typingRow = showTyping('Voice Chat');

  const sessionHistory = _historyToSend();

  try {
    const res  = await fetch('/api/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() }, credentials: 'include',
      body: JSON.stringify({ 
        message:          userText, 
        model:            currentModel, 
        mode:             mode, 
        session_id:       tempChatActive ? null : currentSessionId,
        temporary_chat:   tempChatActive,
        has_files:        filesPayload.length > 0,
        file_count:       filesPayload.length,
        files:            filesPayload.map(_fileToSend),
        send_history:     sessionHistory,
        remember_history: !!userSettings.rememberHistory
      })
    });
    const data = await getJsonResponse(res);

    // Remove the typing indicator row
    if (typingRow) typingRow.remove();

    if (data.status === 'success') {
      if (data.session_id && !currentSessionId && !tempChatActive) { currentSessionId = data.session_id; _setChatUrl(currentSessionId, true); loadChatHistory(); }
      userMsg.id = data.message_id;
      _filesSaved(userMsg, data.files);
      if (data.skills_added?.length && typeof loadTools === 'function') loadTools(true).catch(() => {});
      const reply = (data.reply || '').trim();
      _showTranscript(userText, reply);
      _setVoiceState(VOICE_STATE.SPEAKING);

      // Render only AI message now
      const aiMsg = { role: 'assistant', content: reply, mode: 'voice' };
      messages.push(aiMsg);
      const aiMsgRow = renderMessage(aiMsg);
      _handleGuestQuota(data);

      currentAITextClean = _sanitiseForTTS(reply).toLowerCase().replace(/[^a-z0-9 ]/g, '').replace(/\s+/g, ' ').trim();

      // Immediately shut off microphone and STT BEFORE starting TTS playback
      try { voiceRecog?.stop(); } catch(_) {}
      stopMicStream();

      _speakReply(reply, aiMsgRow, () => {
        if (!voiceActive) return;
        _setVoiceState(VOICE_STATE.LISTENING);
        const el = $('voiceTranscript'); if (el) el.textContent = 'Speak now…';
        ignoreVoiceUntil = Date.now() + 1500;
        setTimeout(() => {
          if (voiceActive && voiceState === VOICE_STATE.LISTENING) {
            restartMicStream().then(() => _startRecognition());
          }
        }, 1500);
      });
    } else {
      const el = $('voiceStatus'); if (el) el.textContent = 'Error: ' + (data.message || 'AI failed');
      if (voiceActive) { _setVoiceState(VOICE_STATE.LISTENING); _startRecognition(); }
    }
  } catch (err) {
    if (typingRow) typingRow.remove();
    console.error('Voice AI error:', err);
    const el = $('voiceStatus'); if (el) el.textContent = 'Network error. Listening again…';
    if (voiceActive) { _setVoiceState(VOICE_STATE.LISTENING); _startRecognition(); }
  }
}

function _wrapBubbleWords(msgRow) {
  if (!msgRow) return [];
  const bubble = msgRow.querySelector('.bubble');
  if (!bubble) return [];
  // Only wrap text nodes — don't touch code blocks or other HTML
  const wordSpans = [];
  const treeWalker = document.createTreeWalker(bubble, NodeFilter.SHOW_TEXT);
  const textNodes = [];
  let node;
  while ((node = treeWalker.nextNode())) {
    // Skip text inside <code>, <pre>, <script>, <style>
    let parent = node.parentElement;
    let skip = false;
    while (parent && parent !== bubble) {
      if (['CODE','PRE','SCRIPT','STYLE'].includes(parent.tagName)) { skip = true; break; }
      parent = parent.parentElement;
    }
    if (!skip && node.textContent.trim().length > 0) textNodes.push(node);
  }
  textNodes.forEach(textNode => {
    const frag = document.createDocumentFragment();
    const parts = textNode.textContent.split(/(\s+)/);
    parts.forEach(part => {
      if (/\S/.test(part)) {
        const span = document.createElement('span');
        span.className = 'tts-word';
        span.textContent = part;
        wordSpans.push(span);
        frag.appendChild(span);
      } else {
        frag.appendChild(document.createTextNode(part));
      }
    });
    textNode.parentNode.replaceChild(frag, textNode);
  });
  return wordSpans;
}

let currentAudioSource = null;
let ttsAnimFrame = null;
let ttsQueueCancelled = false;
let useRecorder = false;       // true when the browser's own speech recognition does not work
let recognitionHeard = false;  // the browser's speech recognition has produced text
let recognitionWatch = null;
let voiceRecorder = null;      // { cancel() } while we record a sentence ourselves
let activeTTSWordSpans = [];
let activeTTSWordIdx = -1;
let activeTTSMsgRow = null;

function stopCurrentTTSAudio(isUserInterruption = false) {
  ttsQueueCancelled = true;
  if (isUserInterruption && activeTTSWordSpans.length > 0 && activeTTSWordIdx >= 0) {
    const spokenWords = activeTTSWordSpans.slice(0, activeTTSWordIdx + 1).map(s => s.textContent).join(' ');
    if (spokenWords.length > 0) {
      if (messages.length > 0) {
        const lastAi = messages[messages.length - 1];
        if (lastAi && lastAi.role === 'assistant') {
          lastAi.content = spokenWords + ' ... [User interrupted AI response here]';
        }
      }
      if (activeTTSMsgRow) {
        const bubble = activeTTSMsgRow.querySelector('.bubble');
        if (bubble) {
          bubble.innerHTML = formatContent(spokenWords + ' ...');
        }
      }
    }
  }

  if (currentAudioSource) {
    try { currentAudioSource.stop(); } catch (_) {}
    currentAudioSource = null;
  }
  if (ttsAnimFrame) {
    cancelAnimationFrame(ttsAnimFrame);
    ttsAnimFrame = null;
  }
  activeTTSWordSpans = [];
  activeTTSWordIdx = -1;
  activeTTSMsgRow = null;
  window.speechSynthesis?.cancel();
}

async function fetchTTSBuffer(text) {
  try {
    const res = await fetch('/api/tts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: text, live: true })
    });
    if (!res.ok) return null;
    const arrayBuffer = await res.arrayBuffer();
    if (!arrayBuffer || arrayBuffer.byteLength === 0) return null;
    return await audioCtx.decodeAudioData(arrayBuffer);
  } catch (err) {
    return null;
  }
}

/* Backup when the server sends no audio: the browser's built-in voice. Resolves true if it spoke. */
function _speakWithBrowser(text) {
  return new Promise((resolve) => {
    if (!window.speechSynthesis) { resolve(false); return; }
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = 'en-US'; utterance.rate = 1.05;
    const local = window.speechSynthesis.getVoices().find(v => v.lang.startsWith('en') && v.localService);
    if (local) utterance.voice = local;
    let spoke = false;
    // Some browsers have no voices and never report it
    const giveUp = setTimeout(() => { if (!spoke) { window.speechSynthesis.cancel(); resolve(false); } }, 4000);
    utterance.onstart = () => { spoke = true; clearTimeout(giveUp); };
    utterance.onend   = () => { clearTimeout(giveUp); resolve(true); };
    utterance.onerror = () => { clearTimeout(giveUp); resolve(spoke); };
    window.speechSynthesis.speak(utterance);
  });
}

async function _speakReply(raw, msgRow, onDone) {
  stopCurrentTTSAudio(false);
  ttsQueueCancelled = false;
  const clean = _sanitiseForTTS(raw);
  if (!clean) { onDone?.(); return; }

  // Split into sentence chunks for ultra-fast initial playback start (~200ms instead of 3500ms)
  const sentences = clean.split(/(?<=[.!?])\s+/).map(s => s.trim()).filter(s => s.length > 0);
  if (sentences.length === 0) { onDone?.(); return; }

  const wordSpans = _wrapBubbleWords(msgRow);
  activeTTSMsgRow = msgRow;
  activeTTSWordSpans = wordSpans;
  activeTTSWordIdx = 0;

  try {
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) audioCtx = new AC();
    }
    if (audioCtx && audioCtx.state === 'suspended') {
      await audioCtx.resume();
    }

    // Pre-fetch sentence 1 first for immediate start
    let nextBufferPromise = fetchTTSBuffer(sentences[0]);
    let globalWordIdx = 0;

    for (let i = 0; i < sentences.length; i++) {
      if (ttsQueueCancelled || !voiceActive) break;

      const audioBuffer = await nextBufferPromise;
      // Start fetching the NEXT sentence in parallel while current sentence plays!
      if (i + 1 < sentences.length) {
        nextBufferPromise = fetchTTSBuffer(sentences[i + 1]);
      }

      if (ttsQueueCancelled) break;
      if (!audioBuffer) {
        globalWordIdx += sentences[i].split(/\s+/).length;
        if (!(await _speakWithBrowser(sentences[i])) && !ttsQueueCancelled) {
          showNotification('Voice is not available right now. You can read the reply in the chat.', 'error');
          break;
        }
        continue;
      }

      const source = audioCtx.createBufferSource();

      // Volume Ducking: Set gain to 0.8 to optimize for speaker echo cancellation
      const gainNode = audioCtx.createGain();
      gainNode.gain.value = 0.8;
      source.buffer = audioBuffer;
      source.connect(gainNode);
      gainNode.connect(audioCtx.destination);

      currentAudioSource = source;

      const chunkWords = sentences[i].split(/\s+/).filter(w => w.length > 0).length;
      const duration = audioBuffer.duration;
      const startTime = audioCtx.currentTime;
      const startWordIdx = globalWordIdx;

      let lastIdx = -1;
      const updateHighlight = () => {
        if (!currentAudioSource || ttsQueueCancelled) return;
        const elapsed = audioCtx.currentTime - startTime;
        const progress = Math.min(1, elapsed / duration);
        const currentIdx = startWordIdx + Math.floor(progress * chunkWords);
        activeTTSWordIdx = currentIdx;
        if (currentIdx !== lastIdx && currentIdx < wordSpans.length) {
          if (lastIdx >= 0 && wordSpans[lastIdx]) wordSpans[lastIdx].classList.remove('tts-highlight');
          if (wordSpans[currentIdx]) {
            wordSpans[currentIdx].classList.add('tts-highlight');
            wordSpans[currentIdx].scrollIntoView({ block: 'nearest', behavior: 'smooth' });
          }
          lastIdx = currentIdx;
        }
        if (progress < 1) {
          ttsAnimFrame = requestAnimationFrame(updateHighlight);
        }
      };

      const sentencePromise = new Promise((resolve) => {
        source.onended = () => {
          if (lastIdx >= 0 && wordSpans[lastIdx]) wordSpans[lastIdx].classList.remove('tts-highlight');
          currentAudioSource = null;
          if (ttsAnimFrame) cancelAnimationFrame(ttsAnimFrame);
          globalWordIdx += chunkWords;
          resolve();
        };
      });

      if (chunkWords > 0) updateHighlight();
      source.start(0);

      await sentencePromise;
    }

    wordSpans.forEach(s => s.classList.remove('tts-highlight'));
    if (!ttsQueueCancelled) onDone?.();      // after an interruption we are already listening

  } catch (err) {
    console.error('Edge-TTS playback error:', err);
    wordSpans?.forEach(s => s.classList.remove('tts-highlight'));
    onDone?.();
  }
}

function stopVoiceSession() {
  clearTimeout(silenceTimer); silenceTimer = null;
  voiceActive = false;
  clearInterval(recognitionWatch);
  voiceRecorder?.cancel();
  stopCurrentTTSAudio();
  try { voiceRecog?.stop(); } catch (_) {}
  closeMicStream();
  if (audioCtx && audioCtx.state !== 'closed') {
    try { audioCtx.close(); } catch (_) {}
    audioCtx = null;
  }
  cancelAnimationFrame(animFrame);
  voiceFinalText = ''; voiceInterimText = '';
  _setVoiceState(VOICE_STATE.IDLE);
  const el = $('voiceTranscript'); if (el) el.textContent = 'Your speech will appear here…';
  animateBall(false);
}

/* ════════ CHAT HISTORY ════════ */
async function loadChatHistory() {
  if (!currentUser) return;
  const historyList = $('historyList');
  // Only the first time: later the list stays in place while it is refreshed
  if (historyList && !chatList.length) { historyList.innerHTML = ''; HerosShell.fillSkeleton(historyList, 'list'); }
  try {
    const res  = await fetch('/api/chat/history', { method: 'GET', credentials: 'include' });
    const data = await getJsonResponse(res);
    renderChatHistory(data.status === 'success' ? data.chats || [] : chatList);
  } catch (err) {
    console.error('Failed to load chat history:', err);
    renderChatHistory(chatList);
  }
}

let chatList = [];                  // the user's chats, newest first
const deletedChats = new Set();     // deleted here, though the server may not know yet

function filterChatHistory() { renderChatHistory(chatList); }

function renderChatHistory(chats) {
  chatList = chats;
  const query = ($('historySearch')?.value || '').trim().toLowerCase();
  chats = chats.filter(c => !deletedChats.has(c.chat_id) && (!query || (c.preview || '').toLowerCase().includes(query)));
  const historyList = $('historyList');
  if (!historyList) return;
  if (!currentUser) {
    historyList.innerHTML = '<div class="history-note">Guest chats are not saved. Sign in to keep your chats here.</div>'; return;
  }
  const frag = document.createDocumentFragment();
  if (query && chats.length === 0) {
    historyList.innerHTML = '<div class="history-none">No chats found</div>'; return;
  }
  if (chats.length === 0) {
    if (tempChatActive) { historyList.innerHTML = ''; return; }
    const el = document.createElement('div');
    el.className = 'history-item active';
    el.innerHTML = '<i class="fa-regular fa-message"></i><span class="history-preview">Welcome chat</span>';
    frag.appendChild(el);
    historyList.innerHTML = ''; historyList.appendChild(frag); return;
  }
  const grouped   = {};
  const today     = new Date(); today.setHours(0,0,0,0);
  const yesterday = new Date(today); yesterday.setDate(yesterday.getDate() - 1);
  chats.forEach(chat => {
    if (chat.is_pinned) { (grouped.Pinned ||= []).push(chat); return; }
    const chatDate = new Date(chat.date); chatDate.setHours(0,0,0,0);
    let dateKey;
    if      (chatDate.getTime() === today.getTime())     dateKey = 'Today';
    else if (chatDate.getTime() === yesterday.getTime()) dateKey = 'Yesterday';
    else    dateKey = chatDate.toLocaleDateString('en-US', { month:'short', day:'numeric', year:'numeric' });
    if (!grouped[dateKey]) grouped[dateKey] = [];
    grouped[dateKey].push(chat);
  });
  const dateOrder = ['Pinned', 'Today', 'Yesterday'];
  Object.keys(grouped).forEach(k => { if (!dateOrder.includes(k)) dateOrder.push(k); });
  dateOrder.forEach(dateKey => {
    if (!grouped[dateKey]) return;
    const header = document.createElement('div');
    header.className = 'history-date-header';
    header.textContent = dateKey;
    frag.appendChild(header);
    grouped[dateKey].forEach(chat => {
      const item = document.createElement('div');
      item.className = 'history-item' + (chat.session_id === currentSessionId ? ' active' : '');
      item.dataset.chatId    = chat.chat_id;
      item.dataset.sessionId = chat.session_id;
      let icon = 'fa-message';
      if      (chat.task_type === 'coding')                                   icon = 'fa-code';
      else if (chat.task_type === 'websearch')                                icon = 'fa-magnifying-glass';
      else if (chat.task_type === 'voice' || chat.task_type === 'Voice Chat') icon = 'fa-microphone';
      item.innerHTML = `
        <i class="fa-solid ${icon}"></i>
        <span class="history-preview">${escHtml(chat.preview)}</span>
        <span class="history-actions">
          <button class="history-btn${chat.is_pinned ? ' pinned' : ''}" title="${chat.is_pinned ? 'Unpin' : 'Pin'}" aria-label="${chat.is_pinned ? 'Unpin' : 'Pin'} chat" onclick="togglePinChat('${chat.chat_id}')">
            <i class="fa-solid fa-thumbtack"></i>
          </button>
          <button class="history-btn" title="Rename" aria-label="Rename chat" onclick="renameChat(this,'${chat.chat_id}')">
            <i class="fa-solid fa-pen"></i>
          </button>
          <button class="history-btn history-delete-btn" title="Delete" aria-label="Delete chat" onclick="deleteChatHistory(event,'${chat.chat_id}')">
            <i class="fa-solid fa-trash"></i>
          </button>
        </span>`;
      item.title = chat.preview || '';
      item.onclick = (e) => {
        if (e.target.closest('.history-actions, .inline-rename')) return;
        loadChatMessages(chat.session_id);
        window.HerosShell?.closeMobileSidebar();
      };
      frag.appendChild(item);
    });
  });
  historyList.innerHTML = ''; historyList.appendChild(frag);
}

async function loadChatMessages(sessionId, { push = true } = {}) {
  if (!currentUser || !sessionId) return;
  let loaded = false;
  _setEmptyState(false);
  const uncover = HerosShell.coverWithSkeleton(document.querySelector('.chat-stage'));
  try {
    const res  = await fetch(`/api/chat/history/${sessionId}`, { method: 'GET', credentials: 'include' });
    const data = await getJsonResponse(res);
    if (data.status !== 'success') {
      // A link to a chat that is gone, or is someone else's
      showNotification('That chat could not be found', 'error');
      if (_chatIdFromUrl() === String(sessionId).toLowerCase()) { newChat({ push: false }); _setChatUrl(null, true); }
      return;
    }
    loaded = true;
    if (tempChatActive) _setTempChat(false);       // this chat is a saved one
    if (push) _setChatUrl(sessionId);
    {
      messages = [];
      const md = $('messages');
      if (md) md.innerHTML = '';
      activateChatBg();
      $$('.history-item').forEach(item => item.classList.remove('active'));
      const activeItem = document.querySelector(`[data-session-id="${sessionId}"]`);
      if (activeItem) activeItem.classList.add('active');
      currentSessionId = sessionId;
      if (data.chat_info && data.chat_info.is_developer_session) {
        // Do nothing with the model, preserve the user's current selection
      } else {
        // Do nothing with the model, preserve the user's current selection
      }
      (data.messages || []).forEach(msg => { messages.push(msg); renderMessage(msg); });
    }
  } catch (err) {
    console.error('Failed to load chat messages:', err);
    showNotification('Failed to load chat', 'error');
  } finally {
    uncover();
    if (!loaded && !messages.length) _setEmptyState(true);      // back to the welcome screen
  }
}

async function _updateChat(chatId, action, body, changes) {
  try {
    const res  = await fetch(`/api/chat/history/${chatId}/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
      credentials: 'include',
      body: JSON.stringify(body)
    });
    const data = await getJsonResponse(res);
    if (data.status === 'success') Object.assign(chatList.find(c => c.chat_id === chatId) || {}, changes);
    else showNotification(data.message || 'Could not update the chat', 'error');
  } catch (err) { showNotification('Error: ' + err.message, 'error'); }
  renderChatHistory(chatList);      // also puts the old name back if it failed
}

function togglePinChat(chatId) {
  const pinned = !chatList.find(c => c.chat_id === chatId)?.is_pinned;
  _updateChat(chatId, 'pin', { pinned }, { is_pinned: pinned });
}

function renameChat(btn, chatId) {
  HerosShell.inlineRename(btn.closest('.history-item').querySelector('.history-preview'),
    title => _updateChat(chatId, 'rename', { title }, { preview: title }));
}

/* The chat leaves the list at once, but the server is only told when "Undo" is gone */
const UNDO_MS = 6000;
let pendingDelete = null;

function deleteChatHistory(event, chatId) {
  event.stopPropagation();
  _finishDelete();
  const wasOpen = chatId === currentSessionId;
  deletedChats.add(chatId);
  renderChatHistory(chatList);
  if (wasOpen) newChat();
  pendingDelete = { chatId, timer: setTimeout(_finishDelete, UNDO_MS) };
  showNotification('Chat deleted', 'success', {
    label: 'Undo',
    run: () => {
      if (pendingDelete?.chatId !== chatId) return;
      clearTimeout(pendingDelete.timer);
      pendingDelete = null;
      deletedChats.delete(chatId);
      renderChatHistory(chatList);
      if (wasOpen && !messages.length) loadChatMessages(chatId);
    }
  }, UNDO_MS - 300);
}

async function _finishDelete() {
  if (!pendingDelete) return;
  const { chatId, timer } = pendingDelete;
  pendingDelete = null;
  clearTimeout(timer);
  try {
    const res  = await fetch(`/api/chat/history/${chatId}/delete`, {
      method: 'POST',
      headers: { 'X-CSRFToken': getCsrfToken() },
      credentials: 'include',
      keepalive: true                 // still sent when the page is being closed
    });
    const data = await getJsonResponse(res);
    if (data.status !== 'success') throw new Error(data.message || 'Failed to delete chat');
  } catch (err) {
    deletedChats.delete(chatId);      // it still exists, so show it again
    renderChatHistory(chatList);
    showNotification('Error: ' + err.message, 'error');
  }
}
window.addEventListener('pagehide', _finishDelete);

/* Ctrl+K / Cmd+K: search chats */
document.addEventListener('keydown', (e) => {
  if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== 'k' || !currentUser) return;
  e.preventDefault();
  if (HerosShell.isMobile()) HerosShell.openMobileSidebar();
  else if (document.body.classList.contains('sidebar-collapsed')) HerosShell.toggleSidebar();
  $('historySearch')?.focus();
  $('historySearch')?.select();
});

/* ════════ BALL CANVAS ════════ */
function initBallCanvas() {
  ballPhase = 0; isListening = false;
  drawBall._sv = 0; drawBall._bars = new Array(120).fill(0);
  drawBall._tBars = new Array(120).fill(0); drawBall._innerR = 0;
  drawBall._waves = []; drawBall._lastSv = 0;
  animateBall(false);
}

function animateBall(listening) { isListening = listening; cancelAnimationFrame(animFrame); drawBall(); }

function hexToRgba(hex, alpha) {
  hex = hex.replace('#', '');
  if (hex.length === 3) hex = hex.split('').map(c => c + c).join('');
  const r = parseInt(hex.substring(0, 2), 16);
  const g = parseInt(hex.substring(2, 4), 16);
  const b = parseInt(hex.substring(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function hexToRgb(hex) {
  hex = hex.replace('#', '');
  if (hex.length === 3) hex = hex.split('').map(c => c + c).join('');
  return {
    r: parseInt(hex.substring(0, 2), 16),
    g: parseInt(hex.substring(2, 4), 16),
    b: parseInt(hex.substring(4, 6), 16)
  };
}

function drawBall() {
  const canvas = $(typeof activeVoiceCanvasId !== "undefined" ? activeVoiceCanvasId : "voiceCanvas"); if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const W = canvas.width, H = canvas.height, cx = W/2, cy = H/2;
  ctx.clearRect(0,0,W,H); ballPhase += 0.018;

  // Retrieve theme variables dynamically
  const styles = getComputedStyle(document.documentElement);
  const accent = styles.getPropertyValue('--accent').trim() || '#9CB080';
  const accent2 = styles.getPropertyValue('--accent2').trim() || '#607456';
  const bg = styles.getPropertyValue('--bg').trim() || '#0a0a0b';
  const isDark = document.documentElement.getAttribute('data-theme') !== 'light';

  let volume = 0;
  if (analyser && isListening && mediaStream) {
    const data = new Uint8Array(analyser.frequencyBinCount);
    analyser.getByteFrequencyData(data);
    volume = data.reduce((a,b) => a+b, 0) / data.length / 128;
  }
  drawBall._sv = drawBall._sv || 0;
  drawBall._sv += (volume - drawBall._sv) * 0.12;
  const sv = drawBall._sv;
  const BAR_COUNT = 120, OUTER_R = Math.min(W,H)*0.40, MAX_BAR_H = Math.min(W,H)*0.165;
  const targetOuterR = isListening
    ? OUTER_R + sv*5 + Math.sin(ballPhase*2.0)*(1.5+sv*3)
    : OUTER_R + Math.sin(ballPhase*0.75)*2.5;
  drawBall._innerR = drawBall._innerR || OUTER_R;
  drawBall._innerR += (targetOuterR - drawBall._innerR) * 0.10;
  const outerR = drawBall._innerR;
  drawBall._bars  = drawBall._bars  || new Array(BAR_COUNT).fill(0);
  drawBall._tBars = drawBall._tBars || new Array(BAR_COUNT).fill(0);
  if (isListening && analyser && mediaStream) {
    const fftData = new Uint8Array(analyser.frequencyBinCount);
    analyser.getByteFrequencyData(fftData);
    const binPerBar = Math.floor(fftData.length / BAR_COUNT);
    for (let i = 0; i < BAR_COUNT; i++) {
      let sum = 0;
      for (let b = 0; b < binPerBar; b++) sum += fftData[i*binPerBar+b];
      drawBall._tBars[i] = (sum/binPerBar)/255;
    }
  } else if (isListening) {
    for (let i = 0; i < BAR_COUNT; i++) {
      const t = i/BAR_COUNT;
      drawBall._tBars[i] = Math.max(0,
        Math.sin(t*Math.PI*4+ballPhase*2.1)*sv*0.50+
        Math.sin(t*Math.PI*8+ballPhase*3.4)*sv*0.30+
        Math.sin(i*0.4+ballPhase*2.8)*sv*0.35);
    }
  } else {
    for (let i = 0; i < BAR_COUNT; i++)
      drawBall._tBars[i] = Math.max(0,
        Math.sin(i*0.18+ballPhase*0.9)*0.038+Math.sin(i*0.35+ballPhase*0.5)*0.022);
  }
  const lerpSpeed = isListening ? 0.22 : 0.07;
  for (let i = 0; i < BAR_COUNT; i++)
    drawBall._bars[i] += (drawBall._tBars[i] - drawBall._bars[i]) * lerpSpeed;
  const glowA = 0.07+sv*0.11;
  const halo = ctx.createRadialGradient(cx,cy,outerR*0.55,cx,cy,outerR*1.40);
  halo.addColorStop(0,hexToRgba(accent, glowA));
  halo.addColorStop(0.45,hexToRgba(accent2, glowA*0.40));
  halo.addColorStop(1,'rgba(0,0,0,0)');
  ctx.beginPath(); ctx.arc(cx,cy,outerR*1.40,0,Math.PI*2); ctx.fillStyle=halo; ctx.fill();
  ctx.beginPath(); ctx.arc(cx,cy,outerR,0,Math.PI*2);
  ctx.strokeStyle=hexToRgba(accent, 0.20+sv*0.28); ctx.lineWidth=5; ctx.stroke();
  ctx.beginPath(); ctx.arc(cx,cy,outerR,0,Math.PI*2);
  ctx.strokeStyle=hexToRgba(accent2, 0.55+sv*0.38); ctx.lineWidth=1.5; ctx.stroke();
  const df = ctx.createRadialGradient(cx-outerR*0.22,cy-outerR*0.22,0,cx,cy,outerR);
  if (isDark) {
    df.addColorStop(0, '#2c3327');
    df.addColorStop(0.58, '#1d211a');
    df.addColorStop(1, bg);
  } else {
    df.addColorStop(0, '#fbfcf6');
    df.addColorStop(0.58, '#eaecdf');
    df.addColorStop(1, '#d5d8ca');
  }
  ctx.beginPath(); ctx.arc(cx,cy,outerR-1,0,Math.PI*2); ctx.fillStyle=df; ctx.fill();

  const cAccent2 = hexToRgb(accent2);
  const cAccent = hexToRgb(accent);
  for (let i = 0; i < BAR_COUNT; i++) {
    const angle = (i/BAR_COUNT)*Math.PI*2-Math.PI/2;
    const barH  = drawBall._bars[i]*MAX_BAR_H;
    const r1=outerR-1, r2=outerR-barH-1.5;
    const x1=cx+Math.cos(angle)*r1, y1=cy+Math.sin(angle)*r1;
    const x2=cx+Math.cos(angle)*r2, y2=cy+Math.sin(angle)*r2;
    const intensity = Math.min(1,drawBall._bars[i]*2.4);
    const r = Math.round(cAccent2.r + (cAccent.r - cAccent2.r) * intensity);
    const g = Math.round(cAccent2.g + (cAccent.g - cAccent2.g) * intensity);
    const b = Math.round(cAccent2.b + (cAccent.b - cAccent2.b) * intensity);
    const alpha = 0.30+intensity*0.70;
    ctx.beginPath(); ctx.moveTo(x1,y1); ctx.lineTo(x2,y2);
    ctx.strokeStyle=`rgba(${r},${g},${b},${alpha*0.28})`; ctx.lineWidth=4.5; ctx.lineCap='round'; ctx.stroke();
    ctx.beginPath(); ctx.moveTo(x1,y1); ctx.lineTo(x2,y2);
    ctx.strokeStyle=`rgba(${r},${g},${b},${alpha})`; ctx.lineWidth=1.6; ctx.stroke();
    if (intensity > 0.5) {
      ctx.beginPath(); ctx.arc(x2,y2,1.8,0,Math.PI*2);
      const peakR = Math.round(r + (255 - r) * 0.5);
      const peakG = Math.round(g + (255 - g) * 0.5);
      const peakB = Math.round(b + (255 - b) * 0.5);
      ctx.fillStyle=`rgba(${peakR},${peakG},${peakB},${(intensity-0.5)*2*alpha})`; ctx.fill();
    }
  }
  const innerZoneR = outerR-MAX_BAR_H-10;
  const coreA = isListening ? 0.18+sv*0.35 : 0.08;
  const core = ctx.createRadialGradient(cx,cy,0,cx,cy,innerZoneR*0.90);
  core.addColorStop(0,hexToRgba(accent, coreA)); 
  core.addColorStop(0.5,hexToRgba(accent2, coreA*0.45)); 
  core.addColorStop(1,'rgba(0,0,0,0)');
  ctx.save(); ctx.beginPath(); ctx.arc(cx,cy,innerZoneR,0,Math.PI*2); ctx.clip();
  ctx.beginPath(); ctx.arc(cx,cy,innerZoneR*0.90,0,Math.PI*2); ctx.fillStyle=core; ctx.fill(); ctx.restore();
  const sX=cx-outerR*0.26, sY=cy-outerR*0.28;
  const spec = ctx.createRadialGradient(sX,sY,0,sX,sY,outerR*0.38);
  spec.addColorStop(0,'rgba(255,255,255,0.55)'); 
  spec.addColorStop(0.28,hexToRgba(accent, 0.18)); 
  spec.addColorStop(1,'rgba(255,255,255,0)');
  ctx.save(); ctx.beginPath(); ctx.arc(cx,cy,outerR-1,0,Math.PI*2); ctx.clip();
  ctx.beginPath(); ctx.arc(sX,sY,outerR*0.38,0,Math.PI*2); ctx.fillStyle=spec; ctx.fill(); ctx.restore();
  drawBall._waves = drawBall._waves || []; drawBall._lastSv = drawBall._lastSv || 0;
  if (isListening && sv-drawBall._lastSv > 0.15 && sv > 0.30) drawBall._waves.push({ r:outerR*1.04, life:1.0 });
  drawBall._lastSv = sv;
  for (let w = drawBall._waves.length-1; w >= 0; w--) {
    const wv = drawBall._waves[w]; wv.r += 2.5; wv.life -= 0.030;
    if (wv.life <= 0) { drawBall._waves.splice(w,1); continue; }
    ctx.beginPath(); ctx.arc(cx,cy,wv.r,0,Math.PI*2);
    ctx.strokeStyle=hexToRgba(accent, wv.life*0.25); ctx.lineWidth=wv.life*5; ctx.stroke();
    ctx.beginPath(); ctx.arc(cx,cy,wv.r,0,Math.PI*2);
    ctx.strokeStyle=hexToRgba(accent2, wv.life*0.55); ctx.lineWidth=wv.life*1.2; ctx.stroke();
  }
  animFrame = requestAnimationFrame(drawBall);
}

/* ════════ INIT ════════ */
if (window.speechSynthesis) window.speechSynthesis.getVoices();
setTimeout(() => { initBallCanvas(); _syncMuteBtn(); toggleSendBtn(); }, 100);
document.addEventListener('DOMContentLoaded', checkSession);
console.log('Heros loaded.');

/* ════════ DEVELOPER MODE ════════ */
let isDeveloperMode = false;
let devConfig = { provider: 'openrouter', model: '', saveHistory: true };

// Model lists come from backend/llm_models.json (rendered into the page as #devModelsData)
const devModels = (() => {
  let data = {};
  try { data = JSON.parse(document.getElementById('devModelsData')?.textContent || '{}') || {}; } catch (_) {}
  const withCustom = (list) => [...(Array.isArray(list) ? list : []), 'custom'];
  return {
    openrouter: withCustom(data.openrouter),
    groq:       withCustom(data.groq),
    gemini:     withCustom(data.gemini),
  };
})();

function openDeveloperModal() {
  $('developerModal')?.classList.add('active');
  onDevProviderChange(); // init dropdown
}

function closeDeveloperModal() {
  $('developerModal')?.classList.remove('active');
  if (!isDeveloperMode) {
    const select = $('modelSelect');
    if (select) select.value = currentModel || 'Baymax';
  }
  window.HerosShell?.syncModelPicker();
}

function onDevProviderChange() {
  const provider = devProviderSelect.value;
  const modelSelect = devModelSelect;
  modelSelect.innerHTML = '';
  devModels[provider].forEach(m => {
    const opt = document.createElement('option');
    opt.value = m;
    opt.textContent = m === 'custom' ? 'Custom Input...' : m;
    modelSelect.appendChild(opt);
  });
  onDevModelChange();
}

function onDevModelChange() {
  const model = devModelSelect.value;
  const customInput = devCustomModelInput;
  if (model === 'custom') {
    customInput.style.display = 'block';
  } else {
    customInput.style.display = 'none';
  }
}

function startDeveloperSession() {
  const provider = $('devProviderSelect').value;
  const modelSelectVal = $('devModelSelect').value;
  const customModel = $('devCustomModelInput').value.trim();

  const finalModel = modelSelectVal === 'custom' ? customModel : modelSelectVal;
  if (!finalModel) {
    showNotification('Please enter a custom model name', 'error');
    return;
  }

  if (provider === 'groq' && !hasGroqKey) {
    showNotification('Groq API Key is required. Please set it in profile / settings / api key.', 'error');
    return;
  }
  if (provider === 'openrouter' && !hasExistingApiKeys) {
    showNotification('OpenRouter API Key is required. Please set it in profile / settings / api key.', 'error');
    return;
  }

  isDeveloperMode = true;
  devConfig = {
    provider: provider,
    model: finalModel
  };

  isFastMode = false;
  const fastBtn = $('fastModeBtn');
  if (fastBtn) { fastBtn.classList.remove('active'); fastBtn.style.display = 'none'; }
  const toggleBtn = $('devSidebarToggleBtn');
  if (toggleBtn) toggleBtn.style.display = '';

  const devSidebar = $('developerSidebar');
  if (devSidebar) devSidebar.style.display = 'none'; // Default hidden as requested

  const sideProv = $('sideDevProviderSelect');
  if (sideProv) {
    sideProv.value = provider;
    onSideDevProviderChange();
    const sideModel = $('sideDevModelSelect');
    if (modelSelectVal === 'custom') {
      sideModel.value = 'custom';
      onSideDevModelChange();
      $('sideDevCustomModelInput').value = customModel;
    } else {
      sideModel.value = finalModel;
      onSideDevModelChange();
    }
  }

  $('developerModal').classList.remove('active');
  window.HerosShell?.syncModelPicker();

  newChat();
  addSystemNote(`Started Developer Session (${provider.toUpperCase()}: ${finalModel})`);
}

function onSideDevProviderChange() {
  const provider = $('sideDevProviderSelect').value;
  const modelSelect = $('sideDevModelSelect');
  if (!modelSelect) return;
  modelSelect.innerHTML = '';
  devModels[provider].forEach(m => {
    const opt = document.createElement('option');
    opt.value = m;
    opt.textContent = m === 'custom' ? 'Custom Input...' : m;
    modelSelect.appendChild(opt);
  });
  onSideDevModelChange();
}

function onSideDevModelChange() {
  const model = $('sideDevModelSelect').value;
  const customInput = $('sideDevCustomModelInput');
  if (!customInput) return;
  if (model === 'custom') {
    customInput.style.display = 'block';
  } else {
    customInput.style.display = 'none';
  }
}

function applySidebarDevConfig() {
  const provider = $('sideDevProviderSelect').value;
  const modelSelectVal = $('sideDevModelSelect').value;
  const customModel = $('sideDevCustomModelInput').value.trim();
  const finalModel = modelSelectVal === 'custom' ? customModel : modelSelectVal;
  if (!finalModel) {
    showNotification('Please enter a custom model name', 'error');
    return;
  }

  devConfig = {
    provider: provider,
    model: finalModel
  };
  addSystemNote(`Updated Developer Config (${provider.toUpperCase()}: ${finalModel})`);
  showNotification('Developer configuration applied', 'success');
}

function toggleDevSidebar() {
  const devSidebar = $('developerSidebar');
  if (devSidebar) {
    devSidebar.style.display = devSidebar.style.display === 'none' ? 'flex' : 'none';
    $('devSidebarToggleBtn')?.classList.toggle('active', devSidebar.style.display !== 'none');
  }
}

function extractWebEvidenceTitles(raw) {
  const titles = [];
  if (!raw) return titles;
  const lines = raw.split('\n');
  for (let line of lines) {
    if (line.startsWith('Title: ')) {
      let t = line.replace('Title: ', '').trim();
      let shortT = t.split(/[-|:]/)[0].trim();
      if (shortT.length > 20) shortT = shortT.substring(0, 17) + '...';
      titles.push(shortT);
      if (titles.length >= 3) break;
    }
  }
  return titles;
}

function showWebEvidenceModal(btn) {
  let raw = btn.getAttribute('data-evidence') || '';
  // Remove provider headers
  raw = raw.replace(/===.*?===\n/g, '');
  raw = raw.replace(/Result \d+\n/g, '');

  // Create modal dynamically
  let modal = document.getElementById('webEvidenceModal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'webEvidenceModal';
    modal.className = 'modal-overlay';
    // Remove default modal-content background and use custom glassmorphism
    modal.innerHTML = `
      <div class="modal-panel wide evidence-panel">
        <div class="modal-head">
          <div>
            <div class="modal-title"><i class="fa-solid fa-globe"></i> Sources</div>
            <p>What Heros looked up for this answer.</p>
          </div>
          <button class="modal-close" onclick="document.getElementById('webEvidenceModal').classList.remove('active')" aria-label="Close"><i class="fa-solid fa-xmark"></i></button>
        </div>
        <div class="modal-body"><div id="webEvidenceBody" class="evidence-list"></div></div>
      </div>
    `;
    document.body.appendChild(modal);
    modal.addEventListener('click', (e) => {
      if (e.target === modal) modal.classList.remove('active');
    });
  }

  // Parse and format the raw content
  const results = raw.trim().split(/\n\n+/);
  let htmlContent = '';

  results.forEach(result => {
    let title = '';
    let url = '';
    let content = '';
    let contentStarted = false;

    const lines = result.split('\n');
    for (let line of lines) {
      if (!contentStarted) {
        if (line.startsWith('Title: ')) {
          title = line.substring(7);
        } else if (line.startsWith('URL: ')) {
          url = line.substring(5);
        } else if (line.startsWith('Content:')) {
          contentStarted = true;
        } else if (line.trim() !== '') {
          content += line + '\n';
        }
      } else {
        content += line + '\n';
      }
    }

    if (title || url || content) {
      const safeTitle = escHtml(title || 'Search Result');
      const safeUrl = /^https?:\/\//i.test(url.trim()) ? escHtml(url.trim()) : '';     // a found page may say "URL: javascript:…"

      // Auto-linkify URLs inside the content text too
      let safeContent = escHtml(content.trim());
      safeContent = safeContent.replace(/(https?:\/\/[^\s]+)/g, '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
      let host = '';
      try { host = url ? new URL(url).hostname.replace(/^www\./, '') : ''; } catch (_) { host = ''; }

      htmlContent += `
        <article class="evidence-item">
          <div class="evidence-top">
            <span class="evidence-favicon"><i class="fa-solid fa-globe"></i></span>
            <span class="evidence-host">${escHtml(host || 'Web result')}</span>
            ${safeUrl ? `<a class="evidence-visit" href="${safeUrl}" target="_blank" rel="noopener noreferrer"><i class="fa-solid fa-arrow-up-right-from-square"></i> Visit Source</a>` : ''}
          </div>
          <div class="evidence-title">${safeTitle}</div>
          ${safeUrl ? `<div class="evidence-url">${safeUrl}</div>` : ''}
          <div class="evidence-content">${safeContent}</div>
        </article>
      `;
    }
  });

  if (!htmlContent) {
    htmlContent = `<div class="evidence-empty">No structured evidence available.</div>`;
  }

  document.getElementById('webEvidenceBody').innerHTML = htmlContent;
  modal.classList.add('active');
}


// --- Scroll down button logic ---
document.addEventListener('DOMContentLoaded', () => {
  const messagesContainer = document.getElementById('messages');
  const scrollDownBtn = document.getElementById('scrollDownBtn');

  if (messagesContainer && scrollDownBtn) {
    messagesContainer.addEventListener('scroll', () => {
      // Show button if scrolled up more than 150px from bottom
      const distanceToBottom = messagesContainer.scrollHeight - messagesContainer.scrollTop - messagesContainer.clientHeight;
      if (distanceToBottom > 150) {
        scrollDownBtn.style.display = 'flex';
      } else {
        scrollDownBtn.style.display = 'none';
      }
    });
  }
});

window.scrollToBottom = function() {
  const messagesContainer = document.getElementById('messages');
  if (messagesContainer) {
    messagesContainer.scrollTo({
      top: messagesContainer.scrollHeight,
      behavior: 'smooth'
    });
  }
};


/* ════════════════════════════════════════════════════════════════
   v6 additions — inline voice (moved from the v5 template), voice mode,
   greeting refresh, ?model= deep links, server error surface.
   ════════════════════════════════════════════════════════════════ */

function _refreshGreeting() {
  const el = document.querySelector('.welcome-title[data-greeting]');
  if (!el) return;
  const name = (el.getAttribute('data-greeting') || '').trim();
  const h = new Date().getHours();
  const part = h < 5 ? 'Up late' : h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
  el.textContent = name ? `${part}, ${name.split(' ')[0]}` : 'What can I help with?';
}

/* Inline voice chat: moves the orb + transcript into the composer */
function toggleInlineVoiceChat() {
  const inputBox = document.querySelector('.input-box');
  if (!inputBox) return;
  const isInlineActive = inputBox.classList.toggle('inline-voice-active');

  const talkTooltip = $('talkTooltip');
  const talkText = $('talkText');
  const voiceCanvas = $('voiceCanvas');
  const voiceTranscript = $('voiceTranscript');
  const inlineCanvasWrap = $('inlineVoiceCanvasWrap');
  const inlineTranscriptWrap = $('inlineVoiceTranscriptWrap');
  const origCanvasContainer = document.querySelector('.ball-container');
  const voiceStatus = $('voiceStatus');

  if (isInlineActive) {
    $('voiceOverlay')?.classList.remove('active');
    if (talkTooltip) talkTooltip.innerText = 'Say Bye to';
    if (talkText) talkText.innerHTML = '<i class="fa-solid fa-xmark"></i> Close';
    if (voiceCanvas && inlineCanvasWrap) inlineCanvasWrap.appendChild(voiceCanvas);
    if (voiceTranscript && inlineTranscriptWrap) {
      inlineTranscriptWrap.appendChild(voiceTranscript);
      voiceTranscript.classList.add('inline-mode');
    }
    initBallCanvas();
    if (typeof voiceActive !== 'undefined' && !voiceActive) toggleVoiceSession();
  } else {
    if (talkTooltip) talkTooltip.innerText = 'Say Hello to';
    if (talkText) talkText.innerHTML = '<i class="fa-solid fa-microphone-lines"></i> Talk';
    if (voiceCanvas && origCanvasContainer) origCanvasContainer.appendChild(voiceCanvas);
    if (voiceTranscript && voiceStatus && voiceStatus.parentNode) {
      voiceStatus.parentNode.insertBefore(voiceTranscript, voiceStatus);
      voiceTranscript.classList.remove('inline-mode');
    }
    if (typeof voiceActive !== 'undefined' && voiceActive) stopVoiceSession();
  }
}

/* Full-screen voice mode (the v5 "Speak with Heros" overlay) */
function openVoiceMode() {
  if (document.querySelector('.input-box.inline-voice-active')) toggleInlineVoiceChat();
  openVoiceModal();
}

document.addEventListener('DOMContentLoaded', () => {
  _refreshGreeting();
  const authAction = new URLSearchParams(window.location.search).get('action');
  if (authAction === 'signup' || authAction === 'login') {
    showAuthScreen();
    switchAuthTab(authAction);
    window.history.replaceState({}, document.title, location.pathname);
  }
  const errEl = $('serverError');
  if (errEl && errEl.dataset.error) {
    showNotification(errEl.dataset.error, 'error');
    showAuthScreen();
  }
  const talk = $('talkTooltipContainer');
  talk?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleInlineVoiceChat(); }
  });
  $('authScreen')?.addEventListener('click', (e) => { if (e.target.id === 'authScreen') hideAuthScreen(); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closePlusMenu();
      document.querySelectorAll('#personalizationModal.active, #webEvidenceModal.active').forEach(m => m.classList.remove('active'));
      if ($('developerModal')?.classList.contains('active')) closeDeveloperModal();
    }
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && (e.key === 'o' || e.key === 'O')) { e.preventDefault(); newChat(); }
  });
});

/* ?model=Baymax|Halo deep links (used by the landing page "Try" buttons) */
(function () {
  const wanted = new URLSearchParams(window.location.search).get('model');
  if (!wanted) return;
  const apply = () => {
    const select = $('modelSelect');
    const opt = select && Array.from(select.options).find(o => o.value.toLowerCase() === wanted.toLowerCase());
    if (opt && !opt.disabled && select.value !== opt.value) {
      select.value = opt.value;
      onModelChange();
    }
  };
  document.addEventListener('DOMContentLoaded', () => setTimeout(apply, 900));
})();
