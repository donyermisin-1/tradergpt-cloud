'use strict';

const tg = window.Telegram?.WebApp;
const signedLaunch = tg?.initData || '';
const $ = id => document.getElementById(id);
const tabs = [...document.querySelectorAll('.tabs button')];
const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)');
const barKey = 'tradergpt.otc.pin.v1';
const floatUrl = location.origin + '/app?pin=1';
let state, observedAt, requestedAt, observedMono, offline = false, sessionNote = '';
let busy = false, dirty = false, saving = '', generation = 0;
let signalsOnly = false, visibleRows = 12, listKey = '', latestKey = '';
let toastTimer, freshTimer, barPinned = false, floating = null, floatFailed = false;
let view = 'signals', lastTick = 0, lastPoll = 0, lastStatus = '';

if (tg) {
  try { tg.ready(); tg.expand(); } catch {}
  try { tg.setHeaderColor('#0e0f11'); tg.setBackgroundColor('#0e0f11'); } catch {}
  try { tg.setBottomBarColor('#151619'); } catch {}
}

function put(id, value) {
  const el = $(id);
  if (el.textContent !== String(value)) el.textContent = String(value);
}

function feedback(id, message) {
  put(id, message);
  $(id).hidden = !message;
}

function haptic(kind) {
  if (reduceMotion?.matches) return;
  try {
    if (tg?.isVersionAtLeast('6.1')) {
      if (kind === 'new') tg.HapticFeedback.notificationOccurred('success');
      else tg.HapticFeedback.selectionChanged();
    }
  } catch {}
}

function toast(message) {
  put('toast', message);
  $('toast').classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').classList.remove('show'), 3700);
}

async function api(path, body = {}, auth = sessionNote ? '' : signedLaunch) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ initData: auth, ...body }), cache: 'no-store',
      redirect: 'error', signal: controller.signal
    });
    if (response.status === 401 || response.status === 403) {
      const error = Error(response.status === 401
        ? 'Session expired. Reopen the Mini App in Telegram to change settings.'
        : 'This Telegram account can only view signals.');
      error.session = true;
      throw error;
    }
    if (!response.ok) throw Error('Service unavailable.');
    return await response.json();
  } finally { clearTimeout(timeout); }
}

function time(t, seconds = false) {
  return t ? new Date(t * 1000).toISOString().slice(11, seconds ? 19 : 16) : '—';
}

function stamp(t) {
  if (!t) return '—';
  const d = new Date(t * 1000);
  const mon = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ')[d.getUTCMonth()];
  return d.getUTCDate() + ' ' + mon + ' · ' + time(t);
}

function countdown(seconds) {
  const total = Math.max(0, Math.ceil(seconds));
  return [Math.floor(total / 60), total % 60].map(n => String(n).padStart(2, '0')).join(':');
}

function sideName(side) { return side === 1 ? 'HIGHER' : side === -1 ? 'LOWER' : 'WAIT'; }
function tone(side) { return side === 1 ? 'up' : side === -1 ? 'down' : 'wait'; }
function onScreen() { return !document.hidden || !!(floating && !floating.win.closed); }

// Conservative server time: include the full request duration so slow responses
// cannot extend the lifetime of a direction. Also tolerate suspension/clock jumps.
function snapshot() {
  const wall = Date.now();
  const monoAge = state ? (performance.now() - observedMono) / 1000 : 0;
  const now = state ? state.server_time + Math.max((wall - requestedAt) / 1000, monoAge) : wall / 1000;
  const connected = !!state && !offline && state.storage && wall >= observedAt &&
    wall - observedAt < 40000 && monoAge >= 0 && monoAge < 40;
  const s = state?.evaluation;
  const expired = connected && now >= s.expires;
  const valid = connected && !expired && s.valid && s.checked_at > 0 &&
    s.slot <= s.checked_at && s.checked_at <= now && s.expires === s.slot + 1800;
  const side = valid && (s.side === 1 || s.side === -1) ? s.side : 0;
  const pending = !state && !offline;
  const status = pending ? 'Connecting' : !connected ? 'Offline' : valid ? 'Checked' :
    expired || !s.checked_at || s.reason === 'Checking the new interval' ? 'Waiting' : 'No data';
  const reason = pending ? 'Fetching the latest check…' :
    !connected ? 'Can’t verify the current signal. Retrying…' :
    expired ? 'The last check expired. Waiting for a new one.' : s.reason;
  const target = !connected ? null : side ? s.expires : state.next_scan;
  const label = side ? 'Signal ends' : 'Next candle window';
  const clock = !target ? '—' : target <= now ? 'Due now' : countdown(target - now);
  return { now, connected, valid, side, status, reason, target, label, clock, pending };
}

