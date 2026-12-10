(function () {
  'use strict';
  var UI = window.Mem0UI, Charts = window.Mem0Charts;
  var statusEl = document.getElementById('status');
  function showStatus(msg, isError) {
    statusEl.textContent = msg || '';
    statusEl.classList.toggle('error', !!isError);
  }
  function kv(parent, key, val) {
    var row = document.createElement('div');
    row.className = 'kv';
    var k = document.createElement('span'); k.className = 'muted'; k.textContent = key;
    var v = document.createElement('span'); v.className = 'val'; v.textContent = val;
    row.append(k, v);
    parent.appendChild(row);
  }
  function kpi(grid, value, label, note) {
    var card = document.createElement('div');
    card.className = 'kpi';
    var v = document.createElement('div'); v.className = 'v'; v.textContent = value;
    var k = document.createElement('div'); k.className = 'k'; k.textContent = label;
    card.append(v, k);
    if (note) { var n = document.createElement('div'); n.className = 'n'; n.textContent = note; card.appendChild(n); }
    grid.appendChild(card);
  }
  async function load() {
    showStatus('Loading summary…');
    var user = UI.getUser();
    var uidEl = document.getElementById('uid');
    if (uidEl) uidEl.value = user;
    try {
      var results = await Promise.allSettled([
        UI.fetchJson('/stats?user_id=' + encodeURIComponent(user)),
        UI.fetchJson('/ready'),
        UI.fetchJson('/health')
      ]);
      if (results[0].status !== 'fulfilled') throw results[0].reason;
      var s = results[0].value.result;
      var ready = results[1].status === 'fulfilled' ? results[1].value : null;
      showStatus('Updated ' + UI.fmtDate(s.generated_at) + ' · ' + s.scanned + ' rows scanned' + (s.truncated ? ' (partial)' : ''));

      document.getElementById('truncated-banner').hidden = !s.truncated;

      var grid = document.getElementById('kpis');
      grid.textContent = '';
      var t = s.totals;
      kpi(grid, t.memories, 'Total memories', t.chains + ' chain(s)');
      kpi(grid, t.active, 'Active');
      kpi(grid, t.superseded, 'Superseded', 'history preserved');
      kpi(grid, t.legacy_no_status, 'Legacy without status', 'count as active');
      kpi(grid, t.projects, 'Projects');
      kpi(grid, t.hosts, 'Hosts');
      kpi(grid, t.agents, 'Agents');
      kpi(grid, t.entities, 'Distinct entities');
      kpi(grid, t.links, 'Edges', 'temporal + entity');
      kpi(grid, t.chains, 'Revision chains');

      Charts.donut(document.getElementById('chart-status'), t.active, t.superseded);
      Charts.hbars(document.getElementById('chart-project'), s.by_project, function (i) { return UI.projectColor(i.key); });
      Charts.hbars(document.getElementById('chart-host'), s.by_host, function () { return '#82aaff'; });
      Charts.hbars(document.getElementById('chart-agent'), s.by_agent, function () { return '#c792ea'; });
      Charts.activity(document.getElementById('chart-activity'), s.activity);

      var q = document.getElementById('quality');
      q.textContent = '';
      kv(q, 'Missing project', s.quality.missing_project);
      kv(q, 'Missing host', s.quality.missing_host);
      kv(q, 'Missing agent', s.quality.missing_agent);
      kv(q, 'Missing tags', s.quality.missing_tags);
      kv(q, 'Missing entities in metadata', s.quality.missing_entities);
      kv(q, 'Superseded without link', s.quality.superseded_without_link);
      kv(q, 'Superseded without valid_until', s.quality.superseded_without_valid_until);

      var top = document.getElementById('entities-top');
      top.textContent = '';
      if (s.entities.top.length) {
        s.entities.top.forEach(function (e) { kv(top, e.key, e.df + (e.df === 1 ? ' memory' : ' memories')); });
      } else { top.textContent = 'No entities.'; top.className += ' muted'; }

      var sys = document.getElementById('system');
      sys.textContent = '';
      if (ready) {
        kv(sys, 'Status', ready.status);
        kv(sys, 'Router llama.cpp', ready.checks.router ? 'ok' : 'failed');
        kv(sys, 'LLM model', ready.checks.llm ? 'ok' : 'failed');
        kv(sys, 'Embeddings', ready.checks.embed ? 'ok' : 'failed');
        kv(sys, 'Chroma directory', ready.checks.chroma_dir ? 'ok' : 'failed');
      } else { kv(sys, 'Status', 'no response (/ready)'); }
      kv(sys, 'Write queue', s.tasks.queue_depth);
      var statuses = Object.keys(s.tasks.by_status).map(function (k) { return k + ': ' + s.tasks.by_status[k]; }).join(' · ');
      kv(sys, 'Tasks by status', statuses || 'none');
      kv(sys, 'Write latency p50', s.tasks.p50_ms == null ? '—' : Math.round(s.tasks.p50_ms) + ' ms');
      kv(sys, 'Write latency p95', s.tasks.p95_ms == null ? '—' : Math.round(s.tasks.p95_ms) + ' ms');
      kv(sys, 'Facts per write (average)', s.tasks.avg_results == null ? '—' : s.tasks.avg_results);
      (s.tasks.recent_errors || []).forEach(function (e) {
        kv(sys, 'Error ' + (e.status || ''), (e.error || 'see logs') + (' (' + UI.fmtDay(e.created_at) + ')'));
      });

      var rec = document.getElementById('recent-list');
      rec.textContent = '';
      if (!s.recent.length) { rec.textContent = 'No recent memories.'; rec.className += ' muted'; }
      s.recent.forEach(function (m) {
        var a = document.createElement('a');
        a.className = 'pick';
        a.href = '/ui/graph?id=' + encodeURIComponent(m.id);
        var bits = [(m.memory || '').replace(/\s+/g, ' ').slice(0, 140)];
        var meta = [m.project || '(no project)', m.host || '?', m.agent || '?', m.status || 'active', UI.fmtDate(m.updated_at || m.created_at)].join(' · ');
        a.textContent = bits[0] + '\n' + meta;
        rec.appendChild(a);
      });
    } catch (e) {
      showStatus('Error: ' + e.message + (e.status === 401 ? ' — check the token (Token button).' : ''), true);
    }
  }
  document.getElementById('refresh').addEventListener('click', function () {
    if (document.activeElement) document.activeElement.blur();
    load();
  });
  load();
})();
