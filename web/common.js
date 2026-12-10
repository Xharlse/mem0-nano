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
  function getUser() {
    try { return (localStorage.getItem('mem0_user') || '').trim() || 'xharlse'; }
    catch (e) { return 'xharlse'; }
  }
  function setUser(u) {
    try { localStorage.setItem('mem0_user', u || 'xharlse'); } catch (e) {}
    document.querySelectorAll('[data-user-input]').forEach(function (el) { if (el.value !== (u || '')) el.value = u || 'xharlse'; });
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
      el.addEventListener('change', function () { setUser(el.value.trim() || 'xharlse'); });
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
    fetch('/health').then(function (r) { return r.json(); }).then(function (d) {
      var dot = document.getElementById('health-dot');
      var text = document.getElementById('health-text');
      dot.classList.add('ok');
      text.textContent = 'API ok' + (d && d.auth_enabled ? ' · auth' : '');
    }).catch(function () {
      var dot = document.getElementById('health-dot');
      var text = document.getElementById('health-text');
      dot.classList.add('bad');
      text.textContent = 'no connection';
    });
  }
  window.Mem0UI = {
    getToken: getToken, embeddedToken: embeddedToken, manualToken: manualToken,
    getUser: getUser, setUser: setUser,
    headers: headers, fetchJson: fetchJson, fmtDate: fmtDate, fmtDay: fmtDay,
    projectColor: projectColor, initShell: initShell
  };
  document.addEventListener('DOMContentLoaded', initShell);
})();