function canWrite(snap = snapshot()) {
  return !!(snap.connected && !state.read_only && signedLaunch && !sessionNote);
}

function draw(snap = snapshot()) {
  const { now, connected, valid, side, status, reason, target, label, clock, pending } = snap;
  const s = state?.evaluation;
  const sideText = pending ? '—' : sideName(side);
  const accent = !connected || status === 'No data' ? 'muted' : tone(side);
  $('hero').dataset.tone = $('topBar').dataset.tone = accent;
  $('statusPill').classList.toggle('ok', !!valid);
  $('statusPill').classList.toggle('offline', status === 'Offline');
  put('status', status);
  put('context', pending ? 'Current signal' : !connected ? 'Offline' :
    side ? 'Active signal' : valid ? 'No signal' : status === 'No data' ? 'Check skipped' : 'Awaiting check');
  put('outlook', sideText);
  put('reason', reason);
  put('timeLabel', label);
  put('eta', target && target > now ? time(target) + ' UTC' : '');
  put('countdown', clock);
  const remaining = target ? Math.max(0, Math.min(1, (target - now) / 1800)) : 0;
  $('progress').setAttribute('stroke-dashoffset', (100 - remaining * 100).toFixed(2));
  put('barTime', valid ? time(s.last_closed_at, true) : '—');
  put('checkTime', state?.latest_check ? stamp(state.latest_check) + ' UTC' : '—');
  put('checkStamp', state?.latest_check ? time(state.latest_check, true) + ' UTC' : 'UTC');
  put('expires', side ? time(s.expires, true) : '—');
  put('next', connected ? state.next_scan <= now ? 'Due now' : time(state.next_scan) + ' UTC' : '—');
  put('source', connected ? 'OTCFeed' + (s.tier === 'preview' ? ' · Preview' : '') : '—');
  put('topSide', connected || pending ? sideText : 'OFFLINE');
  put('topLabel', connected ? label : status);
  put('topTime', clock);
  if (floating && !floating.win.closed) {
    const f = floating;
    f.win.document.body.dataset.tone = accent;
    f.side.textContent = connected || pending ? sideText : 'OFFLINE';
    f.note.textContent = reason;
    f.timer.textContent = target ? label + ' · ' + clock + ' · ' + time(target) + ' UTC' : status;
  }
  if (status !== lastStatus) {
    lastStatus = status;
    renderUser(snap);
  }
  renderTimers(snap);
  renderHistory(snap);
}

function isCurrent(row, snap) {
  return snap.side && row.slot === state.evaluation.slot && row.side === snap.side && row.expires > snap.now;
}

function marker(row, snap) {
  if (!row.directional) return row.valid ? 'No alert' : 'No data';
  if (row.expires <= snap.now) return 'Expired';
  return isCurrent(row, snap) ? 'Active' : 'Not live';
}

function itemText(row) {
  if (!row.directional) return 'WAIT';
  return row.side === 1 || row.side === -1 ? sideName(row.side) : 'Signal';
}

function make(doc, tag, value, cls = '') {
  const node = doc.createElement(tag);
  node.className = cls;
  node.textContent = value;
  return node;
}

