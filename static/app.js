'use strict';

const tg = window.Telegram?.WebApp;
const signedLaunch = tg?.initData || '';
const $ = id => document.getElementById(id);
const tabs = [...document.querySelectorAll('.tabs button')];
const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)');
const barKey = 'tradergpt.otc.pin.v1';
const cardsKey = 'tradergpt.otc.largeCards.v1';
const modeKey = 'tradergpt.otc.accountMode.v1';
const charts = createCharts($);
const vibrationKey = 'tradergpt.otc.vibration.v1';
let view = 'signals', dialog = null, selected = null, filter = 0, visibleRows = 12;
let user = null, storage = false, watchUntil = 0, saving = '', version = 0;
let rows = [], lastID = 0, rowKey = '', moveKey = '', currentID = 0;
let blocked = false, pageActive = tg?.isActive !== false, away = false, offline = false;
let barPinned = false, vibration = true, glow, toastTimer, lastAccountPoll = 0, loading = false;
let watchServerTime = 0, fullCalls = true, stageID = 0;
let lastPaint = '', scoreKey = '', receivedBotScore = false, expiryTimer;
let accountMode = 'demo';

if (tg) {
  try { tg.ready(); tg.expand(); } catch {}
  try { tg.setHeaderColor('#000000'); tg.setBackgroundColor('#000000'); } catch {}
  try { tg.setBottomBarColor('#000000'); } catch {}
}

function put(id, value) {
  const el = $(id);
  if (el.textContent !== String(value)) el.textContent = String(value);
}

function feedback(id, text) {
  put(id, text);
  $(id).hidden = !text;
}

function make(tag, text, cls) {
  const el = document.createElement(tag);
  el.textContent = text;
  el.className = cls || '';
  return el;
}

function haptic() {
  if (!vibration || reduceMotion?.matches || document.hidden) return;
  try { tg.HapticFeedback.notificationOccurred('success'); } catch {}
}

function toast(message) {
  put('toast', message);
  $('toast').classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').classList.remove('show'), 3200);
}

function clock(ms) { return ms ? new Date(ms).toISOString().slice(11,19) : '—'; }
function date(ms) { return new Date(ms).toISOString().slice(0,10); }
function span(c) { return clock(c.issued_ms) + ' → ' + clock(c.expires_ms) + ' UTC'; }
function sideName(c) { return c.side === 1 ? 'HIGHER' : 'LOWER'; }
function tone(c) { return c.side === 1 ? 'up' : 'down'; }
function label(c) { return (c.side === 1 ? '↗ ' : '↘ ') + sideName(c); }
function current(c, snap) { return !!c && c.issued_ms === snap.call?.issued_ms && c.side === snap.call.side; }
function isWatching(now) { return watchUntil > now; }

function resultOf(c) {
  if (!c) return '';
  if (c.result === 'skipped' && c.offset_ms === null) return 'Skipped';
  if (!Number.isInteger(c.offset_ms) || Math.abs(c.offset_ms) > 1000) return '';
  return c.result === 'win' ? 'Win' : c.result === 'loss' ? 'Loss' : c.result === 'tie' ? 'Tie' : '';
}

function resultDetail(c, active) {
  if (active) return 'Pending';
  const result = resultOf(c);
  if (!result) return 'Not scored yet';
  if (result === 'Skipped') return 'Skipped · Incomplete data';
  const offset = c.offset_ms;
  return result + (offset === 0 ? ' · At expiry' :
    ' · Sample ' + Math.abs(offset) + ' ms ' + (offset < 0 ? 'before' : 'after') + ' expiry');
}

