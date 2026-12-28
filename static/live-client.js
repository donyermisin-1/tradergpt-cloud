'use strict';

// Single outstanding observation request. Render answers on the next sample,
// not on a fixed UI timer. Clients without WebSockets use signed HTTPS long polling.
function createLiveClient(initData, update, denied) {
  const session = Array.from(crypto.getRandomValues(new Uint8Array(12)),
    x => x.toString(16).padStart(2,'0')).join('');
  const stamp = () => ({wall: Date.now(), mono: performance.now()});
  let running = false, generation = 0, rev = -1, last = 0, failures = 0;
  let socket, abort, timer, next, mode = '', sent, ack, frame;
  let status = 'idle';
  const matches = id => running && generation === id;

  function validCall(c) {
    return c && Number.isSafeInteger(c.issued_ms) && c.issued_ms > 0 &&
      c.expires_ms === c.issued_ms + 5000 && (c.side === -1 || c.side === 1) &&
      typeof c.reason === 'string';
  }

  function validTrace(rows, sample) {
    // Older deployments have no chart. Never reverse-engineer it from a
    // prediction or extrapolate through gaps in the feed.
    if (rows === undefined) return true;
    if (!Array.isArray(rows) || rows.length > 40) return false;
    let previous;
    for (const row of rows) {
      if (!Array.isArray(row) || row.length !== 2) return false;
      const [t,move] = row;
      if (!Number.isSafeInteger(t) || t < 1 || !Number.isInteger(move) || Math.abs(move) > 4 ||
          (previous && (t <= previous || t - previous > 2450))) return false;
      previous = t;
    }
    return !rows.length || previous === sample;
  }

  function accept(data) {
    if (data.symbol !== 'EUR/USD OTC' || data.instrument !== 'po.EURUSD_otc' ||
        data.period_seconds !== 5 || !Number.isSafeInteger(data.server_ms) ||
        !Number.isSafeInteger(data.revision) || data.revision < 0 ||
        !Number.isSafeInteger(data.held_ms) || data.held_ms < 0 ||
        typeof data.reason !== 'string' || !Array.isArray(data.moves) ||
        !validTrace(data.trace,data.sample_ms) ||
        data.moves.length > 10 || data.moves.some(m => ![0,1,-1].includes(m)) ||
        (data.call && (!validCall(data.call) || data.call.issued_ms > data.server_ms)) ||
        (data.history && (!Array.isArray(data.history) || data.history.length > 48 ||
          data.history.some(c => !validCall(c) || c.issued_ms > data.server_ms)))) {
      throw Error('Unexpected scanner response');
    }
    const at = stamp();
    const duration = Math.max(at.wall - sent.wall, at.mono - sent.mono);
    if (at.wall < sent.wall || at.mono < sent.mono || data.held_ms > duration + 50)
      throw Error('Invalid clock');
    // Conservatively count the full network round trip, minus only the time
    // the server spent waiting. Slow responses can never extend a five-second call.
    ack = {...at, server: data.server_ms + Math.max(0, duration - data.held_ms)};
    frame = data;
    rev = data.revision;
    if (data.history) last = data.history[0]?.issued_ms || 0;
    failures = 0;
    status = 'connected';
    update(data);
  }

  function snapshot() {
    const t = stamp();
    const wall = ack ? t.wall - ack.wall : 0;
    const mono = ack ? t.mono - ack.mono : 0;
    const elapsed = Math.max(wall, mono);
    const now = ack ? ack.server + elapsed : t.wall;
    if (!frame || !ack || !running || status !== 'connected' ||
        wall < 0 || mono < 0 || elapsed > 4200 || Math.abs(wall - mono) > 1000) {
      return {now, phase:status === 'connected' ? 'offline' : status, call:null};
    }
    const f = frame;
    const fresh = Number.isSafeInteger(f.sample_ms) && f.sample_ms <= f.server_ms &&
      f.fresh_until_ms === f.sample_ms + 2450 && now < f.fresh_until_ms;
    if (['signal','scanning','warming'].includes(f.phase) && !fresh)
      return {now, phase:'delayed', call:null, reason:'Waiting for a fresh quote.'};
    const active = fresh && f.phase === 'signal' && f.call &&
      f.call.issued_ms <= f.sample_ms && now >= f.call.issued_ms && now < f.call.expires_ms;
    if (f.phase === 'signal' && !active)
      return {...f, now, phase:'scanning', call:null, reason:'Reading the next price move.'};
    return {...f, now, call:active ? f.call : null};
  }

  function clear() {
    clearTimeout(timer);
    clearTimeout(next);
    if (socket) {
      socket.onopen = socket.onmessage = socket.onerror = socket.onclose = null;
      try { socket.close(); } catch {}
      socket = null;
    }
    if (abort) abort.abort();
    abort = null;
  }

  function fail(id, fallback = false) {
    if (!matches(id)) return;
    generation++;
    clear();
    status = 'offline';
    frame = null;
    update();
    const wait = fallback ? 0 : Math.min(6000, 400 * 2 ** Math.min(4, failures++));
    next = setTimeout(() => connect(fallback || mode === 'http'), wait);
  }

  function payload(first) {
    return {session, after:rev, last_ms:last, ...(first ? {initData} : {})};
  }

  async function poll(id) {
    if (!matches(id)) return;
    abort = new AbortController();
    timer = setTimeout(() => fail(id), 5800);
    sent = stamp();
    try {
      const r = await fetch('/api/live', {
        method:'POST', cache:'no-store', redirect:'error', signal:abort.signal,
        headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload(true))
      });
      if (!matches(id)) return;
      if (r.status === 401 || r.status === 403) {
        stop();
        denied(r.status);
        return;
      }
      if (!r.ok) throw Error('Live service unavailable');
      const data = await r.json();
      if (!matches(id)) return;
      clearTimeout(timer);
      accept(data);
      if (matches(id)) next = setTimeout(() => poll(id), 24);
    } catch { fail(id); }
  }

  function connect(http = false) {
    if (!running) return;
    const id = ++generation;
    clear();
    rev = -1;
    status = 'connecting';
    update();
    if (http || typeof window.WebSocket !== 'function') {
      mode = 'http';
      poll(id);
      return;
    }
    mode = 'socket';
    try {
      const ws = new window.WebSocket('wss://' + location.host + '/api/live');
      socket = ws;
      let first = true;
      const request = () => {
        if (!matches(id)) return;
        clearTimeout(timer);
        timer = setTimeout(() => fail(id, true), 5100);
        sent = stamp();
        ws.send(JSON.stringify(payload(first)));
        first = false;
      };
      timer = setTimeout(() => fail(id, true), 3200);
      ws.onopen = request;
      ws.onmessage = event => {
        if (!matches(id)) return;
        try {
          accept(JSON.parse(event.data));
          request();
        } catch { fail(id, true); }
      };
      ws.onerror = ws.onclose = () => fail(id, true);
    } catch { fail(id, true); }
  }

  function start() {
    if (!initData || running) return;
    running = true;
    connect();
  }

  function stop() {
    if (!running) return;
    running = false;
    generation++;
    if (mode === 'http') {
      try {
        fetch('/api/live', {method:'POST', headers:{'Content-Type':'application/json'},
          keepalive:true, cache:'no-store', redirect:'error',
          body:JSON.stringify({initData, session, leave:true})}).catch(() => {});
      } catch {}
    }
    clear();
    frame = ack = null;
    status = 'idle';
    update();
  }

  return {start, stop, snapshot, restart(){ stop(); start(); }};
}