function renderHistory(snap) {
  const rows = state?.history || [];
  const last = state?.last_signal;
  const active = !!(last && isCurrent(last, snap));
  const flag = last ? marker(last, snap) : '';
  const unknown = last && !last.side;
  put('lastSide', last ? unknown ? 'Signal issued' : itemText(last) :
    snap.pending ? 'Loading history…' : state ? 'No saved signal yet' : 'History unavailable');
  put('lastTime', last ? stamp(last.checked_at) + ' UTC' + (unknown ? ' · Direction not recorded' : active ? ' · Ends ' + time(last.expires) : '') :
    state ? rows.length + ' recent checks · View all' : 'Recent checks · UTC');
  feedback('lastFlag', flag);
  $('lastBtn').classList.toggle('active', active);
  $('lastBtn').dataset.tone = active ? tone(last.side) : 'muted';

  if (view !== 'history') return;
  const signals = rows.filter(r => r.directional);
  const shown = (signalsOnly ? signals : rows).slice(0, visibleRows);
  const key = [signalsOnly, visibleRows, snap.pending, snap.connected, state?.checks, snap.side,
    ...shown.map(row => [row.checked_at, row.side, row.reason, marker(row, snap)].join('/'))].join('|');
  if (listKey === key) return;
  listKey = key;
  put('historyNote', signals.length + ' signals in ' + rows.length + ' recent checks · UTC');
  put('allFilter', 'All checks (' + rows.length + ')');
  put('signalsFilter', 'Signals (' + signals.length + ')');
  const list = shown.map((row, i) => {
    const li = document.createElement('li');
    li.className = 'log';
    li.dataset.tone = !row.valid || !row.directional || !row.side ? 'muted' : tone(row.side);
    li.dataset.active = isCurrent(row, snap) ? 'yes' : 'no';
    li.style.setProperty('--delay', Math.min(i, 6) * 32 + 'ms');
    const date = stamp(row.checked_at) + (row.directional ? ' → ' + time(row.expires) : '') + ' UTC';
    li.append(make(document, 'span', '', 'dot'), make(document, 'strong', itemText(row)),
      make(document, 'span', marker(row, snap), 'tag'), make(document, 'time', date),
      make(document, 'small', row.reason));
    return li;
  });
  $('historyList').replaceChildren(...list);
  $('historyList').hidden = !shown.length;
  $('moreBtn').hidden = visibleRows >= (signalsOnly ? signals.length : rows.length);
  feedback('emptyHistory', shown.length ? '' : snap.pending ? 'Loading checks…' :
    !snap.connected ? 'Can’t refresh history right now.' : signalsOnly ? 'No signals in recent checks.' : 'No saved checks yet.');
}

function filter(signals) {
  signalsOnly = signals;
  visibleRows = 12;
  $('segments').style.setProperty('--index', Number(signals));
  $('allFilter').setAttribute('aria-pressed', String(!signals));
  $('signalsFilter').setAttribute('aria-pressed', String(signals));
  renderHistory(snapshot());
}

const deliveryNames = { accepted: 'Accepted', blocked: 'Bot blocked', failed: 'Not sent',
  limited: 'Rate limited', unconfirmed: 'Unconfirmed', pending: 'Sending…' };

function deliveryText(item) {
  return item ? (deliveryNames[item.status] || 'Unconfirmed') + '\n' + stamp(item.at) + ' UTC' : 'None yet';
}

function renderTimers(snap) {
  const u = state?.user;
  const ready = canWrite(snap) && !saving;
  const wait = Math.max(0, Math.ceil((u?.test_after || 0) - snap.now));
  const testing = saving === 'test';
  $('quickTest').disabled = $('testBtn').disabled = !ready || wait > 0;
  put('quickTest', testing ? 'Sending…' : wait ? 'Test · ' + wait + 's' : 'Test alert');
  put('testLabel', testing ? 'Sending…' : wait ? 'Test again in ' + wait + 's' : 'Send test alert');
  const pinWait = Math.max(0, Math.ceil((u?.pin_after || 0) - snap.now));
  $('chatToggle').disabled = !ready || u?.pin_status === 'pending' || (!u?.pinned && pinWait > 0);
  put('pinHint', !canWrite(snap) ? 'Reopen from the Telegram bot to manage the chat card.' :
    saving === 'pin' || u.pin_status === 'pending' ? 'Updating your Telegram chat…' :
    u.pinned ? u.pin_status === 'active' ? 'Updates after every check. Turn off to unpin.' :
    'Last update unconfirmed. Check the date on the card.' :
    pinWait ? 'Available again in ' + pinWait + 's.' :
    u.pin_status === 'missing' ? 'Card missing. Turn on to create a new one.' :
    'Pin one bot message and update it after each check, including WAIT.');
}

