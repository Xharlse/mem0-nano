(function () {
  'use strict';
  var UI = window.Mem0UI;
  var PAGE = 25;
  var offset = 0;
  var lastCount = 0;
  var statusEl = document.getElementById('status');
  var resultsEl = document.getElementById('results');
  var uiEdit = false;        // server flag (GET /config -> ui_edit)
  var editingEnabled = false; // per-session toggle, only true if uiEdit
  var currentCorrection = null;
  function $(id) { return document.getElementById(id); }
  function showStatus(msg, isError) {
    statusEl.textContent = msg || '';
    statusEl.classList.toggle('error', !!isError);
  }
  function val(id) { var e = $(id); return e ? e.value.trim() : ''; }
  function renderRows(rows, semantic) {
    resultsEl.textContent = '';
    if (!rows.length) {
      var d = document.createElement('div');
      d.className = 'muted';
      d.textContent = 'No results for these filters.';
      resultsEl.appendChild(d);
      return;
    }
    rows.forEach(function (m) {
      var meta = m.metadata || {};
      var status = meta.status || 'active';
      var card = document.createElement('div');
      card.className = 'mem-card';
      var head = document.createElement('div');
      head.className = 'head';
      var chip = document.createElement('span');
      chip.className = 'chip ' + status;
      chip.textContent = status;
      head.appendChild(chip);
      if (semantic && typeof m.score === 'number') {
        var sc = document.createElement('span');
        sc.textContent = 'score ' + Number(m.score).toFixed(3);
        head.appendChild(sc);
      }
      var t = document.createElement('div');
      t.className = 'text';
      t.textContent = m.memory || '';
      var metaLine = document.createElement('div');
      metaLine.className = 'meta';
      var agent = m.agent_id || meta.agent || '?';
      var rev = meta.rev ? ('rev ' + meta.rev) : '';
      var date = UI.fmtDate(m.updated_at || m.created_at);
      metaLine.textContent = [meta.project || '(no project)', meta.host || '?', agent, rev, date].filter(Boolean).join(' · ') + ' · ' + m.id;
      var tags = (typeof meta.tags === 'string' ? meta.tags.split(',') : (Array.isArray(meta.tags) ? meta.tags : []))
        .map(function (x) { return String(x).trim(); }).filter(Boolean);
      card.append(head, t, metaLine);
      if (tags.length) {
        var tagRow = document.createElement('div');
        tags.forEach(function (tg) {
          var s = document.createElement('span'); s.className = 'tag'; s.textContent = tg; tagRow.appendChild(s);
        });
        card.appendChild(tagRow);
      }
      var link = document.createElement('a');
      link.href = '/ui/graph?id=' + encodeURIComponent(m.id);
      link.textContent = 'Chain (lineage)';
      link.style.display = 'inline-block';
      link.style.marginTop = '8px';
      card.appendChild(link);
      if (editingEnabled && uiEdit && status !== 'superseded') {
        var fixBtn = document.createElement('button');
        fixBtn.type = 'button';
        fixBtn.className = 'btn';
        fixBtn.textContent = 'Corregir…';
        fixBtn.style.marginLeft = '8px';
        fixBtn.style.marginTop = '8px';
        fixBtn.addEventListener('click', function () { openCorrection(m); });
        card.appendChild(fixBtn);
      }
      resultsEl.appendChild(card);
    });
  }
  function openCorrection(m) {
    var meta = m.metadata || {};
    var rev = parseInt(meta.rev, 10) || 1;
    currentCorrection = { id: m.id, rev: rev };
    var textEl = $('correction-text'), noteEl = $('correction-note');
    var warnEl = $('correction-warning'), errEl = $('correction-error');
    if (textEl) textEl.value = m.memory || '';
    if (noteEl) noteEl.value = '';
    if (errEl) errEl.textContent = '';
    if (warnEl) {
      warnEl.textContent = 'This creates rev ' + (rev + 1) + ' and retires the current row (status=superseded, valid_until set). The old text stays in the lineage; nothing is overwritten.';
    }
    var dlg = $('correction-dialog');
    if (dlg && !dlg.open && dlg.showModal) dlg.showModal();
  }
  async function loadEditConfig() {
    try {
      var cfg = await UI.fetchJson('/config');
      uiEdit = !!(cfg.result && cfg.result.ui_edit);
    } catch (e) { uiEdit = false; }
    if (!uiEdit) return;
    var bar = $('edit-bar');
    if (bar) bar.hidden = false;
    var foot = document.getElementById('app-foot');
    if (foot) foot.textContent = 'mem0-nano · editing enabled (MEM0_UI_EDIT=1) · REST API with Bearer auth';
    var intro = $('memories-intro');
    if (intro) intro.textContent = 'Browse the contents of the memory. Editing is enabled on this server after you turn it on below; corrections keep full history. Click "Chain (lineage)" to view a fact\'s lineage.';
  }
  function wireEditing() {
    var toggle = $('edit-toggle');
    if (toggle) {
      toggle.addEventListener('click', function () {
        if (!uiEdit) return;
        var stateEl = $('edit-state');
        if (editingEnabled) {
          editingEnabled = false;
          toggle.textContent = 'Enable editing';
          if (stateEl) stateEl.textContent = 'Editing is off for this session.';
        } else {
          if (!window.confirm('Enable editing for this session? Corrections will create a new revision and retire the current memory.')) return;
          editingEnabled = true;
          toggle.textContent = 'Disable editing';
          if (stateEl) stateEl.textContent = 'Editing enabled for this session.';
        }
        load();
      });
    }
    var form = $('correction-form');
    if (form) {
      form.addEventListener('submit', async function (e) {
        e.preventDefault();
        if (!currentCorrection) return;
        var textEl = $('correction-text'), noteEl = $('correction-note');
        var errEl = $('correction-error'), saveBtn = $('correction-save');
        var text = textEl ? textEl.value.trim() : '';
        var note = noteEl ? noteEl.value.trim() : '';
        if (!text) { if (errEl) errEl.textContent = 'Corrected text must not be empty.'; return; }
        if (errEl) errEl.textContent = '';
        if (saveBtn) saveBtn.disabled = true;
        try {
          var body = note ? { text: text, note: note } : { text: text };
          var data = await UI.fetchJson('/memories/' + encodeURIComponent(currentCorrection.id) + '/corrections', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
          });
          var dlg = $('correction-dialog');
          if (dlg && dlg.open && dlg.close) dlg.close();
          var holder = $('edit-result');
          if (holder) {
            holder.textContent = '';
            var msg = document.createElement('div');
            msg.className = 'banner';
            msg.textContent = 'Correction saved as a new revision. ';
            var a = document.createElement('a');
            a.href = '/ui/graph?id=' + encodeURIComponent(data.id || '');
            a.textContent = 'View chain (lineage)';
            msg.appendChild(a);
            holder.appendChild(msg);
          }
          showStatus('Correction saved.');
          load();
        } catch (ex) {
          if (errEl) errEl.textContent = 'Error: ' + ex.message + (ex.status === 403 ? ' — editing is disabled on the server.' : '');
        } finally {
          if (saveBtn) saveBtn.disabled = false;
        }
      });
    }
    var cancelBtn = $('correction-cancel');
    if (cancelBtn) {
      cancelBtn.addEventListener('click', function () {
        var dlg = $('correction-dialog');
        if (dlg && dlg.open && dlg.close) dlg.close();
      });
    }
  }
  function pageInfo() {
    var txt = 'Page ' + (Math.floor(offset / PAGE) + 1) + (lastCount > 0 ? ' · ' + lastCount + ' result(s) on this page' : '');
    $('page-info').textContent = txt;
    $('page-info2').textContent = txt;
    $('prev').disabled = offset <= 0;
    $('prev2').disabled = offset <= 0;
    $('next').disabled = lastCount < PAGE;
    $('next2').disabled = lastCount < PAGE;
  }
  async function load() {
    showStatus('Loading memories…');
    var q = val('q');
    var state = val('f-state') || 'active';
    var user = UI.getUser();
    var project = val('f-project') || null;
    var host = val('f-host') || null;
    var agent = val('f-agent') || null;
    var tag = val('f-tag') || null;
    try {
      var rows;
      if (q) {
        if (offset > 0) { showStatus('Semantic search does not paginate: a second page with offset is not available; refine the filters.'); }
        var data = await UI.fetchJson('/search', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            query: q, user_id: user, agent_id: agent, host: host,
            project: project, tag: tag, limit: PAGE,
            include_superseded: state !== 'active'
          })
        });
        rows = (data.result && data.result.results) || [];
        renderRows(rows, true);
        lastCount = rows.length;
        if (state === 'superseded') {
          rows = rows.filter(function (m) { return ((m.metadata || {}).status || 'active') === 'superseded'; });
          renderRows(rows, true);
          lastCount = rows.length;
        }
        showStatus(rows.length ? ('Semantic search: ' + rows.length + ' result(s).') : 'No results for that search.');
      } else {
        var qs = new URLSearchParams({
          user_id: user, limit: String(PAGE), offset: String(offset),
          include_superseded: state === 'all' ? 'true' : 'false'
        });
        if (project) qs.set('project', project);
        if (host) qs.set('host', host);
        if (agent) qs.set('agent_id', agent);
        if (tag) qs.set('tag', tag);
        var list = await UI.fetchJson('/memories?' + qs.toString());
        rows = (list.result && list.result.results) || [];
        if (state === 'superseded') {
          rows = rows.filter(function (m) { return ((m.metadata || {}).status || 'active') === 'superseded'; });
        }
        renderRows(rows, false);
        lastCount = rows.length;
        showStatus(rows.length ? ('Listing (' + (offset + 1) + '–' + (offset + rows.length) + '). The total is approximate.') : 'No memories for these filters.');
      }
      pageInfo();
    } catch (e) {
      lastCount = 0; pageInfo();
      showStatus('Error: ' + e.message + (e.status === 401 ? ' — check the token (Token button).' : ''), true);
    }
  }
  async function fillDatalists() {
    try {
      var s = (await UI.fetchJson('/stats?user_id=' + encodeURIComponent(UI.getUser()))).result;
      function fill(id, items, key) {
        var dl = $(id); dl.textContent = '';
        items.forEach(function (i) {
          var o = document.createElement('option'); o.value = i[key] || i.key; dl.appendChild(o);
        });
      }
      fill('dl-projects', s.by_project, 'key');
      fill('dl-hosts', s.by_host, 'key');
      fill('dl-agents', s.by_agent, 'key');
      fill('dl-tags', s.tags, 'key');
    } catch (e) { /* free-text filters without datalist */ }
  }
  $('filters').addEventListener('submit', function (e) {
    e.preventDefault();
    offset = 0;
    if (document.activeElement) document.activeElement.blur();
    load();
  });
  $('clear').addEventListener('click', function () {
    ['q', 'f-project', 'f-host', 'f-agent', 'f-tag'].forEach(function (id) { $(id).value = ''; });
    $('f-state').value = 'active';
    offset = 0;
    load();
  });
  [['prev', -1], ['prev2', -1], ['next', 1], ['next2', 1]].forEach(function (pair) {
    $(pair[0]).addEventListener('click', function () {
      var q = val('q');
      if (q) { showStatus('Semantic search does not paginate; refine the filters.'); return; }
      offset = Math.max(0, offset + pair[1] * PAGE);
      if (document.activeElement) document.activeElement.blur();
      load();
    });
  });
  $('uid').addEventListener('change', function () { fillDatalists(); });
  wireEditing();
  loadEditConfig();
  fillDatalists();
  load();
})();