// Use only the server's aggregate. A reload, mode switch, second viewer or
// a repeated WebSocket response must never create a new win or loss.
function showScore(score) {
  const valid = score && ['wins','losses','ties','skipped'].every(k =>
    Number.isSafeInteger(score[k]) && score[k] >= 0 && score[k] < 1e9) &&
    typeof score.pending === 'boolean' && ['total','session','cached'].includes(score.scope) &&
    (score.since_ms === null || (Number.isSafeInteger(score.since_ms) &&
      score.since_ms > 0 && score.since_ms < 9e12));
  const s = valid ? score : null;
  const key = s ? [s.wins,s.losses,s.ties,s.skipped,s.pending,s.scope,s.since_ms].join('/') : 'missing';
  if (scoreKey === key) return;
  scoreKey = key;
  const n = s ? s.wins + s.losses : 0;
  const count = v => v == null ? '—' : v.toLocaleString('en-US');
  const wins = count(s?.wins), losses = count(s?.losses);
  const rate = n ? (Math.round(1000*s.wins/n)/10).toFixed(1) + '%' : '—';
  receivedBotScore = !!s;
  const w = wins + (s?.wins === 1 ? ' win' : ' wins'), l = losses + (s?.losses === 1 ? ' loss' : ' losses');
  for (const [id,value] of [['scoreWins',wins],['scoreLosses',losses],['scoreRate',rate]]) {
    put(id,value);
    $(id).dataset.long = value.length > 6 ? 'yes' : 'no';
  }
  $('scoreBtn').setAttribute('aria-label', s ? 'Signal score: ' + w + ', ' + l +
    (n ? ', estimated win rate ' + rate : ', no decisions yet') + '. Show details.' : 'Signal score unavailable');
  put('scorePercent',rate);
  put('scoreDecided',n ? count(n) + ' decided' : s ? 'No decisions yet' : 'Unavailable');
  $('scoreMeter').dataset.ready = n ? 'yes' : 'no';
  $('scoreMeter').style.setProperty('--win',n ? rate : '0%');
  put('winDetail',w);put('lossDetail',l);
  put('scoreTies',count(s?.ties));put('scoreSkipped',count(s?.skipped));
  put('scorePending',s ? Number(s.pending) : '—');
  let scope = !s ? 'Score unavailable' : s.scope === 'session' ? 'This Render session only' :
    s.scope === 'cached' ? 'Cached totals · Sync unavailable' : 'All tracked signals';
  if (s?.since_ms) scope += ' · Since ' + date(s.since_ms) + ' ' + clock(s.since_ms).slice(0,5) + ' UTC';
  put('scoreSince',scope);
}

const journal = createJournal();
const floating = createFloat({
  desktop:tg?.platform === 'tdesktop',
  change:() => { floatOptions(); presence(); },
  tick:pulse
});
const client = createLiveClient(signedLaunch, onUpdate, deny);

function onUpdate(data) {
  if (data) {
    if (data.history) {
      rows = data.history;
      lastID = rows[0]?.issued_ms || 0;
    } else if (data.last_result && rows.length && data.last_result.issued_ms === lastID &&
               data.last_result.side === rows[0].side && resultOf(data.last_result)) {
      rows[0] = {...rows[0], result:data.last_result.result, offset_ms:data.last_result.offset_ms};
    }
    if (selected) selected = rows.find(c => c.issued_ms === selected.issued_ms) || selected;
    showScore(data.score);
    if (data.server_ms >= watchServerTime) {
      watchUntil = data.watch_until_ms || 0;
      watchServerTime = data.server_ms;
    }
    put('signals', data.signals);
    put('checks', data.checks);
    put('samples', data.samples);
    put('source', data.source === 'stream' ? 'OTCFeed · Stream' :
      data.source === 'preview' ? 'OTCFeed · Preview' : 'OTCFeed · Sampled');
    put('feedNote', (data.source === 'stream' ?
      'Render reads live price updates from the OTCFeed stream.' :
      'Render samples the changing price of the current minute from OTCFeed, not a tick-by-tick stream.') +
      ' Samples and Telegram delivery can lag behind your broker.');
  }
  draw();
}

