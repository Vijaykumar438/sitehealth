(function () {
  var form = document.getElementById('audit-form');
  if (!form) return;
  var err = document.getElementById('form-error');
  var btn = document.getElementById('go');
  var label = btn.textContent;
  var progress = document.getElementById('audit-progress');
  var stage = document.getElementById('audit-stage');
  var percent = document.getElementById('audit-percent');
  var fill = document.getElementById('audit-progress-fill');
  var track = progress.querySelector('[role="progressbar"]');

  function showProgress(value, message) {
    value = Math.max(0, Math.min(100, Number(value) || 0));
    progress.hidden = false;
    stage.textContent = message || 'Running your audit…';
    percent.textContent = Math.round(value) + '%';
    fill.style.width = value + '%';
    track.setAttribute('aria-valuenow', String(Math.round(value)));
    progress.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  function readStream(response) {
    if (!response.ok) return response.json().then(function (data) {
      throw new Error(data.error || 'Something went wrong.');
    });
    if (!(response.headers.get('content-type') || '').includes('application/x-ndjson')) {
      return response.json().then(function (data) {
        if (!data.id) throw new Error(data.error || 'The audit could not be started.');
        return data.id;
      });
    }
    var reader = response.body.getReader();
    var decoder = new TextDecoder();
    var buffer = '';
    var auditId = '';
    function consume(event) {
      if (event.type === 'started') {
        auditId = event.id;
        showProgress(1, 'Starting your audit…');
      } else if (event.type === 'progress') {
        showProgress(event.progress, event.stage);
      } else if (event.type === 'error') {
        throw new Error(event.message || 'The audit could not be completed.');
      }
    }
    function next() {
      return reader.read().then(function (part) {
        buffer += decoder.decode(part.value || new Uint8Array(), { stream: !part.done });
        var lines = buffer.split('\n');
        buffer = lines.pop();
        lines.forEach(function (line) { if (line) consume(JSON.parse(line)); });
        if (!part.done) return next();
        if (buffer) consume(JSON.parse(buffer));
        if (!auditId) throw new Error('The audit stream ended before it started. Please try again.');
        showProgress(100, 'Complete. Opening your report…');
        return auditId;
      });
    }
    return next();
  }

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    err.hidden = true;
    progress.hidden = true;
    progress.classList.add('is-running');
    btn.disabled = true;
    btn.textContent = 'Auditing…';
    showProgress(1, 'Starting your audit…');
    fetch('/api/audits', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: document.getElementById('url').value, private: form.dataset.private === 'yes' })
    })
      .then(readStream)
      .then(function (auditId) {
        window.location.href = '/report/' + encodeURIComponent(auditId);
      })
      .catch(function (e2) {
        err.textContent = e2.message;
        err.hidden = false;
        progress.hidden = true;
        progress.classList.remove('is-running');
        btn.disabled = false;
        btn.textContent = label;
      });
  });
})();