function renderUser(snap = snapshot()) {
  const u = state?.user;
  const writable = canWrite(snap);
  const signed = !!(state && signedLaunch && !state.read_only && !sessionNote);
  const readOnly = !!state?.read_only || !!sessionNote;
  const username = state?.bot_username || '';
  const hasBot = /^[a-zA-Z0-9_]{5,32}$/.test(username);
  const botUrl = 'https://t.me/' + username;
  if (hasBot) {
    $('startLink').href = botUrl + '?start=otc';
    $('openBot').href = botUrl;
  }
  $('startLink').hidden = !(readOnly && hasBot);
  $('openBot').hidden = !hasBot;
  $('toggleBtn').hidden = !$('startLink').hidden;
  $('quickTest').hidden = readOnly;
  const readHint = sessionNote || 'Open from the Telegram bot to change alerts.';
  feedback('banner', offline || (state && !snap.connected) ?
    (state ? 'Connection lost. No live signal. Showing saved history while reconnecting.' :
      'Connecting to Render. The first check can take a moment. Retrying automatically.') : sessionNote);
  put('accName', signed ? u.name : 'Guest');
  put('accPlan', signed ? 'Telegram account' : 'Read-only');
  put('avatar', signed ? Array.from(u.name || 'T')[0].toUpperCase() : 'G');
  put('accAuto', signed ? u.enabled ? 'ON' : 'OFF' : '—');
  put('alertText', saving === 'settings' ? 'Saving…' : signed ? 'Alerts: ' + (u.enabled ? 'ON' : 'OFF') : 'Alerts');
  $('toggleBtn').classList.toggle('on', !!(signed && u.enabled));
  $('toggleBtn').setAttribute('aria-pressed', String(!!(signed && u.enabled)));
  put('received', signed ? u.received : '—');
  put('signals', state?.signals ?? '—');
  put('valid', state?.valid_checks ?? '—');
  put('checks', state?.checks ?? '—');
  put('joined', signed ? u.joined || 'Not subscribed' : '—');
  put('deliveryStatus', signed ? deliveryText(u.delivery) : '—');
  put('testStatus', signed ? deliveryText(u.test) : '—');
  put('chatStatus', signed && u.pinned ? 'Chat on' : '');
  const lastAttempt = signed && u.delivery;
  put('deliveryHint', snap.pending ? 'Checking your connection…' : !snap.connected ? 'Reconnecting…' :
    !signed ? readHint : !u.enabled ? (lastAttempt?.status === 'blocked' || u.test?.status === 'blocked'
      ? 'Bot blocked. Unblock it, then send /start.' : 'Alerts are off. Enable them above.') :
    lastAttempt ? 'Last signal: ' + (deliveryNames[lastAttempt.status] || 'Unconfirmed') +
      ' · ' + time(lastAttempt.at) + ' UTC' :
    u.received ? u.received + ' signal alerts accepted' : 'No alerts confirmed yet. WAIT is silent.');
  put('settingsHint', signed ? 'Checks run in the cloud with the Mini App closed.' : readHint);
  $('enabledToggle').disabled = $('toggleBtn').disabled = !writable || !!saving;
  $('saveBtn').disabled = !writable || !!saving || !dirty;
  put('saveBtn', saving === 'settings' ? 'Saving…' : 'Save preferences');
  if (!dirty) $('enabledToggle').checked = !!(signed && u.enabled);
  if (saving !== 'pin') $('chatToggle').checked = !!(signed && u.pinned);
  $('pinMark').hidden = !(barPinned || (signed && u.pinned) || floating);
  renderTimers(snap);
}

function loseSession(message) {
  sessionNote = message;
  dirty = false;
  feedback('testFeedback', '');
  if (state) { state.read_only = true; state.user = {}; }
}

async function load(manual = false) {
  if (busy || saving) return;
  const id = ++generation;
  lastPoll = Date.now();
  let start = lastPoll;
  busy = true;
  $('refreshBtn').disabled = true;
  try {
    let data;
    try { data = await api('/api/me'); }
    catch (err) {
      if (id !== generation || !err.session || !signedLaunch || sessionNote) throw err;
      loseSession(err.message);
      start = Date.now();
      data = await api('/api/me', {}, '');
    }
    if (id !== generation) return;
    if (!data.evaluation || !data.storage || !Number.isFinite(data.server_time) ||
        data.symbol !== 'EUR/USD OTC' || !Array.isArray(data.history)) throw Error('Status not ready');
    state = data;
    observedAt = Date.now();
    requestedAt = start;
    observedMono = performance.now();
    offline = false;
    const snap = snapshot();
    renderUser(snap);
    draw(snap);
    const key = state.history[0]?.checked_at;
    if (latestKey && key && key !== latestKey && snap.connected) {
      $('hero').classList.add('fresh');
      clearTimeout(freshTimer);
      freshTimer = setTimeout(() => $('hero').classList.remove('fresh'), 1350);
      if (snap.side) {
        haptic('new');
        toast('New signal · ' + sideName(snap.side) + ' · Ends ' + time(state.evaluation.expires) + ' UTC');
      }
    } else if (manual) toast('Status refreshed');
    if (key) latestKey = key;
  } catch {
    if (id !== generation) return;
    offline = true;
    renderUser();
    draw();
    if (manual) toast('Can’t refresh. Retrying automatically.');
  } finally {
    busy = false;
    $('refreshBtn').disabled = false;
  }
}