// One market feed, two independent personal logs. Never restart or retime a call.
function setAccountMode(mode, persist = true) {
  if (!signedLaunch || blocked || journal.busy() || (persist && mode === accountMode)) return;
  accountMode = mode === 'real' ? 'real' : 'demo';
  const isReal = accountMode === 'real';
  const title = isReal ? 'Real' : 'Demo';
  document.body.dataset.accountMode = accountMode;
  $('demoMode').setAttribute('aria-pressed', String(!isReal));
  $('realMode').setAttribute('aria-pressed', String(isReal));
  put('modeLabel', title.toUpperCase());
  put('modeStage', title);
  journal.switchMode();
  if (!persist) return;
  let notice = title + ' view · Switch balances in Pocket Option.';
  try { window.localStorage.setItem(modeKey, accountMode); }
  catch { notice = title + ' view for this session only. Pocket Option is unchanged.'; }
  if (view!=='trades') toast(notice);
  draw();
}

function deny(status) {
  blocked = true;
  journal.lock();
  client.stop();
  user = null;
  rows = [];
  closeSheet();
  hideSignal();
  floating.close();
  $('alertBtn').hidden = true;
  $('desk').hidden = $('tabs').hidden = $('topBar').hidden = true;
  $('brandBar').hidden = $('launch').hidden = false;
  $('refreshBtn').hidden = true;
  feedback('banner','');
  put('status', 'Telegram');
  $('statusPill').classList.remove('ok');
  put('launchHint', status === 403 ? 'This Telegram account is not allowed to open this scanner.' :
    'Close this view and open Scan 5s again from the Telegram bot.');
}

function hideSignal() {
  if (!stageID) return;
  stageID = 0;
  $('signalStage').hidden = true;
  document.body.classList.remove('showingCall');
  setBackButton();
}

function showSignal(c) {
  if (!fullCalls || dialog || view !== 'signals' || document.hidden || !pageActive || away) return;
  stageID = c.issued_ms;
  $('signalStage').dataset.tone = tone(c);
  put('signalWord', sideName(c));
  put('signalTime', span(c));
  put('signalReason', c.reason);
  $('signalCard').setAttribute('aria-label', sideName(c) + ', ' + span(c) + '. Return to scanner.');
  $('signalStage').hidden = false;
  document.body.classList.add('showingCall');
  setBackButton();
}

// Input events paint immediately. Clock ticks only need to update the
// interface if freshness, call, or control availability actually changed.
function clockKey(snap) {
  return [snap.phase, snap.call?.issued_ms, isWatching(snap.now),
    user?.test_after * 1000 > snap.now, user?.pin_after * 1000 > snap.now,
    floating.active()].join('/');
}

