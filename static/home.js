(function () {
  var form = document.getElementById('audit-form');
  if (!form) return;
  var err = document.getElementById('form-error');
  var btn = document.getElementById('go');
  var label = btn.textContent;

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    err.hidden = true;
    btn.disabled = true;
    btn.textContent = 'Auditing…';
    fetch('/api/audits', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: document.getElementById('url').value, private: form.dataset.private === 'yes' })
    })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok) throw new Error(res.d.error || 'Something went wrong.');
        window.location.href = '/report/' + encodeURIComponent(res.d.id);
      })
      .catch(function (e2) {
        err.textContent = e2.message;
        err.hidden = false;
        btn.disabled = false;
        btn.textContent = label;
      });
  });
})();
