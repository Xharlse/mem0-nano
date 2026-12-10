// Lineage viewer (migrated from the old inline /graph page).
(function () {
  'use strict';
  var UI = window.Mem0UI;
  function $(id) { return document.getElementById(id); }
  var midEl = $('mid'), statusEl = $('status'), chainEl = $('chain');
  var copyBtn = $('copy'), mapLink = $('map-link');
  var currentId = null;

  function showStatus(msg, isError) {
    statusEl.textContent = msg || '';
    statusEl.classList.toggle('error', !!isError);
    if (msg) statusEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  function ensureToken() {
    if (UI.getToken()) return true;
    showStatus('Missing token: use the Token button in the header (on the server, MEM0_API_KEY is in the .env file) and try again.', true);
    return false;
  }
  function setCurrent(id) {
    currentId = id || null;
    copyBtn.disabled = !currentId;
    if (currentId) {
      mapLink.hidden = false;
      mapLink.href = '/ui/map?focus=' + encodeURIComponent(currentId);
    } else {
      mapLink.hidden = true;
    }
  }
  function render(result) {
    chainEl.textContent = '';
    if (result.truncated) {
      var w = document.createElement('div');
      w.className = 'warn';
      w.textContent = 'Truncated chain: ' + ((result.warnings || []).join('; ') || 'limit reached');
      chainEl.appendChild(w);
    }
    (result.chain || []).forEach(function (n, i) {
      if (i > 0) {
        var a = document.createElement('div');
        a.className = 'arrow';
        a.textContent = '↑';
        chainEl.appendChild(a);
      }
      var d = document.createElement('div');
      d.className = 'node ' + (n.status || '');
      var h = document.createElement('div');
      h.className = 'head';
      var chip = document.createElement('span');
      chip.className = 'chip ' + (n.status || '');
      chip.textContent = n.status || '?';
      var rev = document.createElement('span');
      rev.textContent = 'rev ' + n.rev;
      var dates = document.createElement('span');
      dates.textContent = (n.valid_from || '?') + ' → ' + (n.valid_until || '∞');
      h.append(chip, rev, dates);
      var t = document.createElement('div');
      t.className = 'text';
      t.textContent = n.memory || '';
      var m = document.createElement('div');
      m.className = 'meta';
      m.textContent = n.id + (n.supersedes ? ' · supersede ' + n.supersedes : '') + (n.superseded_by ? ' · superseded_by ' + n.superseded_by : '');
      d.append(h, t, m);
      chainEl.appendChild(d);
    });
    statusEl.textContent = 'Chain of ' + (result.chain || []).length + ' revision(s). Active: ' + (result.current_id || 'none');
    statusEl.classList.remove('error');
  }
  async function loadLineage(id) {
    if (!id) { showStatus('Enter a memory ID or click "Load the most recent active memory".', true); return; }
    if (!ensureToken()) return;
    if (document.activeElement) document.activeElement.blur();
    showStatus('Loading…');
    chainEl.textContent = '';
    setCurrent(id);
    try {
      var data = await UI.fetchJson('/memories/' + encodeURIComponent(id) + '/lineage');
      render((data.result || {}));
      setCurrent(id);
      chainEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (e) {
      showStatus('Error: ' + e.message + (e.status === 401 ? ' — check the token (Token button).' : ''), true);
    }
  }
  $('load').addEventListener('click', function () { loadLineage(midEl.value.trim()); });
  midEl.addEventListener('keydown', function (e) { if (e.key === 'Enter') loadLineage(midEl.value.trim()); });
  copyBtn.addEventListener('click', async function () {
    if (!currentId) return;
    try {
      await navigator.clipboard.writeText(currentId);
      showStatus('ID copied: ' + currentId);
    } catch (e) {
      showStatus('Could not copy automatically. ID: ' + currentId);
    }
  });
  $('latest').addEventListener('click', async function () {
    if (!ensureToken()) return;
    if (document.activeElement) document.activeElement.blur();
    showStatus('Fetching recent memories for the user…');
    try {
      var data = await UI.fetchJson('/memories?user_id=' + encodeURIComponent(UI.getUser()) + '&limit=10');
      var rows = (data.result && data.result.results) || [];
      if (!rows.length) { showStatus('No memories for that user.', true); return; }
      showStatus('Tap a memory to view its chain:');
      statusEl.classList.remove('error');
      chainEl.textContent = '';
      rows.forEach(function (m) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'pick';
        var meta = m.metadata || {};
        var snippet = (m.memory || '').replace(/\s+/g, ' ').slice(0, 110);
        b.textContent = (meta.status ? meta.status + ' · ' : '') + snippet;
        b.addEventListener('click', function () { midEl.value = m.id; loadLineage(m.id); });
        chainEl.appendChild(b);
      });
      chainEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (e) {
      showStatus('Error: ' + e.message + (e.status === 401 ? ' — check the token (Token button).' : ''), true);
    }
  });
  var params = new URLSearchParams(location.search);
  var startId = params.get('id') || params.get('memory_id');
  if (startId) { midEl.value = startId; loadLineage(startId); }
})();