function draw(snap = client.snapshot()) {
  clearTimeout(expiryTimer);
  if (!signedLaunch || blocked) return;
  lastPaint = clockKey(snap);
  // Don't rely on the background interval to remove a live direction.
  const until = Math.min(snap.fresh_until_ms || Infinity, snap.call?.expires_ms || Infinity);
  if (until > snap.now && Number.isFinite(until))
    expiryTimer = setTimeout(pulse, Math.ceil(until - snap.now));
  const c = snap.call;
  if (receivedBotScore && !snap.score && scoreKey !== 'stale') {
    // Keep confirmed totals readable after a disconnect, not an endlessly
    // pending result. An identical frame on reconnect restores the labels.
    scoreKey = 'stale';
    put('scoreSince','Last received score · Waiting for an update');
    put('scorePending','—');
  }
  const live = ['signal','scanning','warming'].includes(snap.phase);
  const status = ({idle:'Paused', connecting:'Connecting', warming:'Starting', scanning:'Live',
    signal:'Live', delayed:'Delayed', limited:'Feed limit', blocked:'Feed locked', offline:'Offline'})[snap.phase] || 'Checking';
  const title = c ? sideName(c) : live ? 'Analyzing…' :
    snap.phase === 'connecting' ? 'Starting' : snap.phase === 'idle' ? 'Paused' : 'No data';
  const accent = c ? tone(c) : live || snap.phase === 'connecting' ? 'wait' : 'muted';
  const reason = snap.reason || (snap.phase === 'idle' ? 'Return to resume scanning.' :
    snap.phase === 'connecting' ? 'Connecting to the price feed…' : 'Connection interrupted. Retrying…');
  const ts = c ? span(c) : live && snap.sample_ms ? clock(snap.sample_ms) + ' UTC' : '—';
  $('hero').dataset.tone = $('topBar').dataset.tone = accent;
  $('hero').dataset.phase = snap.phase;
  $('statusPill').classList.toggle('ok', live);
  $('statusPill').classList.toggle('offline', !live && snap.phase !== 'connecting');
  put('status', status);
  $('refreshBtn').classList.toggle('busy',snap.phase === 'connecting');
  put('context', c ? '5-second signal' : live ? 'Next 5 seconds' : status);
  put('outlook', title);
  put('reason', reason);
  put('timeLabel', c ? 'Signal window' : 'Latest sample');
  put('timeValue', ts);
  put('topSide', c ? label(c) : title);
  put('topLabel', c ? 'Ends · UTC' : status);
  put('topTime', c ? clock(c.expires_ms) : live ? clock(snap.sample_ms) : '—');
  if (stageID && (stageID !== c?.issued_ms || document.hidden || !pageActive || dialog || view !== 'signals')) hideSignal();
  if (c && c.issued_ms !== currentID) {
    showSignal(c);
    currentID = c.issued_ms;
    $('hero').classList.add('fresh');
    clearTimeout(glow);
    glow = setTimeout(() => $('hero').classList.remove('fresh'), 1100);
    if (snap.now - c.issued_ms < 1700) haptic();
  }
  const trace = live ? snap.trace || [] : [];
  charts(trace);
  const moves = live ? snap.moves || [] : [];
  const key = moves.join(',') + ':' + snap.phase;
  if (moveKey !== key) {
    moveKey = key;
    const els = moves.map(x => {
      const item = make('span',x > 0 ? '↗' : x < 0 ? '↘' : '–');
      item.dataset.tone = x > 0 ? 'up' : x < 0 ? 'down' : 'muted';
      return item;
    });
    const names = moves.map(m => m === 1 ? 'up' : m === -1 ? 'down' : 'flat');
    $('moves').setAttribute('aria-label', names.length ? names.join(', ') : 'No recent moves');
    $('moves').replaceChildren(...(els.length ? els : [make('small', live ? 'Reading fresh samples…' : 'No current movement')]));
  }
  put('sampleInfo', live ? (trace.length > 1 ? trace.length + ' samples' : 'Collecting') : status);
  const last = rows[0];
  const lastIsLive = current(last, snap);
  // Bot results belong in signal history only. Watching isn't a trade.
  $('lastBtn').disabled = !last;
  $('lastBtn').dataset.tone = lastIsLive ? tone(last) : 'muted';
  $('lastBtn').classList.toggle('active', lastIsLive);
  put('lastSide', last ? label(last) : 'None yet');
  put('lastTime', last ? clock(last.issued_ms) + ' UTC' : '');
  $('lastBtn').setAttribute('aria-label',last ? 'Review ' + label(last) + ' · ' + span(last) +
    (lastIsLive ? ' · Live' : ' · Past signal') : 'No signal yet');
  feedback('lastFlag',last ? lastIsLive ? 'Live' : 'Past' : '');
  if (dialog === 'detailSheet' && selected) {
    const active = current(selected, snap);
    $('review').dataset.tone = active ? tone(selected) : 'muted';
    put('detailState', active ? 'Live call' : 'Past call · not live');
    $('detailResult').dataset.result = active ? '' : resultOf(selected).toLowerCase();
    put('detailResult', resultDetail(selected,active));
  }
  if (view === 'history') renderHistory(snap);
  const personal = journal.render({live,status,call:c,accent});
  floating.render({
    id:c?.issued_ms, side: c ? label(c) : title, tone:accent,
    time:c ? ts : live ? 'Updated ' + ts : status,
    last:last ? {side:label(last), tone:lastIsLive ? tone(last) : 'muted', time:span(last), active:lastIsLive} : null,
    mode: accountMode, score: personal
  });
  drawUser(snap.now);
}

