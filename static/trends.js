function SHTrends(root, records, caption) {
  const make = (tag, cls, text) => {
    const node = document.createElement(tag);
    node.className = cls;
    node.textContent = text ?? '';
    return node;
  };
  const groups = new Map();
  for (const row of records) {
    if (!Number.isFinite(row.score) || !Number.isFinite(row.time)) continue;
    if (!groups.has(row.url)) groups.set(row.url, []);
    groups.get(row.url).push(row);
  }
  if (!groups.size) return;
  const header = make('div', 'trend-head');
  const title = make('div', '');
  title.append(make('div', 'trend-caption', caption), make('h2', '', 'Health trends'));
  const sites = make('select', 'trend-site');
  sites.setAttribute('aria-label', 'Website address');
  for (const url of groups.keys()) {
    if (url) sites.add(new Option(url, url));
  }
  header.append(title);
  if (sites.length) header.append(sites);
  const content = make('div', '');
  root.classList.add('trends');
  root.replaceChildren(header, content);
  const date = new Intl.DateTimeFormat(undefined, {month:'short', day:'numeric'});
  const full = new Intl.DateTimeFormat(undefined, {dateStyle:'medium', timeStyle:'short'});
  const delta = n => (n > 0 ? '+' : '') + n + (Math.abs(n) === 1 ? ' pt' : ' pts');

  function draw(limit = 0) {
    const all = groups.get(sites.value || undefined).sort((a, b) => a.time - b.time);
    const rows = all.slice(-limit);
    const last = rows.length - 1;
    const values = rows.map(row => row.score);
    const change = values[last] - values[0];
    const top = make('div', 'trend-top');
    const stats = make('div', 'trend-stats');
    function stat(label, value, cls = '') {
      const item = make('div', '');
      item.append(make('span', '', label), make('strong', cls, value));
      stats.append(item);
    }
    stat('Latest score', values[last]);
    if (last) {
      stat('Net change', delta(change), change > 0 ? 'gain' : change < 0 ? 'loss' : '');
      stat('Best score', Math.max(...values));
    }
    top.append(stats);
    if (all.length > 3) {
      const options = make('div', 'trend-options');
      for (const size of [3, 6, 12, 0]) {
        if (size >= all.length) continue;
        const button = make('button', '', size ? `Last ${size}` : `All ${all.length}`);
        button.type = 'button';
        button.setAttribute('aria-pressed', String(limit === size));
        button.onclick = () => { draw(size); root.querySelector('[aria-pressed=true]').focus({preventScroll:true}); };
        options.append(button);
      }
      top.append(options);
    }
    content.replaceChildren(top);
    if (!last) {
      content.append(make('p', 'note', 'Baseline recorded. Audit this exact URL again to measure the change.'));
    }
    const footer = make('div', 'trend-foot');
    const readout = make('span', '');
    footer.append(readout);
    const open = make('a', '', 'Open report ↗');
    if (rows[last].href) footer.append(open);
    const plot = make('div', 'trend-plot');
    const slider = make('input', '');
    slider.type = 'range';
    slider.min = 0;
    slider.max = last;
    slider.value = last;
    slider.setAttribute('aria-label', 'Explore audit scores');
    const marker = make('div', 'trend-marker');
    const floor = Math.max(0, Math.floor((Math.min(...values) - 5) / 10) * 10);
    const ceiling = Math.min(100, Math.ceil((Math.max(...values) + 5) / 10) * 10);
    const y = v => 100 * (ceiling - v) / (ceiling - floor);
    function select(i) {
      const point = rows[i];
      slider.value = i;
      const description = `${full.format(point.time * 1000)} · ${point.score}/100` +
        (i ? ` · ${delta(point.score - values[i - 1])} vs previous` : '');
      slider.setAttribute('aria-valuetext', description);
      readout.textContent = description;
      if (point.href) open.href = point.href;
      marker.style.left = (last ? i / last * 100 : 0) + '%';
      marker.style.setProperty('--position', y(point.score) + '%');
    }
    if (last) {
      for (let i = 0; i <= 4; i++) {
        const line = make('div', 'trend-grid', String(ceiling - (ceiling - floor) * i / 4));
        line.style.top = i * 25 + '%';
        plot.append(line);
      }
      const ns = 'http://www.w3.org/2000/svg';
      const svg = document.createElementNS(ns, 'svg');
      svg.setAttribute('viewBox', '0 0 100 100');
      svg.setAttribute('preserveAspectRatio', 'none');
      svg.setAttribute('aria-hidden', 'true');
      const path = document.createElementNS(ns, 'polyline');
      path.setAttribute('points', values.map((v, i) => `${100 * i / last},${y(v)}`).join(' '));
      svg.append(path);
      plot.append(svg);
      values.forEach((v, i) => {
        const dot = make('span', 'trend-dot');
        dot.style.left = (100 * i / last) + '%';
        dot.style.top = y(v) + '%';
        plot.append(dot);
      });
      slider.oninput = () => select(Number(slider.value));
      slider.onpointermove = e => {
        if (e.pointerType !== 'mouse' || e.buttons) return;
        const rect = plot.getBoundingClientRect();
        select(Math.min(last, Math.max(0, Math.round(last * (e.clientX - rect.left) / rect.width))));
      };
      plot.append(marker, slider);
      const dates = make('div', 'trend-dates');
      dates.append(make('span', '', date.format(rows[0].time * 1000)), make('span', '', `${rows.length} audits`),
                   make('span', '', date.format(rows[last].time * 1000)));
      content.append(plot, dates);
    }
    select(last);
    content.append(footer);
  }
  sites.onchange = () => draw();
  draw();
}

const sample = document.getElementById('sample-trends');
if (sample) {
  SHTrends(sample, [68,75,73,82,81,86,84,92].map((score, i) => ({
    score, time: Date.UTC(2026, 9, 1 + 4 * i, 12) / 1000
  })), 'Sample report / example.com');
}
const dashboard = document.getElementById('trends');
if (dashboard) {
  SHTrends(dashboard, Array.from(document.querySelectorAll('.record[data-score]'), item => ({
    url: item.dataset.url, score: Number(item.dataset.score), time: Number(item.dataset.time), href: item.href
  })), 'Completed audits / 50 most recent reports');
}