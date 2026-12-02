/**
 * MCP Manager View — list, connect, authenticate (OAuth 2.1), and disconnect MCP servers.
 * API: GET /api/mcp/servers, GET /api/mcp/catalog, POST /api/mcp/connect,
 *      POST /api/mcp/disconnect/{name}, POST /api/mcp/oauth/start, POST /api/mcp/oauth/exchange
 */
import { showToast, showConfirm } from '../toast.js';
import { inAppShell, glyph, statusChip, humanize, emptyState, shellButton, esc } from '/plugins/views/_helpers.js';

const STATUS_STYLE = {
  connected: 'background:rgba(34,197,94,0.15);color:#22c55e',
  connecting: 'background:rgba(234,179,8,0.15);color:#eab308',
  error: 'background:rgba(239,68,68,0.15);color:#ef4444',
  disconnected: 'background:rgba(113,113,122,0.2);color:var(--db-text-dim)',
};

let _oauthMsgListener = null;

export async function render(container) {
  container.innerHTML = '<div class="db-loading"><div class="db-spinner"></div></div>';

  let servers = [];
  let catalog = [];
  let allowCatalog = false;
  let loadError = null;
  let allow = { urls: [], commands: [], catalog: false };
  let enabled = true;
  try {
    const [r, cr] = await Promise.all([
      fetch('/api/mcp/servers'),
      fetch('/api/mcp/catalog').catch(() => null),
    ]);
    const d = await r.json();
    servers = d.servers || [];
    if (d.allow) allow = d.allow;
    if (d.enabled === false) enabled = false;
    if (d.error) loadError = d.error;
    if (cr && cr.ok) {
      const cd = await cr.json();
      catalog = cd.connectors || [];
      allowCatalog = Boolean(cd.allow_catalog);
    }
  } catch (e) {
    loadError = e.message;
  }

  const connected = servers.filter((s) => s.status === 'connected').length;
  const totalTools = servers.reduce((n, s) => n + ((s.tools && s.tools.length) || 0), 0);
  // Shell: auto-fit stats, no health % without servers, chips, the designed empty state.
  const shell = inAppShell();
  const toneOf = { connected: 'success', connecting: 'warning', error: 'danger' };

  container.innerHTML = `
    <div class="db-columns" style="grid-template-columns:${shell ? 'repeat(auto-fit,minmax(160px,1fr))' : 'repeat(3,1fr)'};margin-bottom:24px">
      <div class="db-card"><div class="db-card-title">Servers</div><div class="db-card-value">${servers.length}</div><div class="db-card-footer">${connected} connected</div></div>
      <div class="db-card"><div class="db-card-title">Tools</div><div class="db-card-value">${totalTools}</div></div>
      <div class="db-card"><div class="db-card-title">Health</div><div class="db-card-value">${shell && !servers.length ? '—' : `${servers.length ? Math.round((connected / servers.length) * 100) : 0}%`}</div>${shell && !servers.length ? '<div class="db-card-footer">No servers yet</div>' : ''}</div>
    </div>

    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:12px">
      <h3 style="margin:0;font-size:15px;font-weight:600">${shell ? 'MCP servers' : 'MCP Servers'}</h3>
      <button id="mcp-add" class="db-btn db-btn-primary"${enabled ? '' : ' disabled'}>${shell ? '+ Connect server' : '+ Connect Server'}</button>
    </div>
    ${enabled ? '' : `<div class="db-alert db-alert-warning"><span>${glyph('⚠️', 'info')}</span><span>MCP is turned off (mcp.enabled: false).</span></div>`}
    ${loadError ? `<div class="db-alert db-alert-warning"><span>${glyph('⚠️', 'info')}</span><span>${esc(loadError)}</span></div>` : ''}
    <div id="mcp-oauth-host"></div>
    <div id="mcp-list"></div>
    <div id="mcp-form-host"></div>
    ${catalog.length ? `
      <div style="margin-top:24px">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
          <h3 style="margin:0;font-size:15px;font-weight:600">Official Connectors</h3>
          ${!allowCatalog ? `<span style="font-size:12px;color:var(--db-text-dim)">Enable with <code>mcp.allow.catalog: true</code></span>` : ''}
        </div>
        <div id="mcp-catalog" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px"></div>
      </div>
    ` : ''}
  `;

  const oauthHost = container.querySelector('#mcp-oauth-host');
  const list = container.querySelector('#mcp-list');
  servers.forEach((s) => {
    const card = document.createElement('div');
    card.className = 'db-card';
    card.style.cssText = 'margin-bottom:10px;padding:16px 20px';
    const isConnected = s.status === 'connected';
    const statusStyle = STATUS_STYLE[s.status] || STATUS_STYLE.disconnected;
    const tools = s.tools || [];
    card.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px">
        <div style="display:flex;align-items:center;gap:10px;flex:1;min-width:0">
          <span style="font-size:20px">${glyph('🔌', 'plug')}</span>
          <div style="min-width:0">
            <div style="font-weight:500;font-size:14px">${esc(s.name)}</div>
            <div style="font-size:12px;color:var(--db-text-dim)">${esc(s.transport || '')} · ${tools.length} tool${tools.length !== 1 ? 's' : ''}${s.oauth ? ' · OAuth' : ''}${s.source === 'config' ? ' · from config' : ''}</div>
          </div>
        </div>
        <div style="display:flex;align-items:center;gap:10px">
          ${shell ? statusChip(humanize(s.status || 'unknown'), toneOf[s.status] || 'neutral') : `<span style="font-size:11px;padding:3px 10px;border-radius:12px;${statusStyle}">${esc(s.status || 'unknown')}</span>`}
          ${!isConnected && s.oauth && enabled ? `<button class="mcp-oauth-btn db-btn db-btn-primary" data-name="${esc(s.name)}" style="padding:4px 12px;font-size:11px">Sign in</button>` : ''}
          ${!isConnected && s.source === 'config' && enabled ? `<button class="mcp-reconnect db-btn" data-name="${esc(s.name)}" style="padding:4px 12px;font-size:11px">Connect</button>` : ''}
          ${isConnected ? `<button class="mcp-disconnect db-btn db-btn-destructive" data-name="${esc(s.name)}" style="padding:4px 12px;font-size:11px">Disconnect</button>` : ''}
        </div>
      </div>
      ${s.last_error ? `<div style="font-size:12px;color:${shell ? 'var(--db-error)' : '#ef4444'};margin-top:8px">${esc(s.last_error)}</div>` : ''}
      ${tools.length ? `<details style="margin-top:10px"><summary style="cursor:pointer;font-size:12px;color:var(--db-text-dim)">Tools (${tools.length})</summary><div style="margin-top:8px;display:flex;flex-direction:column;gap:6px">${tools
        .map(
          (t) =>
            `<div style="font-size:12px"><code style="color:var(--db-text)">${esc(t.name)}</code>${t.description ? ` <span style="color:var(--db-text-dim)">— ${esc(t.description)}</span>` : ''}</div>`
        )
        .join('')}</div></details>` : ''}
    `;
    list.appendChild(card);
  });
  if (servers.length === 0 && !loadError && shell) {
    list.innerHTML = emptyState({ iconName: 'plug', title: 'No MCP servers yet', body: 'Connect a Model Context Protocol server to give your agents its tools.', actionHtml: shellButton('Connect server', 'data-mcp-empty-add') });
    list.querySelector('[data-mcp-empty-add]').addEventListener('click', () => container.querySelector('#mcp-add')?.click());
  } else if (servers.length === 0 && !loadError) {
    list.innerHTML = '<div class="db-viewer"><pre>No MCP servers connected. Click "Connect Server" to add one.</pre></div>';
  }

  const catalogHost = container.querySelector('#mcp-catalog');
  if (catalogHost) {
    catalog.forEach((c) => {
      const card = document.createElement('div');
      card.className = 'db-card';
      card.style.cssText = 'padding:14px 16px;display:flex;flex-direction:column;justify-content:space-between;gap:10px';
      const badge = c.connected ? 'Connected' : (c.authenticated ? 'Signed in' : (c.oauth ? 'OAuth' : 'No auth'));
      const btnLabel = c.connected ? 'Reconnect' : (c.oauth && !c.authenticated ? 'Sign in' : 'Connect');
      card.innerHTML = `
        <div>
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
            <span style="font-weight:600;font-size:13px">${esc(c.label)}</span>
            <span style="font-size:11px;color:var(--db-text-dim)">${esc(badge)}</span>
          </div>
          <div style="font-size:11px;color:var(--db-text-dim);margin-top:4px;word-break:break-all">${esc(c.url)}</div>
        </div>
        <div style="display:flex;align-items:center;gap:8px">
          <button class="mcp-cat-connect db-btn ${c.connected ? '' : 'db-btn-primary'}" data-id="${esc(c.id)}" data-oauth="${c.oauth ? '1' : '0'}" data-authd="${c.authenticated ? '1' : '0'}" style="padding:4px 12px;font-size:11px"${enabled && c.allowed ? '' : ' disabled'}>${btnLabel}</button>
          ${c.oauth && c.allowed && enabled ? `<button class="mcp-cat-manual db-btn" data-id="${esc(c.id)}" style="padding:4px 10px;font-size:11px" title="Sign in by pasting a code or callback URL">Paste code</button>` : ''}
        </div>
      `;
      catalogHost.appendChild(card);
    });

    catalogHost.querySelectorAll('.mcp-cat-connect').forEach((b) =>
      b.addEventListener('click', async () => {
        const name = b.dataset.id;
        const needsOAuth = b.dataset.oauth === '1' && b.dataset.authd !== '1';
        b.disabled = true;
        if (needsOAuth) {
          await startOAuth({ name, mode: 'web' }, oauthHost, container);
        } else {
          await connect({ name }, container);
        }
        b.disabled = false;
      })
    );

    catalogHost.querySelectorAll('.mcp-cat-manual').forEach((b) =>
      b.addEventListener('click', async () => {
        b.disabled = true;
        await startOAuth({ name: b.dataset.id, mode: 'manual' }, oauthHost, container);
        b.disabled = false;
      })
    );
  }

  container.querySelectorAll('.mcp-oauth-btn').forEach((b) =>
    b.addEventListener('click', async () => {
      b.disabled = true;
      await startOAuth({ name: b.dataset.name, mode: 'web' }, oauthHost, container);
      b.disabled = false;
    })
  );

  container.querySelectorAll('.mcp-disconnect').forEach((b) =>
    b.addEventListener('click', async () => {
      const name = b.dataset.name;
      if (!(await showConfirm('Disconnect MCP Server', `Disconnect "${name}"?`))) return;
      try {
        const r = await fetch(`/api/mcp/disconnect/${encodeURIComponent(name)}`, { method: 'POST' });
        const d = await r.json();
        if (r.ok && d.success) {
          showToast(`Disconnected from ${name}`, 'success');
          render(container);
        } else {
          showToast(d.error || 'Disconnect failed', 'error');
        }
      } catch (e) {
        showToast(e.message, 'error');
      }
    })
  );

  container.querySelectorAll('.mcp-reconnect').forEach((b) =>
    b.addEventListener('click', async () => {
      b.disabled = true;
      await connect({ name: b.dataset.name }, container);
      b.disabled = false;
    })
  );

  const addBtn = container.querySelector('#mcp-add');
  const formHost = container.querySelector('#mcp-form-host');
  addBtn.addEventListener('click', () => openConnectForm(formHost, oauthHost, container, allow));
}

async function startOAuth(body, host, container) {
  try {
    const r = await fetch('/api/mcp/oauth/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await r.json();
    if (!r.ok || !d.auth_url) {
      showToast(d.error || 'Could not start OAuth flow', 'error');
      return;
    }

    if (_oauthMsgListener) {
      window.removeEventListener('message', _oauthMsgListener);
      _oauthMsgListener = null;
    }

    const popup = window.open(d.auth_url, 'aiui_mcp_oauth', 'width=600,height=720');
    if (d.mode === 'web') {
      _oauthMsgListener = (ev) => {
        if (ev.origin !== window.location.origin || !ev.data || ev.data.type !== 'aiui:mcp-oauth') return;
        window.removeEventListener('message', _oauthMsgListener);
        _oauthMsgListener = null;
        host.innerHTML = '';
        if (ev.data.ok) {
          showToast(`Connected to ${ev.data.name}`, 'success');
          render(container);
        } else {
          showToast(ev.data.error || 'OAuth authentication failed', 'error');
        }
      };
      window.addEventListener('message', _oauthMsgListener);
    }

    host.innerHTML = `
      <div class="db-card" style="margin-bottom:16px;padding:16px 20px">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px">
          <strong style="font-size:14px">Finish signing in to ${esc(d.name)}</strong>
          <button id="mcp-oauth-cancel" class="db-btn" style="padding:2px 10px;font-size:11px">Close</button>
        </div>
        <p style="margin:0 0 10px;font-size:12px;color:var(--db-text-dim)">
          ${popup ? 'Complete authorization in the opened tab.' : 'Popup blocked — open the authorization link below.'}
          If your provider shows a code or redirects to a page that cannot load, paste the code or callback URL here:
        </p>
        <div style="margin-bottom:10px">
          <a href="${esc(d.auth_url)}" target="_blank" rel="noopener noreferrer" style="font-size:12px;word-break:break-all">Open authorization link</a>
        </div>
        <div style="display:flex;gap:8px">
          <input id="mcp-oauth-code" class="db-form-input" placeholder="Paste authorization code or callback URL" style="flex:1">
          <button id="mcp-oauth-exchange" class="db-btn db-btn-primary">Complete</button>
        </div>
      </div>
    `;

    host.querySelector('#mcp-oauth-cancel').addEventListener('click', () => {
      host.innerHTML = '';
    });
    host.querySelector('#mcp-oauth-exchange').addEventListener('click', async () => {
      const code = host.querySelector('#mcp-oauth-code').value.trim();
      if (!code) {
        showToast('Paste the authorization code or callback URL first', 'error');
        return;
      }
      const btn = host.querySelector('#mcp-oauth-exchange');
      btn.disabled = true;
      try {
        const er = await fetch('/api/mcp/oauth/exchange', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ state: d.state, code }),
        });
        const ed = await er.json();
        if (er.ok && ed.server && ed.server.status === 'connected') {
          host.innerHTML = '';
          showToast(`Connected to ${ed.server.name}`, 'success');
          render(container);
          return;
        }
        showToast((ed.server && ed.server.last_error) || ed.error || 'OAuth exchange failed', 'error');
      } catch (e) {
        showToast(e.message, 'error');
      }
      btn.disabled = false;
    });
  } catch (e) {
    showToast(e.message, 'error');
  }
}

// POST /api/mcp/connect; true on success. Errors (e.g. not in mcp.allow.*) become a toast.
async function connect(body, container) {
  try {
    const r = await fetch('/api/mcp/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await r.json();
    if (r.ok && d.server && d.server.status === 'connected') {
      showToast(`Connected to ${d.server.name}`, 'success');
      render(container);
      return true;
    }
    showToast((d.server && d.server.last_error) || d.error || 'Connection failed', 'error');
    if (d.server) render(container);
  } catch (e) {
    showToast(e.message, 'error');
  }
  return false;
}

function allowHint(list, what) {
  if (!list || !list.length) return `Not allowed: add ${what} to mcp.allow.${what} in the config.`;
  return `Allowed: ${list.map(esc).join(', ')}`;
}

function openConnectForm(host, oauthHost, container, allow) {
  host.innerHTML = `
    <div class="db-card" style="margin-top:16px;padding:20px">
      <h3 style="margin:0 0 16px;font-size:14px;font-weight:600">Connect MCP Server</h3>
      <div class="db-form-group">
        <label class="db-form-label">Name</label>
        <input id="mcp-f-name" class="db-form-input" placeholder="my-server">
      </div>
      <div class="db-form-group">
        <label class="db-form-label">Transport</label>
        <select id="mcp-f-transport" class="db-form-select">
          <option value="streamable-http">Streamable HTTP (url)</option>
          <option value="sse">SSE (url)</option>
          <option value="stdio">stdio (command)</option>
        </select>
      </div>
      <div id="mcp-f-stdio" style="display:none">
        <div class="db-form-hint" style="font-size:12px;color:var(--db-text-dim);margin-bottom:8px">${allowHint(allow.commands, 'commands')}</div>
        <div class="db-form-group">
          <label class="db-form-label">Command</label>
          <input id="mcp-f-command" class="db-form-input" value="npx" placeholder="npx" required>
        </div>
        <div class="db-form-group">
          <label class="db-form-label">Arguments (space-separated)</label>
          <input id="mcp-f-args" class="db-form-input" value="-y @modelcontextprotocol/server-everything" placeholder="-y @modelcontextprotocol/server-everything">
        </div>
      </div>
      <div id="mcp-f-url">
        <div class="db-form-hint" style="font-size:12px;color:var(--db-text-dim);margin-bottom:8px">${allowHint(allow.urls, 'urls')}</div>
        <div class="db-form-group">
          <label class="db-form-label">URL</label>
          <input id="mcp-f-urlval" class="db-form-input" placeholder="https://example.com/mcp">
        </div>
        <div class="db-form-group" style="display:flex;align-items:center;gap:8px">
          <input id="mcp-f-oauth" type="checkbox">
          <label for="mcp-f-oauth" class="db-form-label" style="margin:0">Use OAuth 2.1 sign-in</label>
        </div>
      </div>
      <div class="db-button-group" style="margin:0">
        <button id="mcp-f-submit" class="db-btn db-btn-primary">Connect</button>
        <button id="mcp-f-cancel" class="db-btn">Cancel</button>
      </div>
    </div>
  `;

  const transportSel = host.querySelector('#mcp-f-transport');
  const stdioBlock = host.querySelector('#mcp-f-stdio');
  const urlBlock = host.querySelector('#mcp-f-url');
  transportSel.addEventListener('change', () => {
    const isStdio = transportSel.value === 'stdio';
    stdioBlock.style.display = isStdio ? '' : 'none';
    urlBlock.style.display = isStdio ? 'none' : '';
  });

  host.querySelector('#mcp-f-cancel').addEventListener('click', () => {
    host.innerHTML = '';
  });

  host.querySelector('#mcp-f-submit').addEventListener('click', async () => {
    const name = host.querySelector('#mcp-f-name').value.trim();
    if (!name) {
      showToast('Name is required', 'error');
      return;
    }
    const body = { name };
    let useOAuth = false;
    if (transportSel.value === 'stdio') {
      const command = host.querySelector('#mcp-f-command').value.trim();
      if (!command) {
        showToast('Command is required for stdio', 'error');
        return;
      }
      body.command = command;
      const argsRaw = host.querySelector('#mcp-f-args').value.trim();
      body.args = argsRaw ? argsRaw.split(/\s+/) : [];
    } else {
      const url = host.querySelector('#mcp-f-urlval').value.trim();
      if (!url) {
        showToast('URL is required', 'error');
        return;
      }
      body.url = url;
      if (transportSel.value === 'sse') body.transport = 'sse'; // else: Streamable HTTP, SSE as a fallback
      useOAuth = Boolean(host.querySelector('#mcp-f-oauth').checked);
    }

    const submitBtn = host.querySelector('#mcp-f-submit');
    submitBtn.disabled = true;
    submitBtn.textContent = useOAuth ? 'Starting OAuth…' : 'Connecting…';
    if (useOAuth) {
      host.innerHTML = '';
      await startOAuth({ name, url: body.url, mode: 'web' }, oauthHost, container);
      return;
    }
    if (await connect(body, container)) return;
    submitBtn.disabled = false;
    submitBtn.textContent = 'Connect';
  });
}