function renderHistory(snap) {
  const key = [lastID, rows.length, resultOf(rows[0]), snap.call?.issued_ms, filter, visibleRows].join('/');
  if (key === rowKey) return;
  rowKey = key;
  const list = rows.filter(c => !filter || c.side === filter);
  put('historyNote', list.length + ' calls · EUR/USD OTC · 5s · UTC');
  const nodes = list.slice(0,visibleRows).map((c,i) => {
    const active = current(c, snap);
    const item = make('li','');
    const btn = make('button','', 'log');
    btn.dataset.tone = tone(c);
    btn.dataset.active = active ? 'yes' : 'no';
    btn.style.setProperty('--delay', Math.min(i,5)*20 + 'ms');
    const result = active ? '' : resultOf(c);
    const badge = make('span',active ? 'Live' : result || 'Past','tag');
    badge.dataset.result = result.toLowerCase();
    btn.append(make('span','','dot'), make('strong',label(c)), badge,
      make('time',date(c.issued_ms).slice(5) + ' · ' + span(c)),make('small',c.reason));
    btn.onclick = () => review(c);
    item.append(btn);
    return item;
  });
  $('historyList').replaceChildren(...nodes);
  $('historyList').hidden = !nodes.length;
  $('moreBtn').hidden = list.length <= visibleRows;
  feedback('emptyHistory', list.length ? '' : filter ? 'No matching calls yet.' : 'No signals in this Render session yet.');
}

function setFilter(n) {
  filter = n;
  visibleRows = 12;
  const index = [0,1,-1].indexOf(n);
  $('segments').style.setProperty('--index',index);
  ['allFilter','upFilter','downFilter'].forEach((id,i) => $(id).setAttribute('aria-pressed',String(index === i)));
  renderHistory(client.snapshot());
}

function review(c) {
  if (!c) return;
  selected = c;
  $('review').dataset.side = tone(c);
  put('detailSide',sideName(c));
  put('detailReason',c.reason);
  put('detailStart',date(c.issued_ms) + ' · ' + clock(c.issued_ms) + ' UTC');
  put('detailEnd',clock(c.expires_ms) + ' UTC');
  showSheet('detailSheet');
  draw();
}

function drawUser(now) {
  const watching = isWatching(now);
  const writable = user && storage && !saving && !blocked;
  const testWait = !!user?.test_after && user.test_after * 1000 > now;
  const pinWait = !!user?.pin_after && user.pin_after * 1000 > now;
  const pinned = !!user?.pinned;
  $('chatToggle').disabled = !writable || user?.pin_status === 'pending' || (!pinned && pinWait);
  if (saving !== 'pin') $('chatToggle').checked = pinned;
  $('testBtn').disabled = !writable || testWait;
  $('watchBtn').disabled = !!saving || (!watching && !writable);
  put('testBtn', saving === 'test' ? 'Sending…' : testWait ? 'Test sent · one per minute' : 'Send test notification');
  put('pinHint', !storage ? 'Checking your Telegram settings…' :
    pinned ? 'Your private card shows signals and your win rates.' :
    pinWait ? 'Wait briefly before pinning again.' : 'Show signals and personal win rates on one private card.');
  put('alertText',watching ? 'Banners on' : 'Banners');
  put('alertStatus',watching ? 'On' : 'Off');
  put('watchHint',watching ? 'Active until ' + clock(watchUntil) + ' UTC · /quiet to stop.' :
    !storage ? 'Connecting to saved settings…' : 'Off · Your scanner works without banners.');
  put('watchBtn',saving === 'watch' ? 'Updating…' : watching ? 'Stop banners' : 'Start banners · 5 min');
  $('alertBtn').classList.toggle('on', watching);
  $('displayBtn').classList.toggle('pinned',barPinned || pinned);
  floatOptions();
  put('sessionName',user?.name ? user.name + ' · Telegram' : 'Telegram Mini App');
}

