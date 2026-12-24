const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
const initData = tg ? tg.initData : '';
let state = { user: null, symbols: [], signals: {}, stats: {} };
let draft = { enabled: true, symbols: [], min_conf: 0.58 };
let loaded = false;

if (tg) {
  tg.ready();
  tg.expand();
  try { tg.setHeaderColor('#0b0b0a'); tg.setBackgroundColor('#0b0b0a'); } catch (e) {}
}
const haptic = (type = 'light') => { try { tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred(type); } catch (e) {} };

const $ = id => document.getElementById(id);
const api = async (path, body) => {
  const res = await fetch(path, {
    method: body ? 'POST' : 'GET',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify({ initData, ...body }) : undefined,
  });
  if (!res.ok) throw new Error('HTTP ' + res.status);
  return res.json();
};

function toast(text) {
  let el = document.querySelector('.toast');
  if (!el) { el = document.createElement('div'); el.className = 'toast'; document.body.appendChild(el); }
  el.textContent = text; el.classList.add('show');
  clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove('show'), 2200);
}

function ago(t) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  if (s < 5) return 'just now';
  if (s < 60) return s + 's ago';
  if (s < 3600) return Math.round(s / 60) + 'm ago';
  return new Date(t * 1000).toLocaleTimeString();
}

function renderSignals() {
  const list = $('signalList');
  const entries = Object.entries(state.signals || {});
  if (!entries.length) {
    list.innerHTML = '<div class="empty">No live signals yet.<br>Open the TraderGPT extension on a EUR/USD OTC chart to start streaming samples.</div>';
    $('heroTitle').textContent = 'Waiting for signals';
    $('heroSub').textContent = 'Signals appear here when the TraderGPT extension sends chart samples to the cloud.';
    return;
  }
  entries.sort((a, b) => b[1].t - a[1].t);
  const latest = entries[0][1];
  $('heroTitle').textContent = latest.status;
  $('heroSub').textContent = `Last update: ${ago(latest.t)}`;
  list.innerHTML = entries.map(([sym, s], i) => {
    const cls = s.side === 1 ? 'buy' : s.side === -1 ? 'sell' : 'wait';
    const label = s.side === 1 ? 'BUY / Higher' : s.side === -1 ? 'SELL / Lower' : 'WAIT';
    return `<div class="sig" style="animation-delay:${i * 45}ms"><div><div class="sym">${sym}</div><div class="time">${ago(s.t)}</div></div><span class="side ${cls}">${label}</span></div>`;
  }).join('');
}

function renderSettings() {
  $('enabledToggle').checked = !!draft.enabled;
  $('symbolChips').innerHTML = state.symbols.map(s =>
    `<button class="chip ${draft.symbols.includes(s) ? 'on' : ''}" data-sym="${s}">${s}</button>`).join('');
  document.querySelectorAll('#symbolChips .chip').forEach(b => b.onclick = () => {
    haptic();
    const s = b.dataset.sym;
    if (draft.symbols.includes(s)) draft.symbols = draft.symbols.filter(x => x !== s);
    else draft.symbols = [...draft.symbols, s];
    renderSettings();
  });
  document.querySelectorAll('#confSeg button').forEach(b => {
    b.classList.toggle('on', Math.abs(Number(b.dataset.conf) - draft.min_conf) < 0.001);
    b.onclick = () => { haptic(); draft.min_conf = Number(b.dataset.conf); renderSettings(); };
  });
}

function renderAccount() {
  const u = state.user || {};
  $('accName').textContent = u.name || 'Trader';
  $('accPlan').textContent = (u.plan || 'Free') + ' plan';
  $('avatar').textContent = (u.name || 'T').slice(0, 1).toUpperCase();
  $('accChat').textContent = u.chat || '—';
  $('accJoined').textContent = (u.joined || '').slice(0, 10) || '—';
  $('accAuto').textContent = u.enabled ? 'ON' : 'OFF';
  $('statReceived').textContent = u.received || 0;
  $('statSent').textContent = state.stats.sent || 0;
  $('statSymbols').textContent = (u.symbols || []).length;
  $('statConf').textContent = Math.round((u.min_conf || 0.58) * 100) + '%';
  $('toggleBtn').textContent = 'Auto: ' + (u.enabled ? 'ON' : 'OFF');
}

async function load(showSkeleton = false) {
  if (showSkeleton && !loaded) $('signalList').innerHTML = '<div class="skeleton"></div><div class="skeleton"></div>';
  try {
    const data = await api('/api/me', {});
    state = data; loaded = true;
    draft = { enabled: !!data.user.enabled, symbols: [...data.user.symbols], min_conf: data.user.min_conf };
    $('greeting').textContent = 'Welcome, ' + (data.user.name || 'Trader');
    $('statusPill').querySelector('span').textContent = 'Online';
    renderSignals(); renderSettings(); renderAccount();
  } catch (e) {
    $('statusPill').querySelector('span').textContent = 'Offline';
    if (!loaded) $('signalList').innerHTML = '<div class="empty">Could not reach the cloud service.<br>' + e.message + '</div>';
  }
}

async function save(btn) {
  if (btn) { btn.classList.add('loading'); btn.disabled = true; }
  try {
    const data = await api('/api/settings', draft);
    state.user = data.user;
    draft = { enabled: !!data.user.enabled, symbols: [...data.user.symbols], min_conf: data.user.min_conf };
    renderSettings(); renderAccount();
    haptic('medium'); toast('Settings saved');
  } catch (e) { toast('Save failed: ' + e.message); }
  if (btn) { btn.classList.remove('loading'); btn.disabled = false; }
}

document.querySelectorAll('.tabs button').forEach(b => b.onclick = () => {
  haptic();
  document.querySelectorAll('.tabs button').forEach(x => x.classList.toggle('active', x === b));
  document.querySelectorAll('.view').forEach(v => { v.hidden = v.id !== 'view-' + b.dataset.view; });
});

$('refreshBtn').onclick = () => { haptic(); load(); toast('Refreshed'); };
$('saveBtn').onclick = () => save($('saveBtn'));
$('toggleBtn').onclick = async () => { haptic(); draft.enabled = !draft.enabled; await save(); };
$('enabledToggle').onchange = e => { haptic(); draft.enabled = e.target.checked; };

load(true);
setInterval(() => { if (!document.hidden) load(); }, 10000);
