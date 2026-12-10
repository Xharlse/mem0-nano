// Shared helpers for mem0-nano UI. Token precedence: the server-embedded
// token wins; a manually pasted token is only a fallback (see getToken).
(function () {
  'use strict';
  // Single-user private deployment: the server-embedded token is the source
  // of truth and always wins. A manually pasted token (localStorage) is only
  // a fallback for setups where the server embeds none — otherwise a stale
  // token saved by an older page would silently override the current one
  // and every request would 401.
  function embeddedToken() {
    return (window.__MEM0_TOKEN__ || '').trim();
  }
  function manualToken() {
    try { return (localStorage.getItem('mem0_token') || '').trim(); }
    catch (e) { return ''; }
  }
  function getToken() {
    return embeddedToken() || manualToken() || '';
  }
  function defaultUser() {
    var u = (window.__MEM0_DEFAULT_USER__ || '').trim();
    return u || 'me';
  }
  function getUser() {
    try { return (localStorage.getItem('mem0_user') || '').trim() || defaultUser(); }
    catch (e) { return defaultUser(); }
  }
  function setUser(u) {
    var fallback = defaultUser();
    try { localStorage.setItem('mem0_user', u || fallback); } catch (e) {}
    document.querySelectorAll('[data-user-input]').forEach(function (el) { if (el.value !== (u || '')) el.value = u || fallback; });
  }
  function headers(extra) {
    var h = Object.assign({}, extra || {});
    var t = getToken();
    if (t) h.Authorization = 'Bearer ' + t;
    return h;
  }
  async function doFetch(path, opts) {
    var r = await fetch(path, Object.assign({}, opts, { headers: headers(opts.headers) }));
    var txt = await r.text();
    var data;
    try { data = JSON.parse(txt); } catch (e) { data = { detail: txt }; }
    if (!r.ok) {
      var msg = (data && data.detail) || txt || ('HTTP ' + r.status);
      if (typeof msg !== 'string') { try { msg = JSON.stringify(msg); } catch (e) { msg = 'HTTP ' + r.status; } }
      var err = new Error(r.status + ': ' + msg);
      err.status = r.status;
      throw err;
    }
    return data;
  }
  async function fetchJson(path, opts) {
    opts = opts || {};
    try {
      return await doFetch(path, opts);
    } catch (e) {
      // Self-heal a stale manually-saved token: drop it and retry once with
      // the embedded token instead of leaving the UI stuck on a 401.
      if (e && e.status === 401 && manualToken() && manualToken() !== embeddedToken()) {
        try { localStorage.removeItem('mem0_token'); } catch (err) {}
        return await doFetch(path, opts);
      }
      throw e;
    }
  }
  function fmtDate(s) {
    if (!s) return '?';
    var d = new Date(s);
    if (isNaN(d.getTime())) return String(s);
    return d.toLocaleString();
  }
  function fmtDay(s) {
    if (!s) return '?';
    var d = new Date(s);
    if (isNaN(d.getTime())) return String(s);
    return d.toLocaleDateString();
  }
  function projectColor(p) {
    var PALETTE = ['#e8ecf4', '#f0c674', '#82aaff', '#c792ea', '#7fd18b', '#f28b82', '#7dd3fc', '#e5a0a0'];
    if (!p) return '#8a8f98';
    var h = 0;
    for (var i = 0; i < p.length; i++) h = (h * 31 + p.charCodeAt(i)) >>> 0;
    return PALETTE[h % PALETTE.length];
  }
  function initShell() {
    var path = location.pathname.replace(/\/$/, '') || '/ui';
    document.querySelectorAll('[data-nav]').forEach(function (a) {
      var nav = a.getAttribute('data-nav');
      var active = nav === path || (nav === '/ui' && path === '/ui');
      a.classList.toggle('active', active);
      if (active) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
    document.querySelectorAll('[data-user-input]').forEach(function (el) {
      el.value = getUser();
      el.addEventListener('change', function () { setUser(el.value.trim() || defaultUser()); });
    });
    var dlg = document.getElementById('token-dialog');
    var input = document.getElementById('token-input');
    document.getElementById('token-btn').addEventListener('click', function () {
      try { input.value = ((localStorage.getItem('mem0_token') || '').trim() || ''); } catch (e) { input.value = ''; }
      if (dlg.showModal) dlg.showModal(); else dlg.setAttribute('open', '');
      input.focus();
    });
    document.getElementById('token-form').addEventListener('submit', function (e) {
      e.preventDefault();
      try {
        var v = input.value.trim();
        if (v) { localStorage.setItem('mem0_token', v); } else { localStorage.removeItem('mem0_token'); }
      } catch (err) {}
      if (dlg.close) dlg.close(); else dlg.removeAttribute('open');
    });
    document.getElementById('token-clear').addEventListener('click', function () {
      try { localStorage.removeItem('mem0_token'); } catch (e) {}
      input.value = '';
      if (dlg.close) dlg.close(); else dlg.removeAttribute('open');
    });
    document.getElementById('token-cancel').addEventListener('click', function () {
      if (dlg.close) dlg.close(); else dlg.removeAttribute('open');
    });
    setupBootstrap();
    fetch('/health').then(function (r) { return r.json(); }).then(function (d) {
      var dot = document.getElementById('health-dot');
      var text = document.getElementById('health-text');
      dot.classList.add('ok');
      text.textContent = 'API ok' + (d && d.auth_enabled ? ' · auth' : '');
      if (d && !d.auth_enabled) checkBootstrap();
    }).catch(function () {
      var dot = document.getElementById('health-dot');
      var text = document.getElementById('health-text');
      dot.classList.add('bad');
      text.textContent = 'no connection';
    });
  }
  // First-run bootstrap: only offered when the server says the instance is
  // empty, local-only standalone and tokenless (see GET /bootstrap/status).
  function setupBootstrap() {
    var btn = document.getElementById('bootstrap-btn');
    var copyBtn = document.getElementById('bootstrap-copy');
    var reloadBtn = document.getElementById('bootstrap-reload');
    if (!btn || btn.dataset.wired) return;
    btn.dataset.wired = '1';
    btn.addEventListener('click', async function () {
      var status = document.getElementById('bootstrap-status');
      btn.disabled = true;
      if (status) status.textContent = 'Generating token…';
      try {
        var r = await fetch('/bootstrap/token', { method: 'POST' });
        var data = await r.json().catch(function () { return {}; });
        if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status));
        var input = document.getElementById('bootstrap-token');
        if (input) input.value = data.token || '';
        var result = document.getElementById('bootstrap-result');
        if (result) result.hidden = false;
        if (status) status.textContent = 'Token created. Save it, then reload the UI.';
        btn.hidden = true;
      } catch (e) {
        if (status) status.textContent = 'Error: ' + e.message;
        btn.disabled = false;
      }
    });
    if (copyBtn) copyBtn.addEventListener('click', async function () {
      var input = document.getElementById('bootstrap-token');
      if (!input) return;
      try { await navigator.clipboard.writeText(input.value); }
      catch (e) { input.select(); document.execCommand('copy'); }
    });
    if (reloadBtn) reloadBtn.addEventListener('click', function () { location.reload(); });
  }
  async function checkBootstrap() {
    try {
      var r = await fetch('/bootstrap/status');
      if (!r.ok) return;
      var d = await r.json();
      if (d && d.available) {
        var banner = document.getElementById('bootstrap-banner');
        if (banner) banner.hidden = false;
      }
    } catch (e) { /* health already reports the failure */ }
  }
  window.Mem0UI = {
    getToken: getToken, embeddedToken: embeddedToken, manualToken: manualToken,
    getUser: getUser, setUser: setUser, defaultUser: defaultUser,
    headers: headers, fetchJson: fetchJson, fmtDate: fmtDate, fmtDay: fmtDay,
    projectColor: projectColor, initShell: initShell, checkBootstrap: checkBootstrap
  };
  document.addEventListener('DOMContentLoaded', initShell);
})();
