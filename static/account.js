(() => {
  const byId = id => document.getElementById(id);
  const message = byId('message');
  async function request(path, body) {
    const response = await fetch(path, body ? {
      method: 'POST', headers: {'X-SiteHealth': '1', 'Content-Type': 'application/json'},
      body: JSON.stringify(body)
    } : {});
    if (!response.ok) throw new Error('Request failed');
    return response.json();
  }
  function action(id, path, redirect) {
    const button = byId(id);
    if (!button) return;
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        await request(path, id === 'save' ? {ga4: byId('ga4').value} : {});
        if (redirect) location.replace(redirect);
        else message.textContent = 'Default property saved.';
      } catch {
        message.textContent = 'Could not complete the request. Refresh the page and try again.';
      } finally { button.disabled = false; }
    });
  }
  action('logout', '/auth/logout', '/');
  action('disconnect', '/api/google/disconnect', '/account');
  action('save', '/api/google/default', null);
  if (byId('properties')) {
    message.textContent = 'Loading Google Analytics properties…';
    request('/api/google/properties').then(data => {
      if (data.errors.ga4) throw new Error('Property lookup failed');
      data.ga4.forEach(p => byId('ga4').add(new Option(`${p.name} (${p.account})`, p.id)));
      byId('ga4').value = data.default_ga4 || '';
      byId('properties').hidden = !data.ga4.length;
      message.textContent = data.ga4.length ? '' : 'No GA4 properties found for this account.';
    }).catch(() => { message.textContent = 'Unable to load properties. Check your Analytics permissions.'; });
  }
})();