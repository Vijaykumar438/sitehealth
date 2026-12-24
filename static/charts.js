/* Minimal SVG/HTML charts in the report's ink-on-paper style. No dependencies. */
var SHCharts = (function () {
  var NS = 'http://www.w3.org/2000/svg';

  function s(tag, attrs, text) {
    var n = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    if (text != null) n.textContent = text;
    return n;
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function fmt(n) {
    if (n == null || isNaN(n)) return '-';
    var a = Math.abs(n);
    if (a >= 1e6) return (n / 1e6).toFixed(1) + 'M';
    if (a >= 1e4) return Math.round(n / 1e3) + 'k';
    if (a >= 1e3) return (n / 1e3).toFixed(1) + 'k';
    return String(Math.round(n * 10) / 10);
  }
  function shortDate(label) {
    var d = new Date(label.length === 10 ? label + 'T00:00:00' : label);
    return isNaN(d) ? label : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  }

  /* line({points:[{label,y}], color:'info', height, yMin, yMax, markers, format}) -> <svg> */
  function line(o) {
    var W = 640, H = o.height || 150, L = 38, R = 14, T = 22, B = 22;
    var pts = o.points, fmtY = o.format || fmt;
    var ys = pts.map(function (p) { return p.y; });
    var yMin = o.yMin != null ? o.yMin : 0;
    var yMax = o.yMax != null ? o.yMax : Math.max.apply(null, ys.concat([1])) * 1.08;
    var svg = s('svg', { viewBox: '0 0 ' + W + ' ' + H, class: 'chart', role: 'img', 'aria-label': o.label || 'Line chart' });
    function X(i) { return pts.length === 1 ? (L + W - R) / 2 : L + (W - L - R) * i / (pts.length - 1); }
    function Y(v) { return T + (H - T - B) * (1 - (v - yMin) / (yMax - yMin || 1)); }

    [0, 0.5, 1].forEach(function (f) {
      var v = yMin + (yMax - yMin) * f;
      svg.appendChild(s('line', { x1: L, x2: W - R, y1: Y(v), y2: Y(v), class: 'grid' }));
      svg.appendChild(s('text', { x: L - 6, y: Y(v) + 3, 'text-anchor': 'end' }, fmtY(v)));
    });
    var idxs = pts.length > 2 ? [0, Math.floor((pts.length - 1) / 2), pts.length - 1] : pts.map(function (_, i) { return i; });
    idxs.forEach(function (i) {
      svg.appendChild(s('text', { x: X(i), y: H - 5, 'text-anchor': i === 0 ? 'start' : i === pts.length - 1 ? 'end' : 'middle' }, shortDate(pts[i].label)));
    });
    var d = pts.map(function (p, i) { return (i ? 'L' : 'M') + X(i).toFixed(1) + ' ' + Y(p.y).toFixed(1); }).join(' ');
    svg.appendChild(s('path', { d: d, class: 'ln c-' + (o.color || 'ink') }));
    if (o.markers) pts.forEach(function (p, i) { svg.appendChild(s('circle', { cx: X(i), cy: Y(p.y), r: 3.5, class: 'pt c-' + (o.color || 'ink') })); });

    // Hover readout
    var rule = s('line', { y1: T, y2: H - B, class: 'rule', visibility: 'hidden' });
    var dot = s('circle', { r: 4, class: 'pt c-' + (o.color || 'ink'), visibility: 'hidden' });
    var read = s('text', { x: L, y: 11, class: 'readout' }, '');
    var hit = s('rect', { x: L, y: T, width: W - L - R, height: H - T - B, fill: 'transparent' });
    hit.addEventListener('mousemove', function (e) {
      var box = svg.getBoundingClientRect();
      var x = (e.clientX - box.left) / box.width * W;
      var i = Math.max(0, Math.min(pts.length - 1, Math.round((x - L) / ((W - L - R) / Math.max(pts.length - 1, 1)))));
      rule.setAttribute('x1', X(i)); rule.setAttribute('x2', X(i)); rule.setAttribute('visibility', 'visible');
      dot.setAttribute('cx', X(i)); dot.setAttribute('cy', Y(pts[i].y)); dot.setAttribute('visibility', 'visible');
      read.textContent = shortDate(pts[i].label) + '   ' + fmtY(pts[i].y);
    });
    hit.addEventListener('mouseleave', function () {
      rule.setAttribute('visibility', 'hidden'); dot.setAttribute('visibility', 'hidden'); read.textContent = '';
    });
    [rule, dot, read, hit].forEach(function (n) { svg.appendChild(n); });
    return svg;
  }

  /* barTable([{label, value, text?, cls?}]) -> <table> with proportional bars */
  function barTable(rows, o) {
    o = o || {};
    var max = Math.max.apply(null, rows.map(function (r) { return r.value; }).concat([1]));
    var tb = el('tbody');
    rows.forEach(function (r) {
      var fill = el('div', 'fill ' + (r.cls || 'ink'));
      fill.style.width = Math.max(1, r.value / max * 100) + '%';
      var tr = el('tr');
      var bar = el('td', 'barcell');
      var track = el('div', 'bar');
      track.appendChild(fill);
      bar.appendChild(track);
      tr.appendChild(el('td', o.mono ? 'u' : '', r.label));
      tr.appendChild(bar);
      tr.appendChild(el('td', 'val sm', r.text != null ? r.text : fmt(r.value)));
      tb.appendChild(tr);
    });
    var t = el('table', 'rows');
    t.appendChild(tb);
    return t;
  }

  /* stack([{cls, value, title}]) -> proportional single bar */
  function stack(parts) {
    var total = parts.reduce(function (a, p) { return a + p.value; }, 0) || 1;
    var w = el('div', 'stack');
    parts.forEach(function (p) {
      if (!p.value) return;
      var seg = el('div', 'seg ' + p.cls);
      seg.style.width = (p.value / total * 100) + '%';
      seg.title = p.title;
      w.appendChild(seg);
    });
    return w;
  }

  /* stat(label, value) -> big-number block */
  function stat(label, value) {
    var d = el('div', 'stat');
    d.appendChild(el('div', 'sv', value));
    d.appendChild(el('div', 'sl', label));
    return d;
  }

  return { line: line, barTable: barTable, stack: stack, stat: stat, fmt: fmt };
})();
