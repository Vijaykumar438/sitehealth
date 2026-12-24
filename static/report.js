(function () {
  var root = document.getElementById('report');
  var id = root.getAttribute('data-audit-id');

  // DOM helpers: all text goes through text nodes (crawled data is untrusted).
  function h(tag, cls, children) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    (children || []).forEach(function (c) {
      if (c == null) return;
      n.appendChild(typeof c === 'string' || typeof c === 'number' ? document.createTextNode(String(c)) : c);
    });
    return n;
  }
  function T(tag, cls, text) { return h(tag, cls, [text]); }
  function level(s) { return s >= 90 ? 'good' : s >= 75 ? 'ok' : s >= 50 ? 'warn' : 'bad'; }
  function bar(value, cls) {
    var f = h('div', 'fill ' + level(value));
    f.style.width = value + '%';
    return h('div', cls || 'bar', [f]);
  }
  function section(title, note) {
    var s = h('section', 'sec', [T('h2', '', title)]);
    if (note) s.appendChild(T('p', 'sec-note', note));
    return s;
  }

  var SEV = { critical: 'Critical', warning: 'Warning', info: 'Note', pass: 'Passed' };

  function poll() {
    fetch('/api/audits/' + encodeURIComponent(id))
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok) return fail(res.d.error || 'Report not found.');
        var a = res.d;
        document.getElementById('site-title').textContent = a.url;
        document.getElementById('stage').textContent = a.stage || '';
        document.getElementById('bar-fill').style.width = (a.progress || 0) + '%';
        if (a.status === 'failed') return fail(a.error || 'The check failed.');
        if (a.status === 'done') return render(a.result, a.history || []);
        setTimeout(poll, 1500);
      })
      .catch(function () { setTimeout(poll, 3000); });
  }

  function fail(msg) {
    var f = document.getElementById('fail');
    f.textContent = msg;
    f.hidden = false;
    document.getElementById('stage').textContent = 'Stopped';
  }

  function findingRow(f) {
    var body = [];
    [['Evidence', f.evidence], ['Why it matters', f.impact], ['How to fix', f.fix]].forEach(function (r) {
      if (r[1]) body.push(T('dt', '', r[0]), T('dd', '', r[1]));
    });
    if (f.urls && f.urls.length) {
      var shown = f.urls.slice(0, 10);
      var more = f.affected > shown.length ? ' (first ' + shown.length + ' of ' + f.affected + ')' : '';
      body.push(T('dt', '', 'Affected URLs' + more),
        h('dd', '', [h('ul', '', shown.map(function (u) { return T('li', '', u); }))]));
    }
    var conf = f.confidence + (f.severity !== 'pass' ? ' confidence  /  ' + f.action_class + '  /  effort: ' + f.effort : '');
    var d = h('details', 'finding', [
      h('summary', '', [T('span', 'sev ' + f.severity, SEV[f.severity]), T('span', 'ft', f.title), T('span', 'fc', f.category)]),
      h('div', 'fb', [h('dl', '', body), T('p', 'conf', conf)])
    ]);
    d.setAttribute('data-sev', f.severity);
    return d;
  }

  // ---------------- Google Search Console + GA4 ----------------
  function api(path, opts) {
    return fetch(path, opts).then(function (res) {
      return res.json().then(function (d) { return { ok: res.ok, status: res.status, d: d }; });
    });
  }
  function tbl(headers, rows, numCols) {
    numCols = numCols || [];
    return h('table', 'rows', [
      h('thead', '', [h('tr', '', headers.map(function (x, i) { return T('th', numCols.indexOf(i) >= 0 ? 'n' : '', x); }))]),
      h('tbody', '', rows.map(function (row) {
        return h('tr', '', row.map(function (c, i) {
          return h('td', numCols.indexOf(i) >= 0 ? 'n' : '', [c]);
        }));
      }))
    ]);
  }
  function pct(x) { return (x * 100).toFixed(1) + '%'; }
  function pathOf(u) { return u.replace(/^https?:\/\/[^/]+/, '') || '/'; }

  function googleSection(r) {
    var sec = section('Search & traffic',
      'Read-only Google Search Console and Analytics 4 data. Only visible to you, never saved in this report.');
    var body = h('div', '');
    sec.appendChild(body);
    if (new URLSearchParams(location.search).get('google') === 'denied') {
      body.appendChild(T('p', 'note err', 'Google access was not granted.'));
    }
    api('/api/google/status').then(function (res) {
      var st = res.d;
      if (!st.configured) {
        body.appendChild(T('p', 'note', 'The Google connection is not configured on this server. Set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REDIRECT_URI and SECRET_KEY.'));
      } else if (!st.connected) {
        var a = T('a', 'btn', 'Connect Google');
        a.href = '/auth/google/start?return=' + encodeURIComponent('/report/' + id);
        body.appendChild(a);
        body.appendChild(T('p', 'note', 'Read-only access to Search Console and Analytics. You can disconnect at any time.'));
      } else {
        connected(st);
      }
    }).catch(function () { body.appendChild(T('p', 'note err', 'Could not check the Google connection.')); });

    function connected(st) {
      var off = T('button', 'btn ghost small', 'Disconnect');
      off.type = 'button';
      off.addEventListener('click', function () {
        api('/api/google/disconnect', { method: 'POST', headers: { 'X-SiteHealth': '1' } })
          .then(function () { location.href = location.pathname; });
      });
      body.appendChild(h('div', 'conn', [T('span', '', 'Connected as ' + (st.email || 'a Google account')), off]));
      var out = h('div', '');
      api('/api/google/properties?host=' + encodeURIComponent(r.host)).then(function (res) {
        if (res.status === 401) { location.href = location.pathname; return; }
        if (!res.ok) { body.appendChild(T('p', 'note err', 'Could not load Google properties.')); return; }
        var p = res.d;
        Object.keys(p.errors || {}).forEach(function (k) {
          body.appendChild(T('p', 'note err', (k === 'gsc' ? 'Search Console: ' : 'Analytics: ') + p.errors[k]));
        });
        if (!st.services.gsc || !st.services.ga4) {
          body.appendChild(T('p', 'note', 'Some permissions were not granted: ' +
            [!st.services.gsc ? 'Search Console' : '', !st.services.ga4 ? 'Analytics' : ''].filter(Boolean).join(', ') + '. Reconnect to add them.'));
        }
        function picker(label, options, value) {
          var sel = document.createElement('select');
          options.forEach(function (o) {
            var op = document.createElement('option');
            op.value = o[0]; op.textContent = o[1];
            if (o[0] === value) op.selected = true;
            sel.appendChild(op);
          });
          return { sel: sel, wrap: h('label', '', [label, sel]) };
        }
        var gsc = picker('Search Console property', [['', 'Not used']].concat(p.gsc.map(function (s) { return [s.siteUrl, s.siteUrl]; })),
          p.suggested_gsc || '');
        var ga = picker('Analytics 4 property', [['', 'Not used']].concat(p.ga4.map(function (s) { return [s.id, s.name + ' (' + s.account + ')']; })),
          p.default_ga4 || '');
        var days = picker('Period', [['28', 'Last 28 days'], ['90', 'Last 90 days']], '28');
        var go = T('button', 'btn', 'Show data');
        go.type = 'button';
        body.appendChild(h('div', 'controls', [gsc.wrap, ga.wrap, days.wrap, go]));
        body.appendChild(out);
        function load() {
          if (!gsc.sel.value && !ga.sel.value) { out.textContent = ''; out.appendChild(T('p', 'note', 'Choose a property to load data.')); return; }
          out.textContent = '';
          out.appendChild(T('p', 'note', 'Loading data from Google...'));
          api('/api/google/report?audit=' + encodeURIComponent(id) + '&gsc=' + encodeURIComponent(gsc.sel.value) +
            '&ga4=' + encodeURIComponent(ga.sel.value) + '&days=' + days.sel.value).then(function (rr) {
            if (rr.status === 401) { location.href = location.pathname; return; }
            out.textContent = '';
            if (!rr.ok) { out.appendChild(T('p', 'note err', rr.d.error || 'Could not load Google data.')); return; }
            drawGoogle(out, rr.d);
          }).catch(function () { out.textContent = ''; out.appendChild(T('p', 'note err', 'Could not load Google data.')); });
        }
        go.addEventListener('click', load);
        if (gsc.sel.value || ga.sel.value) load();
      });
    }
    return sec;
  }

  function drawGoogle(out, d) {
    var C = SHCharts;
    Object.keys(d.errors || {}).forEach(function (k) {
      out.appendChild(T('p', 'note err', (k === 'gsc' ? 'Search Console: ' : 'Analytics: ') + d.errors[k]));
    });

    if (d.gsc) {
      var g = d.gsc;
      out.appendChild(T('h3', 'sub', 'Search Console  /  ' + g.start + ' to ' + g.end));
      out.appendChild(h('div', 'stats', [C.stat('Clicks', C.fmt(g.totals.clicks)), C.stat('Impressions', C.fmt(g.totals.impressions)),
        C.stat('Average CTR', pct(g.totals.ctr)), C.stat('Average position', String(g.totals.position))]));
      if (g.series.length > 1) {
        out.appendChild(h('div', 'pair', [
          h('div', '', [T('h3', '', 'Clicks per day'), C.line({ label: 'Clicks per day', color: 'info', points: g.series.map(function (x) { return { label: x.date, y: x.clicks }; }) })]),
          h('div', '', [T('h3', '', 'Impressions per day'), C.line({ label: 'Impressions per day', color: 'ink', points: g.series.map(function (x) { return { label: x.date, y: x.impressions }; }) })])
        ]));
      }
      if (g.queries.length) {
        out.appendChild(T('h3', 'sub', 'Top queries'));
        out.appendChild(tbl(['Query', 'Clicks', 'Impressions', 'CTR', 'Position'], g.queries.map(function (q) {
          return [q.query, String(q.clicks), C.fmt(q.impressions), pct(q.ctr), String(q.position)];
        }), [1, 2, 3, 4]));
      }
      var op = g.opportunities;
      if (op.striking.length) {
        out.appendChild(T('h3', 'sub', 'Striking distance: queries ranking 8 to 20'));
        out.appendChild(T('p', 'note', 'Close to page one. Stronger titles, headings and internal links to the page can lift these.'));
        out.appendChild(tbl(['Query', 'Page', 'Impressions', 'Position'], op.striking.map(function (q) {
          return [q.query, pathOf(q.page), C.fmt(q.impressions), String(q.position)];
        }), [2, 3]));
      }
      if (op.low_ctr.length) {
        out.appendChild(T('h3', 'sub', 'Ranking well, clicked less than expected'));
        out.appendChild(T('p', 'note', 'Rewrite the title and meta description of these pages to win more clicks.'));
        out.appendChild(tbl(['Query', 'Page', 'Impressions', 'Position', 'CTR', 'Expected'], op.low_ctr.map(function (q) {
          return [q.query, pathOf(q.page), C.fmt(q.impressions), String(q.position), pct(q.ctr), pct(q.expected_ctr)];
        }), [2, 3, 4, 5]));
      }
    }

    if (d.ga4) {
      var a = d.ga4;
      out.appendChild(T('h3', 'sub', 'Analytics 4'));
      out.appendChild(h('div', 'stats', [C.stat('Sessions', C.fmt(a.totals.sessions)), C.stat('Users', C.fmt(a.totals.users)),
        C.stat('Engagement rate', pct(a.totals.engagement))]));
      if (a.series.length > 1) {
        out.appendChild(h('div', 'pair', [
          h('div', '', [T('h3', '', 'Sessions per day'), C.line({ label: 'Sessions per day', color: 'good', points: a.series.map(function (x) { return { label: x.date, y: x.sessions }; }) })]),
          h('div', '', [T('h3', '', 'Sessions by channel'), a.channels.length ? C.barTable(a.channels.map(function (c) { return { label: c.channel, value: c.sessions, cls: 'info' }; })) : T('p', 'note', 'No channel data.')])
        ]));
      }
    }

    if (d.pages && d.pages.length) {
      out.appendChild(T('h3', 'sub', 'Pages that get traffic, with audit issues'));
      out.appendChild(T('p', 'note', 'Fixing issues here has the most immediate payoff, because these pages already earn visits.'));
      out.appendChild(tbl(['Page', 'Clicks', 'Sessions', 'Engagement', 'Audit'], d.pages.map(function (p) {
        var audit = p.issues.length ? h('span', '', p.issues.slice(0, 3).map(function (i) { return T('span', 'pill-issue ' + i.severity, i.title); }))
          : T('span', 'muted', p.crawled ? 'No warnings in crawl' : 'Not in crawl');
        return [p.path, C.fmt(p.clicks), C.fmt(p.sessions), p.engagement == null ? '-' : pct(p.engagement), audit];
      }), [1, 2, 3]));
    }
  }

  function render(r, history) {
    document.getElementById('progress').hidden = true;
    var out = document.getElementById('result');
    out.hidden = false;
    document.title = 'Health report: ' + r.host + ' - SiteHealth';

    var byId = {}, count = { critical: 0, warning: 0, info: 0, pass: 0 };
    r.findings.forEach(function (f) { byId[f.id] = f; count[f.severity]++; });

    // Head
    out.appendChild(h('header', 'doc-head', [
      T('p', 'eyebrow', 'Health report'),
      T('h1', '', r.host),
      T('p', 'meta', r.crawl.pages + ' pages read in ' + r.crawl.seconds + 's  /  score confidence: ' + r.confidence +
        (r.crawl.truncated ? '  /  crawl limit reached, larger sites are sampled' : ''))
    ]));

    var nav = h('nav', 'jump');
    nav.setAttribute('aria-label', 'Report sections');
    out.appendChild(nav);
    function link(target, key, label) {
      target.id = key;
      var anchor = T('a', '', label);
      anchor.href = '#' + key;
      nav.appendChild(anchor);
    }
    var overview = h('div', 'overview');
    out.appendChild(overview);
    link(overview, 'overview', 'Overview');
    overview.appendChild(h('section', 'score', [
      h('div', '', [h('div', 'num ' + level(r.overall), [String(r.overall), T('small', '', '/100')]),
        T('p', 'verdict', r.band)]),
      h('div', '', [
        h('ul', 'tally', [
          h('li', '', [T('span', 'sev critical', 'Critical'), T('span', '', count.critical)]),
          h('li', '', [T('span', 'sev warning', 'Warnings'), T('span', '', count.warning)]),
          h('li', '', [T('span', 'sev info', 'Notes'), T('span', '', count.info)]),
          h('li', '', [T('span', 'sev pass', 'Passed'), T('span', '', count.pass)])
        ]),
        SHCharts.stack([
          { cls: 'critical', value: count.critical, title: count.critical + ' critical' },
          { cls: 'warning', value: count.warning, title: count.warning + ' warnings' },
          { cls: 'info', value: count.info, title: count.info + ' notes' },
          { cls: 'pass', value: count.pass, title: count.pass + ' passed' }])
      ])
    ]));

    overview.querySelector('.num').style.setProperty('--score', r.overall + '%');

    // Summary + fix first
    var s = r.summary;
    var sum = section('Summary');
    sum.firstChild.appendChild(T('span', 'tag' + (s.mode === 'ai' ? ' ai' : ''), s.mode === 'ai' ? 'AI-written' : 'Automatic'));
    sum.appendChild(T('p', 'prose', s.summary));
    if (s.priorities.length) {
      sum.appendChild(T('h3', '', ''));
      sum.lastChild.textContent = 'Fix these first';
      sum.lastChild.style.marginTop = '26px';
      sum.appendChild(h('ol', 'fixfirst', s.priorities.map(function (p) {
        var f = byId[p.id], kids = [T('strong', '', f ? f.title : p.id)];
        if (p.why) kids.push(T('p', '', p.why));
        if (p.steps && p.steps.length) kids.push(h('ul', '', p.steps.map(function (x) { return T('li', '', x); })));
        return h('li', '', [h('div', '', kids)]);
      })));
    }
    link(sum, 'priorities', 'Priorities');
    out.appendChild(sum);

    // Scores by area
    var areas = section('Scores by area');
    areas.appendChild(h('table', 'rows', [h('tbody', '', Object.keys(r.categories).map(function (c) {
      var v = r.categories[c];
      return h('tr', '', [T('td', 'cat', c), h('td', 'barcell', [bar(v)]), T('td', 'val', v)]);
    }))]));
    link(areas, 'areas', 'Category scores');

    // Score history (needs at least two checks of the same address)
    var hist = section('Score over time');
    if (history.length >= 2) {
      hist.appendChild(SHCharts.line({
        label: 'Overall score over time', color: 'ink', markers: true, yMin: 0, yMax: 100, height: 140,
        points: history.map(function (x) { return { label: new Date(x.created_at * 1000).toISOString(), y: x.score }; })
      }));
      overview.appendChild(hist);
      out.appendChild(areas);
    } else {
      overview.appendChild(areas);
      overview.querySelector('.score').appendChild(T('p', 'note', 'Audit this address again later to see your score history.'));
    }

    // Server response per page
    var timed = r.pages.filter(function (p) { return p.ttfb_ms != null; })
      .sort(function (a, b) { return b.ttfb_ms - a.ttfb_ms; }).slice(0, 10);
    if (timed.length >= 2) {
      var resp = section('Server response by page', 'Slowest ' + timed.length + ' pages. Under 800 ms is good.');
      resp.appendChild(SHCharts.barTable(timed.map(function (p) {
        var path = p.url.replace(/^https?:\/\/[^/]+/, '') || '/';
        return { label: path, value: p.ttfb_ms, text: p.ttfb_ms + ' ms', cls: p.ttfb_ms > 1800 ? 'bad' : p.ttfb_ms > 800 ? 'warn' : 'good' };
      }), { mono: true }));
      out.appendChild(resp);
    }

    var traffic = googleSection(r);
    link(traffic, 'traffic', 'Search & traffic');
    out.appendChild(traffic);

    // E-E-A-T
    if (r.eeat) {
      var e = section('E-E-A-T review: ' + r.eeat.overall + '/100');
      e.firstChild.appendChild(T('span', 'tag ai', 'AI-written, experimental'));
      ['experience', 'expertise', 'authoritativeness', 'trustworthiness'].forEach(function (k) {
        var d = r.eeat.dimensions[k];
        if (!d) return;
        e.appendChild(h('div', 'dim', [T('strong', '', k + '  ' + d.score), bar(d.score), T('p', '', d.evidence)]));
      });
      if (r.eeat.gaps.length) {
        e.appendChild(T('h3', '', 'Suggested improvements'));
        e.lastChild.style.margin = '24px 0 6px';
        e.appendChild(h('ul', '', r.eeat.gaps.map(function (g) { return T('li', '', g); })));
      }
      out.appendChild(e);
    }

    // Core Web Vitals
    var psi = r.metrics.psi;
    if (psi) {
      var cwv = section('Core Web Vitals' + (psi.performance_score != null ? ': Lighthouse ' + psi.performance_score + '/100' : ''),
        'Source: ' + psi.source);
      cwv.appendChild(h('table', 'rows', [
        h('thead', '', [h('tr', '', [T('th', '', 'Metric'), T('th', 'n', 'Value'), T('th', '', 'Rating')])]),
        h('tbody', '', Object.keys(psi.metrics).map(function (k) {
          var m = psi.metrics[k];
          var cls = m.rating === 'good' ? 'good' : m.rating === 'poor' ? 'bad' : 'warn';
          return h('tr', '', [T('td', '', m.label), T('td', 'n', m.value + (m.unit || '')),
            h('td', '', [T('span', 'state ' + cls, m.rating.replace('-', ' '))])]);
        }))]));
      link(cwv, 'vitals', 'Web Vitals');
      out.appendChild(cwv);
    } else if (r.metrics.psi_error) {
      out.appendChild(T('p', 'sec-note', 'Lighthouse data unavailable: ' + r.metrics.psi_error));
    }

    // Findings
    var fs = section('Findings');
    var list = h('div', '', r.findings.map(findingRow));
    var tabs = h('div', 'tabs', []);
    ['all', 'critical', 'warning', 'info', 'pass'].forEach(function (k) {
      var label = k === 'all' ? 'All ' + r.findings.length : SEV[k] + ' ' + count[k];
      var b = T('button', '', label);
      b.type = 'button';
      b.setAttribute('aria-pressed', k === 'all' ? 'true' : 'false');
      b.addEventListener('click', function () {
        Array.prototype.forEach.call(tabs.children, function (c) { c.setAttribute('aria-pressed', 'false'); });
        b.setAttribute('aria-pressed', 'true');
        Array.prototype.forEach.call(list.children, function (d) { d.hidden = !(k === 'all' || d.getAttribute('data-sev') === k); });
      });
      tabs.appendChild(b);
    });
    fs.appendChild(tabs);
    fs.appendChild(list);
    link(fs, 'findings', 'Findings');
    out.appendChild(fs);

    // Pages
    var pg = section('Pages read');
    pg.appendChild(h('table', 'rows', [
      h('thead', '', [h('tr', '', [T('th', '', 'URL'), T('th', 'n', 'Status'), T('th', '', 'Title'), T('th', 'n', 'Words'),
        T('th', 'n', 'In-links'), T('th', 'n', 'Response')])]),
      h('tbody', '', r.pages.map(function (p) {
        return h('tr', '', [T('td', 'u', p.url), T('td', 'n', p.status == null ? 'error' : p.status),
          T('td', '', p.title || ''), T('td', 'n', p.word_count == null ? '' : p.word_count),
          T('td', 'n', p.incoming == null ? '' : p.incoming), T('td', 'n', p.ttfb_ms == null ? '' : p.ttfb_ms + ' ms')]);
      }))]));
    link(pg, 'pages', 'Pages');
    out.appendChild(pg);
  }

  poll();
})();