async function change(action, body = {}) {
  if (!canWrite() || saving) return;
  saving = action;
  generation++;
  renderUser();
  if (action === 'pin') feedback('pinFeedback', '');
  if (action === 'test') feedback('testFeedback', '');
  let notice, reload = false;
  try {
    const data = await api('/api/' + action, body);
    state.user = data.user;
    if (action === 'settings' && data.ok) dirty = false;
    if (data.ok) haptic('select');
    notice = data.notice;
  } catch (err) {
    if (err.session) loseSession(err.message);
    notice = err.session ? err.message : 'Not confirmed. Check your chat or refresh before retrying.';
    reload = true;
  } finally {
    saving = '';
    renderUser();
  }
  if (action === 'test') feedback('testFeedback', notice);
  if (action === 'pin' && $('pinSheet').open) feedback('pinFeedback', notice);
  else toast(notice);
  if (reload) await load();
}

function setBackButton() {
  if (!signedLaunch) return;
  try {
    if (tg.isVersionAtLeast('6.1')) {
      if ($('pinSheet').open || view !== 'signals') tg.BackButton.show();
      else tg.BackButton.hide();
    }
  } catch {}
}

function navigate(name) {
  const index = tabs.findIndex(b => b.dataset.view === name);
  if (index < 0) return;
  view = name;
  tabs.forEach((b, i) => {
    if (i === index) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
    $('view-' + b.dataset.view).hidden = i !== index;
  });
  document.querySelector('.tabs').style.setProperty('--index', index);
  if (view === 'history') renderHistory(snapshot());
  window.scrollTo(0, 0);
  haptic('select');
  setBackButton();
}

function setBar(enabled, persist = true) {
  barPinned = enabled;
  $('head').classList.toggle('sticky', enabled);
  $('brandBar').hidden = enabled;
  $('topBar').hidden = !enabled;
  $('barToggle').checked = enabled;
  if (persist) {
    try { window.localStorage.setItem(barKey, enabled ? '1' : '0'); } catch {}
    haptic('select');
  }
  renderUser();
  draw();
}

function floatOptions() {
  const supported = !!(window.isSecureContext && window.documentPictureInPicture?.requestWindow);
  const launchedHere = !!signedLaunch || !!(tg?.platform && tg.platform !== 'unknown');
  $('floatBtn').hidden = !supported;
  $('browserLink').hidden = !launchedHere || (supported && !floatFailed);
  $('browserLink').href = floatUrl;
  put('floatBtn', floating ? 'Close floating window' : 'Open floating window');
  put('floatHint', floating ? 'Keep this tab open. Close the floating window to stop.' :
    floatFailed ? 'Window unavailable here. Try the public app in a supported desktop browser.' :
    supported ? 'Open a small signal window above other apps. Keep this tab open.' :
    launchedHere ? 'Telegram can’t force an overlay here. Open the public app in a supported desktop browser for a floating window.' :
    'No floating window support here. Try a compatible desktop browser or use the pinned bar.');
}

function openSheet() {
  const dialog = $('pinSheet');
  feedback('pinFeedback', '');
  floatOptions();
  renderUser();
  if (!dialog.open) {
    if (dialog.showModal) dialog.showModal();
    else dialog.setAttribute('open', '');
    document.body.classList.add('modal');
  }
  setBackButton();
}

function closeSheet() {
  const dialog = $('pinSheet');
  if (dialog.open && dialog.close) dialog.close();
  else dialog.removeAttribute('open');
  document.body.classList.remove('modal');
  setBackButton();
}