async function api(path, fields = {}) {
  const controller = new AbortController();
  const token = setTimeout(() => controller.abort(), 15000);
  try {
    const r = await fetch('/api/' + path, {method:'POST', cache:'no-store', redirect:'error',
      headers:{'Content-Type':'application/json'}, signal:controller.signal,
      body:JSON.stringify({initData:signedLaunch,...fields})});
    if (r.status === 401 || r.status === 403) {
      const e = Error('Reopen the Mini App from Telegram to change settings.');
      e.auth = r.status;
      throw e;
    }
    if (path === 'trades' && r.status === 409) return {...await r.json(),conflict:true};
    if (!r.ok) throw Error('Settings unavailable. Try again shortly.');
    return await r.json();
  } finally { clearTimeout(token); }
}

async function account() {
  if (loading || saving || journal.busy() || !signedLaunch || blocked) return;
  loading = true;
  const id = version;
  lastAccountPoll = Date.now();
  try {
    const data = await api('me');
    if (id !== version || blocked) return;
    user = data.user;
    storage = !!data.storage;
    journal.receive(data);
    if (data.server_ms >= watchServerTime) {
      watchServerTime = data.server_ms;
      watchUntil = data.watch_until_ms || 0;
    }
    feedback('banner', storage ? '' : 'Saved settings unavailable. Live scanning is independent.');
  } catch (e) {
    if (id !== version || blocked) return;
    if (e.auth) { deny(e.auth); return; }
    storage = false;
    journal.receive(null);
    feedback('banner','Cannot refresh settings. Retrying automatically.');
  } finally {
    loading = false;
    draw();
  }
}

async function action(kind, fields = {}) {
  if (!signedLaunch || saving || journal.busy() || blocked || (!storage && !(kind === 'watch' && !fields.enabled))) return;
  saving = kind;
  version++;
  const output = kind === 'pin' ? 'pinFeedback' : 'alertFeedback';
  feedback(output,'');
  draw();
  let notice;
  try {
    const result = await api(kind, fields);
    if (blocked) return;
    user = result.user;
    if (kind === 'watch') {
      watchUntil = result.watch_until_ms || 0;
      watchServerTime = result.server_ms || client.snapshot().now;
    }
    notice = result.notice;
  } catch (e) {
    notice = e.auth ? e.message : 'Not confirmed. Check Telegram before retrying.';
    lastAccountPoll = 0;
  } finally {
    saving = '';
    draw();
  }
  if (dialog === (kind === 'pin' ? 'pinSheet' : 'alertSheet')) feedback(output,notice);
  else toast(notice);
}

function setBackButton() {
  if (!signedLaunch) return;
  try {
    if (dialog || stageID || view !== 'signals') tg.BackButton.show();
    else tg.BackButton.hide();
  } catch {}
}

function navigate(name) {
  const index = tabs.findIndex(el => el.dataset.view === name);
  if (index < 0 || !signedLaunch || blocked) return;
  hideSignal();
  view = name;
  tabs.forEach((el,i) => {
    if (i === index) el.setAttribute('aria-current','page');
    else el.removeAttribute('aria-current');
    $('view-' + el.dataset.view).hidden = i !== index;
  });
  $('tabs').style.setProperty('--index',index);
  window.scrollTo(0,0);
  if (name==='trades' && journal.shouldRefresh()) account();
  setBackButton();
  draw();
}

function setBar(enabled, persist = true) {
  barPinned = enabled;
  $('head').classList.toggle('sticky',enabled);
  $('brandBar').hidden = enabled;
  $('topBar').hidden = !enabled;
  $('barToggle').checked = enabled;
  if (persist) {
    try { window.localStorage.setItem(barKey,enabled ? '1' : '0'); } catch {}
  }
  draw();
}

