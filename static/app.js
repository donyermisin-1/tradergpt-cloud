'use strict';

const tg = window.Telegram?.WebApp;
const initData = tg?.initData || '';
const $ = id => document.getElementById(id);
let state = null, dirty = false, saving = false, busy = false, generation = 0;
let observedAt = 0, requestedAt = 0, timer;

if (tg) {
  tg.ready();
  try { tg.expand(); tg.setHeaderColor('#0b0b0a'); tg.setBackgroundColor('#0b0b0a'); } catch {}
}

function toast(message) {
  $('toast').textContent = message;
  $('toast').classList.add('show');
  clearTimeout(timer);
  timer = setTimeout(() => $('toast').classList.remove('show'), 3000);
}

async function api(path, body = {}) {
  const controller = new AbortController();
  const t = setTimeout(() => controller.abort(), 20000);
  try {
    const response = await fetch(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ initData, ...body }), cache: 'no-store', signal: controller.signal
    });
    if (response.status === 401) throw Error('Reopen the Mini App in Telegram.');
    if (response.status === 403) throw Error('This Telegram account is not authorized.');
    if (!response.ok) throw Error('Service unavailable. Try again shortly.');
    return await response.json();
  } finally { clearTimeout(t); }
}

function time(t) {
  return t ? new Date(t * 1000).toISOString().slice(11, 19) : '—';
}

function renderCheck(error) {
  const s = state?.evaluation;
  const age = (Date.now() - observedAt) / 1000;
  const elapsed = (Date.now() - requestedAt) / 1000;
  const connected = !!state && !error && age >= 0 && age <= 40 && elapsed >= 0;
  const valid = connected && s.valid && state.storage && state.server_time + elapsed < s.expires;
  const side = valid ? s.side : 0;
  $('outlook').textContent = side === 1 ? 'HIGHER' : side === -1 ? 'LOWER' : 'WAIT';
  $('outlook').className = 'outlook' + (side === 1 ? ' up' : side === -1 ? ' down' : '');
  $('statusPill').classList.toggle('ok', !!valid);
  $('status').textContent = !connected ? 'Offline' : valid ? 'Checked' : 'Waiting';
  $('reason').textContent = error || (!connected ? 'Refreshing status…' :
    state.server_time + elapsed >= s.expires ? 'Previous check expired. Waiting for the next one.' : s.reason);
  $('barTime').textContent = valid ? time(s.last_closed_at) : '—';
  $('checkTime').textContent = time(state?.latest_check);
  $('expires').textContent = valid ? time(s.expires) : '—';
  $('next').textContent = connected ? (state.next_scan <= state.server_time + elapsed
    ? 'Due now' : time(state.next_scan)) : '—';
  $('source').textContent = !connected ? '—' : 'OTCFeed' + (s.tier === 'preview' ? ' · Preview' : '');
}

function renderUser() {
  const u = state?.user;
  const writable = !!state && !state.read_only && state.storage;
  const enabled = u?.enabled;
  $('greeting').textContent = writable ? 'Welcome, ' + u.name : 'Cloud signals';
  $('accName').textContent = u?.name || 'Guest';
  $('accPlan').textContent = writable ? 'Telegram account' : 'Read-only';
  $('avatar').textContent = (u?.name || 'G').slice(0, 1).toUpperCase();
  $('accAuto').textContent = writable ? enabled ? 'ON' : 'OFF' : '—';
  $('received').textContent = writable ? u.received : '—';
  $('signals').textContent = state?.signals ?? '—';
  $('valid').textContent = state?.valid_checks ?? '—';
  $('checks').textContent = state?.checks ?? '—';
  $('joined').textContent = u?.joined || '—';
  $('settingsHint').textContent = writable ? 'Send me a Telegram alert when the rule indicates HIGHER or LOWER.' :
    'Open this app from the Telegram bot to change alerts.';
  const username = state?.bot_username || '';
  const start = state?.read_only && /^[a-zA-Z0-9_]{5,32}$/.test(username);
  if (start) $('startLink').href = 'https://t.me/' + username + '?start=otc';
  $('startLink').hidden = $('startHint').hidden = !start;
  $('toggleBtn').hidden = !!start;
  $('toggleBtn').textContent = writable ? 'Alerts: ' + (enabled ? 'ON' : 'OFF') : 'Read-only';
  for (const id of ['enabledToggle', 'saveBtn', 'toggleBtn']) $(id).disabled = !writable || saving;
  if (!dirty) $('enabledToggle').checked = !!enabled;
}

async function load(manual = false) {
  if (busy || saving) return;
  const id = ++generation, start = Date.now();
  busy = true;
  $('refreshBtn').disabled = true;
  try {
    const data = await api('/api/me');
    if (id !== generation) return;
    state = data; observedAt = Date.now(); requestedAt = start;
    renderUser(); renderCheck();
    if (manual) toast('Status refreshed');
  } catch (err) {
    if (id !== generation) return;
    state = null; dirty = false;
    renderUser(); renderCheck(err.message);
  } finally {
    busy = false;
    $('refreshBtn').disabled = false;
  }
}

async function save(enabled) {
  if (!state || state.read_only || saving) return;
  saving = true; generation++; renderUser();
  try {
    const data = await api('/api/settings', { enabled });
    state.user = data.user;
    toast(enabled ? 'Telegram alerts enabled' : 'Telegram alerts paused');
  } catch (err) { toast(err.message); }
  finally { dirty = false; saving = false; renderUser(); }
}

document.querySelectorAll('.tabs button').forEach(b => b.onclick = () => {
  document.querySelectorAll('.tabs button').forEach(x => x.classList.toggle('active', x === b));
  document.querySelectorAll('.view').forEach(v => { v.hidden = v.id !== 'view-' + b.dataset.view; });
});
$('refreshBtn').onclick = () => load(true);
$('saveBtn').onclick = () => save($('enabledToggle').checked);
$('toggleBtn').onclick = () => save(!state.user.enabled);
$('enabledToggle').onchange = () => { dirty = true; };
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) { if (state) renderCheck(); load(); }
});
setInterval(() => { if (!document.hidden) load(); }, 15000);
setInterval(() => { if (state && !document.hidden) renderCheck(); }, 1000);
load();