async function toggleFloat() {
  if (floating) { floating.win.close(); return; }
  let win;
  try {
    // Must run in the original user activation. No Telegram data, SDK or
    // account UI is cloned into the always-on-top window.
    win = await window.documentPictureInPicture.requestWindow({width: 342, height: 182});
    const doc = win.document;
    doc.title = 'EUR/USD OTC';
    const sheet = doc.createElement('link');
    sheet.rel = 'stylesheet';
    sheet.href = $('theme').href;
    doc.head.append(sheet);
    doc.body.className = 'pip';
    const side = make(doc, 'strong', '—');
    const note = make(doc, 'p', '');
    const timer = make(doc, 'span', '', 'timer');
    doc.body.append(make(doc, 'h1', 'EUR/USD OTC · 30m'), side, note, timer);
    const interval = win.setInterval(pulse, 1000);
    floating = { win, side, note, timer };
    win.addEventListener('pagehide', () => {
      win.clearInterval(interval);
      if (floating?.win === win) floating = null;
      floatOptions();
      renderUser();
    }, { once: true });
    floatFailed = false;
    draw();
    closeSheet();
  } catch {
    if (win) win.close();
    floating = null;
    floatFailed = true;
  }
  floatOptions();
  renderUser();
}

function pulse() {
  const now = Date.now();
  if (!onScreen() || (now >= lastTick && now - lastTick < 800)) return;
  lastTick = now;
  draw();
  if (now < lastPoll || now - lastPoll >= 15000) load();
}

tabs.forEach(b => { b.onclick = () => navigate(b.dataset.view); });
$('refreshBtn').onclick = () => load(true);
$('historyBtn').onclick = () => { filter(false); navigate('history'); };
$('lastBtn').onclick = () => { filter(true); navigate('history'); };
$('allFilter').onclick = () => filter(false);
$('signalsFilter').onclick = () => filter(true);
$('moreBtn').onclick = () => { visibleRows += 12; renderHistory(snapshot()); };
$('enabledToggle').onchange = () => {
  dirty = $('enabledToggle').checked !== state?.user.enabled;
  renderUser();
};
$('saveBtn').onclick = () => change('settings', { enabled: $('enabledToggle').checked });
$('toggleBtn').onclick = () => change('settings', { enabled: !state.user.enabled });
$('testBtn').onclick = $('quickTest').onclick = () => change('test');
$('pinBtn').onclick = $('pinSettings').onclick = openSheet;
$('closeSheet').onclick = $('doneBtn').onclick = closeSheet;
$('pinSheet').addEventListener('cancel', event => { event.preventDefault(); closeSheet(); });
$('pinSheet').onclick = event => {
  if (event.target === $('pinSheet') && event.clientY < $('pinSheet').getBoundingClientRect().top) closeSheet();
};
$('barToggle').onchange = () => setBar($('barToggle').checked);
$('chatToggle').onchange = () => change('pin', { enabled: $('chatToggle').checked });
$('topJump').onclick = () => { navigate('signals'); load(); };
$('topClose').onclick = () => { setBar(false); toast('Mini App bar unpinned'); };
$('floatBtn').onclick = toggleFloat;
$('browserLink').onclick = event => {
  if (!tg?.openLink) return;
  try { tg.openLink(floatUrl); event.preventDefault(); } catch {}
};
for (const id of ['startLink', 'openBot']) {
  $(id).onclick = event => {
    if (!signedLaunch || !tg?.openTelegramLink) return;
    try { tg.openTelegramLink($(id).href); event.preventDefault(); } catch {}
  };
}

function resume() {
  if (!onScreen()) return;
  draw();
  load();
}
document.addEventListener('visibilitychange', resume);
window.addEventListener('pageshow', event => { if (event.persisted) resume(); });
window.addEventListener('online', resume);
window.addEventListener('offline', () => { offline = true; draw(); });
try {
  if (signedLaunch && tg?.isVersionAtLeast('6.1')) {
    tg.BackButton.onClick(() => $('pinSheet').open ? closeSheet() : navigate('signals'));
    tg.onEvent('activated', resume);
  }
} catch {}
try { barPinned = window.localStorage.getItem(barKey) === '1'; } catch {}
setBar(barPinned, false);
if (new URLSearchParams(location.search).get('pin') === '1') openSheet();
setInterval(pulse, 1000);
load();