function floatOptions() {
  const opts = floating.options();
  put('floatHint', opts.help);
  $('floatBtn').hidden = !opts.supported && !opts.active;
  $('pinBtn').disabled = $('tradesPin').disabled = $('floatBtn').disabled = opts.starting;
  $('tradesPin').setAttribute('aria-pressed',String(opts.active));
  const pinTitle = opts.active ? 'Close floating signal' : 'Always on Top';
  $('tradesPin').setAttribute('aria-label',pinTitle);
  $('tradesPin').setAttribute('title',pinTitle);
  put('floatBtn',opts.active ? 'Close floating signal' : opts.starting ? 'Opening…' :
    opts.retry ? 'Try picture-in-picture again' : 'Open floating signal');
  put('floatLabel',opts.active ? 'Close floating signal' : opts.starting ? 'Opening…' :
    opts.supported ? 'Always on Top' : 'Always on Top options');
  $('pinBtn').setAttribute('aria-pressed', String(opts.active));
  $('pinBtn').setAttribute('aria-haspopup', opts.supported || opts.active ? 'false' : 'dialog');
  $('pinMark').hidden = !opts.active;
  put('pinStatus',opts.active ? 'Floating' : opts.retry ? 'Not open' : opts.supported ? 'Off' : 'Unavailable');
  $('pinBanners').classList.toggle('gold',!opts.supported);
  $('pinBanners').classList.toggle('secondary',opts.supported);
}

async function toggleFloat() {
  if (!signedLaunch || blocked || floating.busy()) return;
  if (!floating.options().supported && !floating.active()) {
    showSheet('pinSheet');
    return;
  }
  const closing = floating.active();
  await floating.toggle();
  if (blocked || away) return;
  floatOptions();
  if (floating.active()) {
    if (dialog === 'pinSheet') closeSheet();
  } else if (!closing && !dialog) showSheet('pinSheet');
}

function showSheet(id) {
  hideSignal();
  if (dialog) closeSheet();
  if (id === 'pinSheet') {
    feedback('pinFeedback','');
    floatOptions();
  }
  if (id === 'alertSheet') feedback('alertFeedback','');
  dialog = id;
  const el = $(id);
  if (el.showModal) el.showModal();
  else el.setAttribute('open','');
  document.body.classList.add('modal');
  setBackButton();
  draw();
}

function closeSheet() {
  if (!dialog) return;
  const el = $(dialog);
  if (el.close) el.close();
  else el.removeAttribute('open');
  dialog = null;
  document.body.classList.remove('modal');
  setBackButton();
}

function onScreen() {
  return !!signedLaunch && !blocked && !offline && !away &&
    (floating.busy() || floating.active() || (pageActive && !document.hidden));
}

function presence() {
  if (onScreen()) {
    client.start();
    if (Date.now() - lastAccountPoll > 10000 || !user || !storage) account();
  } else client.stop();
  draw();
}

function pulse() {
  if (!signedLaunch || blocked) return;
  // Some hosts dismiss PiP without sending a final pagehide/leave event.
  if (!$('pinMark').hidden && !floating.active()) {
    floating.close();
    return;
  }
  if (!onScreen()) return;
  journal.tick();
  const snap = client.snapshot();
  if (clockKey(snap) !== lastPaint) draw(snap);
  const t = Date.now();
  if (t < lastAccountPoll || t - lastAccountPoll > (storage ? 60000 : 12000) ||
      ((view==='trades' || barPinned || floating.active()) && journal.shouldRefresh())) account();
}

