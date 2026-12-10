// Minimal SVG charts for mem0-nano (no external libraries).
(function () {
  'use strict';
  var NS = 'http://www.w3.org/2000/svg';
  function el(name, attrs, text) {
    var n = document.createElementNS(NS, name);
    for (var k in attrs) n.setAttribute(k, attrs[k]);
    if (text != null) n.textContent = text;
    return n;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  function donut(node, active, superseded) {
    clear(node);
    var total = (active || 0) + (superseded || 0);
    var svg = el('svg', { viewBox: '0 0 160 160', role: 'img', 'aria-label': 'Active vs superseded' });
    var cx = 80, cy = 80, r = 62, stroke = 20;
    var circ = 2 * Math.PI * r;
    svg.appendChild(el('circle', { cx: cx, cy: cy, r: r, fill: 'none', stroke: '#23232f', 'stroke-width': stroke + 2 }));
    function arc(frac, color, offset) {
      var c = el('circle', { cx: cx, cy: cy, r: r, fill: 'none', stroke: color, 'stroke-width': stroke, 'stroke-dasharray': (frac * circ).toFixed(1) + ' ' + circ.toFixed(1), 'stroke-dashoffset': (-offset * circ).toFixed(1), transform: 'rotate(-90 ' + cx + ' ' + cy + ')' });
      return c;
    }
    if (total > 0) {
      var fa = active / total;
      svg.appendChild(arc(fa, '#7fd18b', 0));
      if (superseded > 0) svg.appendChild(arc(superseded / total, '#f0c674', fa));
    }
    var t1 = el('text', { x: cx, y: cy + 2, 'text-anchor': 'middle', fill: '#e8ecf4', 'font-size': '26', 'font-weight': '700' }, String(total));
    var t2 = el('text', { x: cx, y: cy + 22, 'text-anchor': 'middle', fill: '#9aa3b5', 'font-size': '11' }, 'memories');
    svg.appendChild(t1); svg.appendChild(t2);
    node.appendChild(svg);
    var legend = document.createElement('div');
    legend.className = 'muted';
    legend.textContent = 'Active: ' + active + ' · Superseded: ' + superseded;
    node.appendChild(legend);
  }

  function hbarRow(item, max, color) {
    var row = document.createElement('div');
    row.className = 'bar-row';
    var label = document.createElement('span');
    label.textContent = item.key;
    label.title = item.key;
    var track = document.createElement('div');
    track.className = 'bar-track';
    var fill = document.createElement('div');
    fill.className = 'bar-fill';
    fill.style.width = (max > 0 ? Math.max(2, (item.count / max) * 100) : 0) + '%';
    fill.style.background = color;
    track.appendChild(fill);
    var val = document.createElement('span');
    val.textContent = item.count;
    row.append(label, track, val);
    return row;
  }

  function hbars(node, items, colorFn) {
    clear(node);
    if (!items || !items.length) {
      node.textContent = 'No data.';
      node.className += ' muted';
      return;
    }
    var max = Math.max.apply(null, items.map(function (i) { return i.count; }));
    items.forEach(function (item) {
      node.appendChild(hbarRow(item, max, colorFn ? colorFn(item) : '#5b8def'));
    });
  }

  function activity(node, rows) {
    clear(node);
    if (!rows || !rows.length) { node.textContent = 'No activity.'; node.className += ' muted'; return; }
    var W = 640, H = 190, padL = 34, padB = 26, padT = 12, padR = 8;
    var max = 1;
    rows.forEach(function (r) { max = Math.max(max, r.created || 0, r.updated || 0); });
    var svg = el('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': 'Activity, last 14 days' });
    var iw = W - padL - padR, ih = H - padT - padB;
    var slot = iw / rows.length;
    var bw = Math.max(3, slot * 0.32);
    [0, 0.5, 1].forEach(function (f) {
      var y = padT + ih * (1 - f);
      svg.appendChild(el('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#23232f', 'stroke-width': 1 }));
      svg.appendChild(el('text', { x: padL - 5, y: y + 3, 'text-anchor': 'end', fill: '#888', 'font-size': '10' }, String(Math.round(max * f))));
    });
    rows.forEach(function (r, i) {
      var x = padL + slot * i;
      function bar(v, color, dx) {
        if (!v) return;
        var h = (v / max) * ih;
        svg.appendChild(el('rect', { x: x + slot / 2 - bw + dx, y: padT + ih - h, width: bw, height: h, fill: color, rx: 2 }));
      }
      bar(r.created || 0, '#5b8def', 0);
      bar(r.updated || 0, '#f0c674', bw + 1);
      if (i % 2 === 0 || rows.length <= 7) {
        var lab = el('text', { x: x + slot / 2, y: H - 8, 'text-anchor': 'middle', fill: '#888', 'font-size': '9' }, (r.date || '').slice(5));
        svg.appendChild(lab);
      }
    });
    node.appendChild(svg);
    var legend = document.createElement('div');
    legend.className = 'muted';
    legend.textContent = 'Blue: created · Gold: updated (last 14 days, UTC)';
    node.appendChild(legend);
  }

  window.Mem0Charts = { donut: donut, hbars: hbars, activity: activity };
})();
