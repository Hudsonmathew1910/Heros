/* ══════════════════════════════════════════════════════════════
   Heros Shell — theme, sidebar, menus, model picker, greetings.
   Shared by every page. Exposes window.HerosTheme / window.HerosShell.
   ══════════════════════════════════════════════════════════════ */
(function () {
  'use strict';

  /* ── Theme ───────────────────────────────────────────────── */
  var THEME_KEY = 'hero-theme';
  function storedTheme() { try { return localStorage.getItem(THEME_KEY); } catch (e) { return null; } }
  function systemTheme() {
    return window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  var HerosTheme = {
    get: function () { return document.documentElement.getAttribute('data-theme') || storedTheme() || systemTheme(); },
    set: function (theme) {
      document.documentElement.setAttribute('data-theme', theme);
      try { localStorage.setItem(THEME_KEY, theme); } catch (e) {}
      document.dispatchEvent(new CustomEvent('heros:theme', { detail: theme }));
    },
    toggle: function () { HerosTheme.set(HerosTheme.get() === 'dark' ? 'light' : 'dark'); },
    initial: function () { return storedTheme() || systemTheme(); }
  };
  if (!document.documentElement.getAttribute('data-theme')) {
    document.documentElement.setAttribute('data-theme', HerosTheme.initial());
  }
  window.HerosTheme = HerosTheme;

  /* ── Sidebar (desktop: collapse to rail · mobile: drawer) ── */
  var COLLAPSE_KEY = 'hero-sidebar-collapsed';
  function isMobile() { return window.matchMedia('(max-width: 900px)').matches; }

  function applyCollapsedState() {
    var collapsed = false;
    try { collapsed = localStorage.getItem(COLLAPSE_KEY) === '1'; } catch (e) {}
    document.body.classList.toggle('sidebar-collapsed', !isMobile() && collapsed);
  }

  function setMobileOpen(open) {
    var sb = document.getElementById('sidebar');
    var bd = document.getElementById('sidebarBackdrop');
    if (sb) sb.classList.toggle('open', open);
    if (bd) bd.classList.toggle('visible', open);
    document.body.classList.toggle('sidebar-open', open);
  }

  function toggleSidebar() {
    if (isMobile()) {
      var sb = document.getElementById('sidebar');
      setMobileOpen(!(sb && sb.classList.contains('open')));
      return;
    }
    var collapsed = !document.body.classList.contains('sidebar-collapsed');
    document.body.classList.toggle('sidebar-collapsed', collapsed);
    try { localStorage.setItem(COLLAPSE_KEY, collapsed ? '1' : '0'); } catch (e) {}
  }

  /* ── Generic menus: [data-menu="menuId"] toggles #menuId.open ── */
  function closeMenus(except) {
    document.querySelectorAll('.menu.open[data-autoclose]').forEach(function (m) {
      if (m !== except) m.classList.remove('open');
    });
    document.querySelectorAll('[data-menu][aria-expanded="true"]').forEach(function (t) {
      if (!except || t.getAttribute('data-menu') !== except.id) t.setAttribute('aria-expanded', 'false');
    });
  }

  document.addEventListener('click', function (e) {
    var trigger = e.target.closest('[data-menu]');
    if (trigger) {
      var menu = document.getElementById(trigger.getAttribute('data-menu'));
      if (menu) {
        e.preventDefault();
        var willOpen = !menu.classList.contains('open');
        closeMenus(menu);
        if (willOpen && typeof menu._heroBeforeOpen === 'function') menu._heroBeforeOpen();
        menu.classList.toggle('open', willOpen);
        trigger.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
        return;
      }
    }
    var insideMenu = e.target.closest('.menu[data-autoclose]');
    if (insideMenu && !e.target.closest('[data-menu-close]')) {
      if (!e.target.closest('.menu-item, .menu-link, .mp-option')) return;
    }
    closeMenus(null);
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      closeMenus(null);
      if (isMobile()) setMobileOpen(false);
    }
  });

  /* ── Model picker (drives the hidden #modelSelect) ─────────── */
  var MODEL_META = {
    Baymax: { icon: 'heros-face', desc: 'Our smartest assistant · web search, files & code' },
    Halo: { icon: 'fa-solid fa-circle-nodes', desc: 'Fast everyday assistant · quick answers' },
    'Halo v2.2': { icon: 'fa-solid fa-circle-nodes', desc: 'New version of the Halo assistant' },
    ZORVIN: { icon: 'fa-solid fa-desktop', desc: 'Offline desktop assistant · in development' },
    Developer: { icon: 'fa-solid fa-code', desc: 'Bring your own provider & key' }
  };

  function syncModelPicker() {
    var select = document.getElementById('modelSelect');
    var label = document.getElementById('modelPickerName');
    if (!select || !label) return;
    var opt = select.options[select.selectedIndex];
    label.textContent = opt ? opt.text : 'Heros';
  }

  function renderModelMenu() {
    var select = document.getElementById('modelSelect');
    var menu = document.getElementById('modelMenu');
    if (!select || !menu) return;
    var html = '<div class="menu-label">Assistants</div>';
    Array.prototype.forEach.call(select.options, function (opt) {
      var meta = MODEL_META[opt.value] || { icon: 'fa-solid fa-microchip', desc: '' };
      var selected = opt.value === select.value;
      html += '<button type="button" class="mp-option' + (selected ? ' selected' : '') + '"' +
        (opt.disabled ? ' disabled title="Sign in to use this assistant"' : '') +
        ' data-value="' + opt.value + '">' +
        '<span class="mp-icon' + (meta.icon === 'heros-face' ? ' mp-face' : '') + '">' + (meta.icon === 'heros-face' ? '<img class="face-icon" src="/static/images/heros-face.png" alt="">' : '<i class="' + meta.icon + '"></i>') + '</span>' +
        '<span class="mp-text"><span class="mp-title">' + opt.text +
        (opt.disabled ? ' <span class="badge">Sign in</span>' : '') + '</span>' +
        '<span class="mp-desc">' + meta.desc + '</span></span>' +
        '<i class="fa-solid fa-check mp-check"></i></button>';
    });
    menu.innerHTML = html;
  }

  function initModelPicker() {
    var select = document.getElementById('modelSelect');
    var menu = document.getElementById('modelMenu');
    if (!select || !menu) return;
    menu._heroBeforeOpen = renderModelMenu;
    menu.addEventListener('click', function (e) {
      var btn = e.target.closest('.mp-option');
      if (!btn || btn.disabled) return;
      var value = btn.getAttribute('data-value');
      if (!value) return; /* e.g. the Zeno download link */
      if (select.value !== value) {
        select.value = value;
        select.dispatchEvent(new Event('change', { bubbles: true }));
      }
      syncModelPicker();
    });
    select.addEventListener('change', function () { setTimeout(syncModelPicker, 0); });
    syncModelPicker();
  }

  /* ── Time-aware greeting: [data-greeting] ──────────────────── */
  function initGreeting() {
    document.querySelectorAll('[data-greeting]').forEach(function (el) {
      var h = new Date().getHours();
      var part = h < 5 ? 'Up late' : h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
      var name = (el.getAttribute('data-greeting') || '').trim();
      el.textContent = name ? part + ', ' + name.split(' ')[0] : part;
    });
  }

  /* ── Auto theme-toggle buttons: [data-theme-toggle] ───────── */
  function initThemeButtons() {
    document.querySelectorAll('[data-theme-toggle]').forEach(function (btn) {
      if (btn.getAttribute('onclick')) return;
      btn.addEventListener('click', function () { HerosTheme.toggle(); });
    });
  }

  /* ── Rename in place: Enter or click away saves, Esc cancels ── */
  function inlineRename(el, onSave) {
    if (!el || el.querySelector('input')) return;
    var old = el.textContent, done = false;
    var input = document.createElement('input');
    input.className = 'inline-rename';
    input.maxLength = 200;
    input.value = old;
    input.setAttribute('aria-label', 'New name');
    el.textContent = '';
    el.appendChild(input);
    function finish(save) {
      if (done) return;
      done = true;
      var name = input.value.trim().replace(/\s+/g, ' ');
      var changed = save && name && name !== old;
      el.textContent = changed ? name : old;
      if (changed) onSave(name);
    }
    input.addEventListener('click', function (e) { e.stopPropagation(); });
    input.addEventListener('keydown', function (e) {
      e.stopPropagation();
      if (e.key === 'Enter' && !e.isComposing) finish(true);
      else if (e.key === 'Escape') finish(false);
    });
    input.addEventListener('blur', function () { finish(true); });
    input.focus();
    input.select();
  }

  /* ── Skeletons: grey boxes until the content is there ──────── */
  function bar(width, cls) { return '<span class="sk' + (cls ? ' ' + cls : '') + '"' + (width ? ' style="width:' + width + '%"' : '') + '></span>'; }
  function repeat(widths, make) { return widths.map(make).join(''); }

  /* kind: list | cards | user | chart | chat | table (needs the number of columns) */
  function skeleton(kind, columns) {
    if (kind === 'table') {
      return repeat([70, 50, 60], function (w) {
        return '<tr aria-hidden="true">' + new Array((columns || 1) + 1).join('<td>' + bar(w) + '</td>') + '</tr>';
      });
    }
    var html = '';
    if (kind === 'list') html = repeat([78, 56, 68, 44, 62], function (w) { return '<div class="sk-row">' + bar(w) + '</div>'; });
    if (kind === 'user') html = '<div class="sk-row">' + bar(0, 'sk-circle') + '<div class="sk-lines">' + bar(50) + bar(80) + '</div></div>';
    if (kind === 'cards') html = repeat([34, 26, 40], function (w) { return '<div class="sk-row sk-card">' + bar(0, 'sk-box') + '<div class="sk-lines">' + bar(w) + bar(w * 2) + '</div></div>'; });
    if (kind === 'chart') html = '<div class="sk-chart">' + repeat([35, 60, 45, 80, 55, 70, 40, 90, 65, 50, 75, 30], function (h) { return '<span class="sk" style="height:' + h + '%"></span>'; }) + '</div>';
    if (kind === 'chat') html = '<div class="sk-chat">' + repeat([88, 72], function (w) { return bar(0, 'sk-ask') + '<div class="sk-lines">' + bar(w) + bar(95) + bar(w - 30) + '</div>'; }) + '</div>';
    return '<div aria-hidden="true">' + html + '</div>';
  }

  /* Fills a box that is still empty. A box that already shows something is left alone. */
  function fillSkeleton(el, kind) {
    if (!el || el.children.length) return;
    var table = el.closest('table');
    el.innerHTML = skeleton(kind, table ? table.querySelectorAll('thead th').length : 0);
    if (kind === 'chart') el.firstChild.style.cssText = 'width:100%;height:100%';
  }

  /* The load is over: a skeleton that nothing replaced turns into this text */
  function settleSkeleton(el, text) {
    if (!el || !el.querySelector('.sk')) return;
    el.innerHTML = el.tagName === 'TBODY' ? '<tr><td colspan="20" class="empty-cell"></td></tr>' : '<div></div>';
    (el.querySelector('td') || el.firstChild).textContent = text;
  }

  /* Lays a chat skeleton over el. Returns the function that takes it away. */
  function coverWithSkeleton(el) {
    var main = document.getElementById('main');
    if (!el || !main) return function () {};
    var box = el.getBoundingClientRect(), around = main.getBoundingClientRect();
    var cover = document.createElement('div');
    cover.className = 'sk-cover' + (main.querySelector('.sk-cover') ? ' now' : '');
    cover.style.top = (box.top - around.top) + 'px';
    cover.style.bottom = (around.bottom - box.bottom) + 'px';
    cover.innerHTML = skeleton('chat');
    main.appendChild(cover);
    return function () { cover.remove(); };
  }

  document.querySelectorAll('[data-skeleton]').forEach(function (el) { fillSkeleton(el, el.getAttribute('data-skeleton')); });

  /* ── Show/hide button for password and key fields ──────────── */
  document.querySelectorAll('input.key-input, .auth-input[type="password"], .ins-apikey-input').forEach(function (input) {
    var what = input.type === 'password' ? 'password' : 'key', password = what === 'password';
    var wrap = document.createElement('span'), btn = document.createElement('button');
    wrap.className = 'eye-wrap';
    btn.type = 'button';
    btn.className = 'eye-btn';
    function show(on) {
      if (password) input.type = on ? 'text' : 'password';
      else input.classList.toggle('key-shown', on);
      btn.innerHTML = '<i class="fa-regular fa-eye' + (on ? '-slash' : '') + '"></i>';
      btn.setAttribute('aria-label', (on ? 'Hide ' : 'Show ') + what);
      btn.setAttribute('aria-pressed', on);
    }
    btn.addEventListener('click', function () { show(btn.getAttribute('aria-pressed') !== 'true'); });
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    wrap.appendChild(btn);
    show(false);
  });

  window.HerosShell = {
    fillSkeleton: fillSkeleton,
    settleSkeleton: settleSkeleton,
    coverWithSkeleton: coverWithSkeleton,
    inlineRename: inlineRename,
    toggleSidebar: toggleSidebar,
    closeMobileSidebar: function () { if (isMobile()) setMobileOpen(false); },
    openMobileSidebar: function () { if (isMobile()) setMobileOpen(true); },
    isMobile: isMobile,
    closeMenus: function () { closeMenus(null); },
    syncModelPicker: syncModelPicker,
    renderModelMenu: renderModelMenu
  };

  function init() {
    applyCollapsedState();
    initModelPicker();
    initGreeting();
    initThemeButtons();
    document.body.classList.add('shell-ready');
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();

  var lastMobile = null;
  window.addEventListener('resize', function () {
    var m = isMobile();
    if (m !== lastMobile) {
      lastMobile = m;
      if (!m) setMobileOpen(false);
      applyCollapsedState();
    }
  });
})();
