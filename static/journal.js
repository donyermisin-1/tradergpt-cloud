'use strict';

// Deliberately no market price, shared score or call outcome in this module.
// Only an explicit button can write to the owner's authenticated trade log.
function createJournal() {
  const modes = ['demo','real'], outcomes = ['win','tie','loss'];
  const books = {demo:null, real:null}, drafts = {demo:null,real:null};
  let server, anchoredAt, busy = false, synced = false, running = false, previousRender = '';
  let opened = null, selection = '', prompt = null, payoutMode = '', notice = '', noticeTimer;
  let lastTick = '', waiting = null, loadedAt = 0;

  const title = x => x[0].toUpperCase()+x.slice(1);
  const count = v => v == null ? '—' : v.toLocaleString('en-US');
  const now = () => server + Math.max(0,performance.now()-anchoredAt);
  const modeTitle = () => title(accountMode);
  const activeBook = () => books[accountMode];
  const canWrite = () => !!(signedLaunch && !blocked && !busy && !saving && !offline && synced && activeBook());
  const random = () => Array.from(crypto.getRandomValues(new Uint8Array(12)),
    v => v.toString(16).padStart(2,'0')).join('');
  const line = row => row.side.toUpperCase()+' · '+money(row.cents)+' · '+percent(row.bps);
  const stakeText = cents => (cents/100).toFixed(2).replace(/\.00$/,'');
  const percent = bps => stakeText(bps)+'%';
  const money = (cents, signed = false) => (cents < 0 ? '−' : signed && cents > 0 ? '+' : '') +
    '$' + (Math.abs(cents)/100).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
  const net = row => row.result === 'win' ? profit(row.cents,row.bps) : row.result === 'loss' ? -row.cents : 0;
  const profit = (cents,bps) => Math.floor((cents*bps+5000)/10000);
  const num = (val,min,max) => Number.isSafeInteger(val) && val >= min && val <= max;
  const total = b => b.win + b.loss + b.tie;
  function decimal(value, min, max) {
    const s = String(value).trim().replace(',','.');
    if (!/^\d{1,6}(?:\.\d{1,2})?$/.test(s)) return null;
    const parts = s.split('.');
    const n = 100*Number(parts[0])+Number((parts[1]||'').padEnd(2,'0'));
    return num(n,min,max) ? n : null;
  }
  function validBook(b,mode) {
    const row = (r,pending) => r && num(r.id,1,9e12) && ['up','down'].includes(r.side) &&
      num(r.cents,1,1e7) && num(r.bps,0,10000) &&
      (pending ? r.result === null : outcomes.includes(r.result));
    const valid = b && b.mode === mode && typeof b.version==='string' && /^(0|[a-f0-9]{24})$/.test(b.version) &&
      ['win','loss','tie'].every(k=>num(b[k],0,10000)) && total(b)<=10000 &&
      num(b.net_cents,-1e11,1e11) && num(b.offset,0,9999) &&
      Array.isArray(b.entries) && b.entries.length<=12 && b.entries.every(r=>row(r,false)) &&
      b.offset+b.entries.length<=total(b) && b.more === (b.offset+b.entries.length<total(b)) &&
      (b.pending===null || row(b.pending,true));
    if (!valid || b.offset%12 || b.entries.length!==Math.min(12,total(b)-b.offset) ||
        (b.offset && !b.entries.length) || (b.pending && total(b)===10000)) return false;
    // A broken account response must not replace confirmed counts with
    // unrelated numbers. Cross-check every row we can actually see.
    let last=b.pending?.id ?? Infinity, sum=0;
    const counts={win:0,loss:0,tie:0};
    for (const r of b.entries) {
      if (r.id>=last || ++counts[r.result]>b[r.result]) return false;
      last=r.id;
      sum+=net(r);
    }
    return b.more || b.offset>0 || sum===b.net_cents;
  }

  function summary() {
    const b = activeBook();
    const decided = b ? b.win+b.loss : 0;
    const rate = decided ? (Math.round(1000*b.win/decided)/10).toFixed(1)+'%' : '—';
    return {wins:count(b?.win),losses:count(b?.loss),rate};
  }

  function anchor(at) {
    server = at;
    anchoredAt = performance.now();
    loadedAt = Date.now();
  }

  function receive(data) {
    if (busy || blocked || !signedLaunch) return;
    const source = data?.journals;
    if (!data?.storage || !num(data.server_ms,1,9e12) || !modes.every(m=>validBook(source?.[m],m))) {
      synced = false;
      return;
    }
    anchor(data.server_ms);
    for (const mode of modes) {
      if (source[mode].version !== books[mode]?.version) {
        books[mode] = source[mode];
        if (mode === accountMode) previousRender = '';
      }
      if (!drafts[mode]) drafts[mode] = draftFrom(source[mode]);
    }
    synced = true;
    if (waiting) {
      const b = books[waiting.mode];
      if (waiting.mode === accountMode) tell(b.version !== waiting.version ?
        'Latest history loaded. Check it before adding anything else.' :
        'Save not confirmed. Check your trades before trying again.');
      waiting = null;
    }
  }

  function draftFrom(b) {
    const entry = b?.pending || b?.entries?.[0];
    return {stake:stakeText(entry?.cents ?? 1000),bps:entry?.bps ?? 9000};
  }

  function switchMode() {
    if (busy) return;
    $('tradeDemo').setAttribute('aria-pressed', String(accountMode === 'demo'));
    $('tradeReal').setAttribute('aria-pressed', String(accountMode === 'real'));
    previousRender = lastTick = notice = '';
    running = false;
  }

  function tell(message) {
    notice = message;
    if (message && view==='trades' && $('ledgerCard').getBoundingClientRect?.().bottom < 80) toast(message);
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { notice = ''; if (!blocked) feedback('journalNotice',''); },4200);
  }

  function refresh() {
    lastAccountPoll = 0;
    if (!busy && !offline) return account();
  }

  function updateDraft() {
    const d = drafts[accountMode];
    if (!d) return;
    const cents = decimal(d.stake,1,1e7);
    const locked = !canWrite() || !!activeBook()?.pending;
    $('stakeMinus').disabled = locked || cents === null || cents <= 1;
    $('stakePlus').disabled = locked || cents === null || cents >= 1e7;
    $('tradeUp').disabled = $('tradeDown').disabled = locked || cents === null || total(activeBook())>=10000;
    $('tradeStake').disabled = locked;
    $('payoutLine').disabled = $('tradeOptions').disabled = locked;
    $('tradeStake').setAttribute('aria-invalid',String(cents===null));
    put('tradeReturn',cents===null ? 'Enter $0.01 to $100,000' :
      '+'+percent(d.bps)+' ('+money(cents+profit(cents,d.bps))+')');
    $('payoutLine').dataset.invalid = String(cents===null);
    $('payoutLine').setAttribute('aria-label', cents===null ? 'Invalid stake. Edit payout' :
      'Edit '+percent(d.bps)+' payout. A win returns '+money(cents+profit(cents,d.bps))+' including stake.');
    $('tradeStake').style.setProperty('--chars',Math.min(10,Math.max(1,d.stake.length))+'ch');
  }

  function bump(delta) {
    const draft = drafts[accountMode];
    if (!canWrite() || !draft || activeBook().pending) return;
    const cents = decimal(draft.stake,1,1e7);
    if (cents===null) return;
    draft.stake = stakeText(Math.min(1e7,Math.max(1,cents+delta)));
    $('tradeStake').value = draft.stake;
    updateDraft();
  }

  function payoutPreview() {
    const bps = decimal($('payoutValue').value,0,10000);
    const cents = decimal(drafts[payoutMode]?.stake,1,1e7);
    $('applyPayout').disabled = bps===null || payoutMode !== accountMode || !canWrite();
    put('payoutExample',bps===null ? 'Enter a number between 0 and 100, with up to two decimals.' :
      cents===null ? 'Choose a valid stake in My trades.' :
      'On a win: '+money(profit(cents,bps),true)+' profit · '+money(cents+profit(cents,bps))+' returned.');
  }

  function remaining(b) {
    return b?.pending ? Math.max(0,b.pending.id+5000-now()) : 0;
  }

  function tick(force=false) {
    const b = activeBook();
    if (!b?.pending || blocked) return;
    const left = remaining(b);
    const secs = Math.min(5,Math.ceil(left/1000));
    const elapsed = Math.max(0,Math.floor((5000-left)/50));
    const key = [accountMode,b.pending.id,elapsed,canWrite(),busy].join('/');
    if (!force && key===lastTick) return;
    lastTick = key;
    put('pendingTime',secs ? '00:0'+secs : '00:00');
    put('pendingPrompt',secs ? 'Waiting for the 5s expiry…' : 'What did Pocket Option show?');
    put('myStripHint',secs ? '00:0'+secs : 'Confirm');
    $('tradeProgress').style.setProperty('--elapsed',elapsed+'%');
    $('tradePending').dataset.ready = String(!secs);
    for (const result of outcomes) $('result'+title(result)).disabled = !!secs || !canWrite();
  }

  function renderHistory(b) {
    const key = [accountMode,b?.version,b?.offset,busy,synced,offline,!b&&loading,saving].join('/');
    if (previousRender===key) return;
    previousRender = key;
    const n = b ? total(b) : 0;
    put('tradeCount',b ? count(n) : '');
    $('clearTrades').disabled = !n || !canWrite();
    $('noTrades').hidden = !!n;
    put('noTradesTitle',b ? 'No confirmed '+modeTitle()+' trades' : loading ? 'Loading your history…' : 'History unavailable');
    put('noTradesHint',b ? b.pending ? 'Your pending entry won’t count until you confirm it.' :
      'Only trades you log here will appear.' : 'Your log is separate from the scanner.');
    $('journalList').hidden = !n;
    const items = (b?.entries || []).map(row => {
      const li = make('li',''), btn = make('button','','tradeRow');
      btn.setAttribute('aria-haspopup','dialog');
      btn.setAttribute('aria-label',line(row)+', '+row.result+', '+date(row.id)+' '+clock(row.id)+' UTC. Edit or delete.');
      btn.disabled = !canWrite();
      const direction = make('b',row.side==='up'?'↗ UP':'↘ DOWN','entryDir');
      direction.dataset.side = row.side;
      const badge = make('b',title(row.result),'tag');
      badge.dataset.result = row.result;
      const amount = make('b',money(net(row),true),'entryPL');
      amount.dataset.result = row.result;
      btn.append(direction,badge,amount,
        make('small',date(row.id).slice(5)+' · '+clock(row.id)+' UTC','entryTime'),
        make('small',money(row.cents)+' · '+percent(row.bps),'entryTerms'));
      btn.onclick = () => edit(row,b);
      const del = make('button','','deleteEntry');
      del.append($('clearTrades').querySelector('svg').cloneNode(true));
      del.setAttribute('aria-label','Delete '+line(row)+', '+row.result+', '+date(row.id)+' '+clock(row.id)+' UTC.');
      del.setAttribute('title','Delete this trade');
      del.setAttribute('aria-haspopup','dialog');
      del.disabled = btn.disabled;
      del.onclick = () => ask('delete',b,row);
      li.append(btn,del);
      return li;
    });
    $('journalList').replaceChildren(...items);
    $('tradePages').hidden = !b || (!b.more && !b.offset);
    $('tradePrev').disabled = !b?.offset || !canWrite();
    $('tradeNext').disabled = !b?.more || !canWrite();
    put('tradeRange',n ? (b.offset+1)+'–'+(b.offset+b.entries.length)+' of '+count(n) : '');
  }

  function render({status,live,call,accent}) {
    if (!signedLaunch || blocked) return;
    const b = activeBook(), d = drafts[accountMode], s = summary();
    const pending = b?.pending, decided = b && b.win+b.loss;
    for (const [id,value] of [['stripWins',s.wins],['stripLosses',s.losses],['stripRate',s.rate]]) {
      put(id,value);
      $(id).dataset.long = value.length>=5 ? 'yes' : 'no';
    }
    put('stageWins',s.wins+' W');put('stageLosses',s.losses+' L');put('stageRate',s.rate);
    $('stageStats').hidden = !decided;
    put('topRate',s.rate);
    $('tradeDot').hidden = !pending;
    $('myTradeBtn').setAttribute('aria-label', 'My '+modeTitle()+' trades. '+(b ?
      s.wins+' wins, '+s.losses+' losses, '+(decided ? s.rate+' win rate.' : 'no decisions.')+
      (pending?' One pending trade.':'') : 'Unavailable.')+' Open trade log.');
    if (!pending) put('myStripHint','Log ›');
    put('myWins',s.wins);put('myLosses',s.losses);put('myRate',s.rate);put('myTies',count(b?.tie));
    $('myMeter').dataset.ready = String(!!decided);
    $('myMeter').style.setProperty('--win', decided ? s.rate : '0%');
    put('myNet',b ? money(b.net_cents,true) : '—');
    $('myNet').dataset.tone = b?.net_cents > 0 ? 'up' : b?.net_cents < 0 ? 'down' : 'neutral';
    $('myNet').dataset.long = String($('myNet').textContent.length > 12);
    put('tradeFeed',status);
    $('tradeFeed').classList.toggle('live',live);
    put('tradeSignal',call ? label(call) : live ? 'Scanning' : status);
    $('tradeTicker').dataset.tone = accent;
    $('tradeEntry').hidden = !!pending;
    $('tradePending').hidden = !pending;
    $('discardTrade').disabled = !pending || !canWrite();
    for (const id of ['tradeDemo','tradeReal','demoMode','realMode']) $(id).disabled = busy;
    if (d && !running) {
      $('tradeStake').value = d.stake;
      running = true;
    }
    if (d) updateDraft();
    else for (const id of ['stakeMinus','stakePlus','tradeStake','tradeOptions','payoutLine','tradeUp','tradeDown']) $(id).disabled = true;
    if (pending) {
      put('pendingSide',pending.side==='up' ? '↗ UP' : '↘ DOWN');
      $('pendingSide').dataset.tone = pending.side;
      put('pendingInfo',money(pending.cents)+' · '+percent(pending.bps)+' · '+clock(pending.id)+' UTC');
      tick(true);
    }
    let msg = notice;
    if (busy) msg = waiting ? 'Saving…' : 'Loading history…';
    else if (offline || !synced) msg = offline ? 'Offline. Reconnect to update your history.' :
      loading ? 'Checking your saved trades…' : waiting ?
        'Save not confirmed. Reload before trying again.' : 'Can’t sync your trades. No new results will be counted.';
    $('retryJournal').hidden = !!(synced || loading || busy || offline);
    if (!msg && b && total(b)>=10000) msg='History is full. Remove an entry to log another.';
    feedback('journalNotice',msg);
    $('tradeGuide').hidden = !!pending;
    if (view==='trades') renderHistory(b);
    if (dialog==='payoutSheet') payoutPreview();
    return s;
  }

  function edit(row,b) {
    if (!canWrite() || activeBook()!==b) return;
    opened = {row,b};
    put('tradeHeading',modeTitle()+' trade');
    put('rowTime',date(row.id)+' · '+clock(row.id)+' UTC · 5s');
    put('rowSide',row.side.toUpperCase());
    put('rowTerms',money(row.cents)+' · '+percent(row.bps));
    put('rowProfit',money(net(row),true));
    $('rowProfit').dataset.result = row.result;
    choose(row.result);
    showSheet('tradeSheet');
  }

  function choose(result) {
    if (!opened) return;
    selection = result;
    for (const key of outcomes) $('edit'+title(key)).setAttribute('aria-pressed', String(key===result));
    $('saveTrade').disabled = selection===opened.row.result;
  }

  function verify(b) {
    if (b && canWrite() && b.mode===accountMode && b.version===activeBook().version) return true;
    closeSheet();
    tell('Your trade history changed. Please review it first.');
    draw();
    return false;
  }

  function ask(kind,b,row) {
    if (!verify(b)) return;
    prompt = {kind,b,row};
    const clear = kind==='clear', discard = kind==='cancel', n=total(b);
    const plural = n===1?'trade':'trades';
    put('deleteHeading',clear ? 'Clear '+modeTitle()+' history?' : discard ? 'Discard entry?' : 'Delete trade?');
    put('deleteMessage',clear ?
      'Permanently delete '+count(n)+' confirmed '+modeTitle()+' '+plural+' and reset this win rate and net P/L? '+
        (b.pending?'Your pending trade stays. ':'')+'The other mode is unchanged.' :
      modeTitle()+' · '+line(row)+' · '+date(row.id)+' at '+clock(row.id)+' UTC. '+
        (discard ? 'No win or loss will be recorded.' : 'This removes the '+row.result+' and recalculates your totals. This can’t be undone.'));
    put('eraseTrades',clear?'Clear history':discard?'Discard':'Delete');
    showSheet('deleteSheet');
  }

  async function send(fields,b=activeBook()) {
    if (!verify(b) || view!=='trades' || !onScreen()) return;
    const reading = fields.kind==='page';
    const action = {...fields,version:b.version};
    if (!reading) action.request_id = random();
    closeSheet();
    version++;
    busy = true;
    waiting = reading ? null : {mode:b.mode,version:b.version};
    notice = '';
    draw();
    let needRead = false;
    try {
      const data = await api('trades',{mode:b.mode,action});
      if (blocked) return;
      if (!validBook(data.book,b.mode) || !num(data.server_ms,1,9e12)) throw Error('Unexpected journal');
      books[b.mode] = data.book;
      anchor(data.server_ms);
      waiting = null;
      synced = true;
      if (data.conflict) tell(data.notice || 'History changed. Review it first.');
      else if (!reading) {
        const success = {confirm:title(fields.result||'saved')+' recorded',edit:'Result corrected',
          clear:modeTitle()+' history cleared',delete:'Trade deleted',cancel:'Entry discarded'};
        tell(success[fields.kind]||'');
        if (view==='trades' && ['clear','confirm','cancel'].includes(fields.kind)) window.scrollTo(0,0);
      }
    } catch (e) {
      if (blocked) return;
      synced = false;
      if (e.auth) {
        deny(e.auth);
        return;
      }
      // Never auto-resubmit a direction, result, edit, or deletion. A lost
      // reply may already have been committed; reconcile via signed GET-like read.
      needRead = true;
    } finally {
      busy = false;
      if (!blocked) {
        draw();
        if (needRead) await refresh();
      }
    }
  }

  function start(side) {
    const b=activeBook(), d=drafts[accountMode];
    if (!canWrite() || b.pending || !d || dialog || total(b)>=10000) return;
    const cents = decimal(d.stake,1,1e7);
    if (cents!==null) return send({kind:'start',side,cents,bps:d.bps},b);
  }

  function confirm(result) {
    const b=activeBook();
    if (!canWrite() || !b.pending || remaining(b)>0 || dialog) return;
    return send({kind:'confirm',id:b.pending.id,result},b);
  }

  $('myTradeBtn').onclick = () => { if (signedLaunch && !blocked) navigate('trades'); };
  $('tradeDemo').onclick = () => setAccountMode('demo');
  $('tradeReal').onclick = () => setAccountMode('real');
  $('tradeStake').oninput = () => {
    if (!canWrite() || activeBook().pending) return;
    drafts[accountMode].stake = $('tradeStake').value;
    updateDraft();
  };
  $('stakeMinus').onclick = () => bump(-100);
  $('stakePlus').onclick = () => bump(100);
  $('tradeOptions').onclick = $('payoutLine').onclick = () => {
    if (!canWrite() || activeBook().pending) return;
    payoutMode = accountMode;
    put('payoutMode',modeTitle()+' payout');
    $('payoutValue').value = stakeText(drafts[payoutMode].bps);
    showSheet('payoutSheet');
    payoutPreview();
  };
  $('payoutValue').oninput = payoutPreview;
  $('applyPayout').onclick = () => {
    const bps = decimal($('payoutValue').value,0,10000);
    if (dialog!=='payoutSheet' || payoutMode!==accountMode || bps===null || !canWrite()) return;
    drafts[payoutMode].bps = bps;
    closeSheet();
    updateDraft();
  };
  $('tradeUp').onclick = () => start('up');
  $('tradeDown').onclick = () => start('down');
  for (const k of outcomes) {
    $('result'+title(k)).onclick = () => confirm(k);
    $('edit'+title(k)).onclick = () => choose(k);
  }
  $('discardTrade').onclick = () => {
    const b=activeBook();
    if (b?.pending) ask('cancel',b,b.pending);
  };
  $('saveTrade').onclick = () => {
    if (dialog==='tradeSheet' && opened && selection!==opened.row.result)
      return send({kind:'edit',id:opened.row.id,result:selection},opened.b);
  };
  $('removeTrade').onclick = () => {
    if (dialog==='tradeSheet' && opened) ask('delete',opened.b,opened.row);
  };
  $('clearTrades').onclick = () => {
    const b=activeBook();
    if (b && total(b)>0) ask('clear',b);
  };
  $('eraseTrades').onclick = () => {
    if (dialog!=='deleteSheet' || !prompt) return;
    const {kind,b,row} = prompt;
    prompt = null;
    return send(kind==='clear'?{kind,count:total(b)}:{kind,id:row.id},b);
  };
  $('keepTrades').onclick = closeSheet;
  $('tradeNext').onclick = () => {
    const b=activeBook();
    if (b?.more) return send({kind:'page',offset:b.offset+12},b);
  };
  $('tradePrev').onclick = () => {
    const b=activeBook();
    if (b?.offset) return send({kind:'page',offset:b.offset-12},b);
  };
  $('retryJournal').onclick = refresh;
  return {receive,render,switchMode,tick,busy:()=>busy,
    // A late account read from before a failed write is intentionally ignored.
    // If it was still in flight when we tried to reconcile, fetch again on
    // the next pulse. Do not automatically repeat the write itself.
    shouldRefresh:()=>!busy && (!synced || Date.now()-loadedAt>10000) && Date.now()-lastAccountPoll>10000,
    lock(){books.demo=books.real=drafts.demo=drafts.real=opened=prompt=waiting=null;synced=false;}};
}