tabs.forEach(el => { el.onclick = () => navigate(el.dataset.view); });
document.querySelectorAll('dialog .close').forEach(el => { el.onclick = closeSheet; });
for (const id of ['pinSheet','alertSheet','detailSheet','infoSheet','scoreSheet','payoutSheet','tradeSheet','deleteSheet']) {
  $(id).addEventListener('cancel', e => { e.preventDefault(); closeSheet(); });
  $(id).onclick = e => {
    if (e.target === $(id) && e.clientY < $(id).getBoundingClientRect().top) closeSheet();
  };
}
$('refreshBtn').onclick = () => {
  if (!onScreen()) return;
  client.restart();
  account();
};
$('historyBtn').onclick = () => { setFilter(0); navigate('history'); };
$('scoreBtn').onclick = $('historyScore').onclick = () => showSheet('scoreSheet');
$('scoreHistory').onclick = () => { closeSheet(); setFilter(0); navigate('history'); };
$('lastBtn').onclick = () => review(rows[0]);
$('backToLive').onclick = () => { closeSheet(); navigate('signals'); };
$('allFilter').onclick = () => setFilter(0);
$('upFilter').onclick = () => setFilter(1);
$('downFilter').onclick = () => setFilter(-1);
$('moreBtn').onclick = () => { visibleRows += 12; draw(); };
$('signalCard').onclick = hideSignal;
for (const id of ['chartInfo','momentumCard','trendCard','alignmentCard','activityCard']) {
  $(id).onclick = () => showSheet('infoSheet');
}
$('displayBtn').onclick = $('pinSettings').onclick = () => showSheet('pinSheet');
for (const id of ['pinBtn','tradesPin','floatBtn']) {
  $(id).addEventListener('pointerdown', () => {
    if (signedLaunch && !blocked) floating.prepare();
  });
  $(id).onclick = toggleFloat;
}
$('alertBtn').onclick = $('alertSettings').onclick = $('pinBanners').onclick = () => showSheet('alertSheet');
$('barToggle').onchange = () => setBar($('barToggle').checked);
$('chatToggle').onchange = () => action('pin',{enabled:$('chatToggle').checked});
$('testBtn').onclick = () => action('test');
$('watchBtn').onclick = () => action('watch',{enabled:!isWatching(client.snapshot().now)});
$('topJump').onclick = () => {
  const active = client.snapshot().call;
  if (view !== 'signals') navigate('signals');
  else if (active) review(active);
  else if (rows.length) review(rows[0]);
  else navigate('signals');
};
$('topClose').onclick = () => setBar(false);
$('fullCalls').onchange = () => {
  fullCalls = $('fullCalls').checked;
  if (!fullCalls) hideSignal();
  try { window.localStorage.setItem(cardsKey,fullCalls ? '1' : '0'); } catch {}
};
$('vibrate').onchange = () => {
  vibration = $('vibrate').checked;
  try { window.localStorage.setItem(vibrationKey,vibration ? '1' : '0'); } catch {}
};
$('demoMode').onclick = () => setAccountMode('demo');
$('realMode').onclick = () => setAccountMode('real');

if (!signedLaunch) {
  $('launch').hidden = false;
  $('refreshBtn').hidden = true;
  put('status','Telegram');
} else {
  $('desk').hidden = $('tabs').hidden = $('alertBtn').hidden = false;
  let savedMode;
  try {
    fullCalls = window.localStorage.getItem(cardsKey) !== '0';
    vibration = window.localStorage.getItem(vibrationKey) !== '0';
    barPinned = window.localStorage.getItem(barKey) === '1';
    savedMode = window.localStorage.getItem(modeKey);
  } catch {}
  setAccountMode(savedMode, false);
  $('vibrate').checked = vibration;
  $('fullCalls').checked = fullCalls;
  setBar(barPinned,false);
  document.addEventListener('visibilitychange',presence);
  window.addEventListener('pageshow', () => { away = false; presence(); });
  window.addEventListener('pagehide', () => { away = true; presence(); floating.close(); });
  document.addEventListener('freeze', () => { away = true; presence(); floating.close(); });
  document.addEventListener('resume', () => { away = false; presence(); });
  window.addEventListener('online', () => { offline = false; presence(); });
  window.addEventListener('offline', () => { offline = true; presence(); });
  try {
    tg.onEvent('activated', () => { pageActive = true; presence(); });
    tg.onEvent('deactivated', () => { pageActive = false; presence(); });
    tg.BackButton.onClick(() => dialog ? closeSheet() : stageID ? hideSignal() : navigate('signals'));
  } catch {}
  setInterval(pulse,150);
  presence();
}
