// Exercise the real Mini App scripts, without Telegram credentials or a network.
import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {readFileSync} from 'node:fs';
import {createContext, runInContext} from 'node:vm';
import {webcrypto} from 'node:crypto';

const asset = name => readFileSync(new URL('./static/'+name,import.meta.url),'utf8');
const html = asset('index.html');
const js = ['float.js','live-client.js','charts.js','journal.js','app.js'].map(asset).join('\n');
const css = asset('style.css')+asset('journal.css');
const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]);
const signed = 'TEST_ONLY_TELEGRAM_DATA';
const modePreference = 'tradergpt.otc.accountMode.v1';
const start = 1798400000000;
const flush = () => new Promise(r => setImmediate(r));

function el(name) {
  const events={},classes=new Set();
  return {name, children:[], dataset:{}, textContent:'', hidden:false, style:{setProperty(){}},
    classList:{toggle(k,on){ if(on) classes.add(k); else classes.delete(k); },
      add(k){classes.add(k);}, remove(k){classes.delete(k);}, contains(k){return classes.has(k);}},
    addEventListener(k,fn){events[k]=fn;}, fire(k,data={}){return events[k]?.(data);},
    querySelector(tag){return el(tag);},cloneNode(){return el(name);},
    append(...items){this.children.push(...items);},replaceChildren(...items){this.children=items;},
    setAttribute(k,v){this[k]=v;}, removeAttribute(k){delete this[k];},
    showModal(){this.open=true;},close(){this.open=false;},remove(){this.removed=true;}};
}
function call(side,ms=start) {
  return {side,issued_ms:ms,expires_ms:ms+5000,reason:'3 of 4 moves agreed.'};
}
function frame(side=1,ms=start) {
  const c=side ? call(side,ms):null;
  return {symbol:'EUR/USD OTC',instrument:'po.EURUSD_otc',period_seconds:5,server_ms:ms,revision:10,
    held_ms:0,source:'preview',phase:c?'signal':'scanning',reason:c?.reason||'Mixed prices.',
    call:c,sample_ms:ms,fresh_until_ms:ms+2450,signals:2,checks:9,samples:14,moves:[1,0,-1,1],
    trace:[[ms-5800,0],[ms-4300,2],[ms-2900,0],[ms-1400,-1],[ms,3]],
    history:[...(c?[c]:[]),call(-1,ms-20000)],watch_until_ms:null};
}

function score(patch={}) {
  return {wins:0,losses:0,ties:0,skipped:0,pending:false,scope:'total',since_ms:start-24000,...patch};
}

function ledger(mode='demo', rows=[], pending=null, version=0) {
  const b={mode,entries:rows.slice(0,12),pending,version:version?version.toString(16).padStart(24,'0'):'0',
    offset:0,more:rows.length>12,win:0,loss:0,tie:0,net_cents:0};
  rows.forEach(r=>{
    b[r.result]++;
    b.net_cents+=r.result==='win'?Math.floor((r.cents*r.bps+5000)/10000):r.result==='loss'?-r.cents:0;
  });
  return b;
}

function record(result='win',id=start-12000,side='up',cents=1000,bps=9000) {
  return {id,side,cents,bps,result};
}

function journalFixture(demo=[],real=[]) {
  const db={demo,real},pending={demo:null,real:null},rev={demo:1,real:1};
  const get=mode=>ledger(mode,db[mode],pending[mode],rev[mode]);
  return {db,pending,rev,get,
    async serve(body,ms){
      const {mode:m,action:a}=body;
      if(!a)return {journals:{demo:get('demo'),real:get('real')}};
      const prev=get(m);
      if(a.version!==prev.version) return {status:409,book:prev,notice:'History changed.'};
      if(a.kind==='start'){
        assert.equal(pending[m],null);
        pending[m]=record(null,ms,a.side,a.cents,a.bps);
      }else if(a.kind==='confirm'||a.kind==='cancel'){
        assert.equal(pending[m].id,a.id);
        if(a.kind==='confirm'){
          assert.ok(ms>=a.id+5000);
          db[m].unshift({...pending[m],result:a.result});
        }
        pending[m]=null;
      }else if(a.kind==='clear'){
        assert.equal(a.count,db[m].length);db[m]=[];
      }else if(a.kind==='edit'){
        db[m].find(r=>r.id===a.id).result=a.result;
      }else if(a.kind==='delete'){
        db[m]=db[m].filter(r=>r.id!==a.id);
      }else if(a.kind==='page'){
        return {book:{...prev,offset:a.offset,entries:db[m].slice(a.offset,a.offset+12),more:a.offset+12<db[m].length}};
      }else assert.fail(a.kind);
      rev[m]++;
      return {book:get(m)};
    }};
}

async function fixture({guest=false, log=journalFixture(), reduced=false, pip=false, video=false, stored=false,
  saved=new Map(), noLocalStorage=false,
  failure=0,http=false,storage=true,embed=false,gesture=true,webkit=false,manualHandoff=false,platform='web'}={}) {
  let ms=start,mono=0,nowTimer=0,latest=frame(),trackStopped=false;
  const sockets=[],calls=[],timers=new Map(),intervals=[],haptic=[],events={},paint=[];
  if(stored) saved.set('tradergpt.otc.pin.v1','1');
  const nodes=Object.fromEntries(ids.map(id=>[id,el(id)]));
  for(const [,tag] of html.matchAll(/<([a-z][^<>]+\bid="[^"]+"[^<>]*)>/gi)) {
    if(/\sdisabled(?:\s|$)/.test(tag))nodes[tag.match(/\bid="([^"]+)"/)[1]].disabled=true;
    if(/\shidden(?:\s|$)/.test(tag))nodes[tag.match(/\bid="([^"]+)"/)[1]].hidden=true;
  }
  const tabs=[...html.matchAll(/data-view="([^"]+)"/g)].map(m=>({...el('tab'),dataset:{view:m[1]}}));
  const doc={...el('document'),body:el('body'),hidden:false,createElement:el,
    querySelectorAll(sel){return sel==='.tabs button'?tabs:[];},
    getElementById(id){assert.ok(nodes[id],id);return nodes[id];}};
  const win={...el('window'),isSecureContext:true,matchMedia:()=>({matches:reduced}),
    scrollTo(){},localStorage:{getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v)}};
  if(noLocalStorage)Object.defineProperty(win,'localStorage',{get(){throw Error('Unavailable');}});
  const ink=[];
  const pop={...el('popup'),document:{head:el('head'),body:el('body'),createElement:el},
    setInterval(fn){this.tick=fn;return 2;},clearInterval(){},
    close(){this.closed=true;this.fire('pagehide');}};
  win.navigator={userActivation:{isActive:gesture}};
  if(embed)win.top={};
  if(pip)win.documentPictureInPicture={requests:0,async requestWindow(){
    this.requests++;
    if(pip==='blocked')throw Error('denied');
    if(pip==='hang')return new Promise(resolve=>{win.finish=()=>resolve(pop);});
    if(pip==='closed')pop.closed=true;
    if(pip==='hidden')pop.document.visibilityState='hidden';
    if(pip==='detached')win.documentPictureInPicture.window=null;
    return pop;}};
  if(video) {
    doc.pictureInPictureEnabled=!webkit;
    win.HTMLVideoElement={prototype:{requestPictureInPicture(){}}};
    if(webkit)win.HTMLVideoElement.prototype.webkitSetPresentationMode=()=>{};
    win.HTMLCanvasElement={prototype:{captureStream(){}}};
    doc.createElement=name=>{
      const x=el(name);
      if(name==='video')Object.assign(x,{async play(){
        if(video==='slow')return new Promise(()=>{});
        if(video==='no-play')throw Error('no playback');
      },pause(){},async requestPictureInPicture(){
        if(video==='blocked')throw Error('denied');
        if(video==='unconfirmed')return;
        doc.pictureInPictureElement=x;
      },webkitSetPresentationMode(mode){x.webkitPresentationMode=mode;x.fire('webkitpresentationmodechanged');}});
      if(name==='canvas')Object.assign(x,{captureStream:()=>({getTracks:()=>[{stop(){trackStopped=true;}}]}),
        getContext(){return {fillRect(){},fillText(s,x,y){paint.push(s);ink.push({s,x,y});}};}});
      return x;
    };
    doc.exitPictureInPicture=async()=>{
      const v=doc.pictureInPictureElement;doc.pictureInPictureElement=null;v.fire('leavepictureinpicture');};
  }
  if(!guest)win.Telegram={WebApp:{platform,initData:signed,isActive:true,ready(){},expand(){},
    BackButton:{show(){},hide(){},onClick(fn){events.back=fn;}},onEvent(k,fn){events[k]=fn;},
    HapticFeedback:{notificationOccurred(k){haptic.push(k);}}}};
  if(!http)win.WebSocket=class {
    constructor(url){this.url=url;this.sent=[];sockets.push(this);}
    send(body){this.sent.push(JSON.parse(body));}
    reply(data){this.onmessage?.({data:JSON.stringify(data)});}
    close(){this.closed=true;}
  };
  class Clock extends Date{static now(){return ms;}}
  const user={name:'Test',pinned:false,pin_status:'off',enabled:true};
  const ctx=createContext({window:win,document:doc,crypto:webcrypto,
    location:{host:'example.test'},performance:{now:()=>mono},Date:Clock,AbortController,
    setTimeout(fn,delay){
      if(delay===360&&!manualHandoff){queueMicrotask(fn);return ++nowTimer;}
      timers.set(++nowTimer,{fn,delay});return nowTimer;},
    clearTimeout(id){timers.delete(id);},setInterval(fn){intervals.push(fn);return intervals.length;},
    async fetch(path, opts){
      const body=JSON.parse(opts.body);
      calls.push({path,body});
      assert.equal(body.initData,signed);
      if(failure)return {ok:false,status:failure};
      if(path==='/api/live')return {ok:true,json:async()=>structuredClone(latest)};
      if(path==='/api/me'||path==='/api/trades'){
        const data=await log.serve(body,ms);
        return {ok:!data.status,status:data.status||200,json:async()=>structuredClone({ok:true,user,storage,
          server_ms:ms,watch_until_ms:latest.watch_until_ms,...data})};
      }
      if(path==='/api/pin')user.pinned=body.enabled;
      if(path==='/api/test')user.test_after=ms/1000+60;
      if(path==='/api/watch')latest.watch_until_ms=body.enabled?ms+300000:null;
      return {ok:true,json:async()=>({ok:true,notice:'Saved',user:structuredClone(user),storage,
        server_ms:ms,watch_until_ms:latest.watch_until_ms})};
    }});
  runInContext(js,ctx);
  await flush();
  const out={ctx,n:nodes,tabs,log,win,doc,pop,haptic,events,sockets,saved,calls,paint,ink,
    advance(t){ms+=t;mono+=t;},wallJump(t){ms+=t;},tick(){intervals[0]?.();},
    open(){sockets.at(-1).onopen();},
    reply(data=latest){sockets.at(-1).reply(data);},
    timeout(delay){for(const [i,t] of timers)if(t.delay===delay){timers.delete(i);t.fn();return;}
      throw Error('missing timeout '+delay);},
    trackStopped(){return trackStopped;}};
  if(sockets.length)out.open();
  return out;
}

test('all controls, assets and motion accessibility',()=>{
  assert.equal(ids.length,new Set(ids).size);
  for(const [,id] of js.matchAll(/(?:\$|put|feedback)\('([^']+)'(?=[,)])/g))assert.ok(ids.includes(id),id);
  for(const [,id] of html.matchAll(/<use href="#([^"]+)"/g))assert.ok(ids.includes(id),id);
  assert.match(css,/prefers-reduced-motion:reduce/);
  assert.doesNotMatch(js,/innerHTML|document\.write\(|openLink\(|getDisplayMedia|getUserMedia|window\.open/);
  assert.doesNotMatch(html+js,/30m\b|half.hour|30.minute|Next candle|countdown|1800\b|browserLink/i);
});

test('Demo/Real changes the view locally and restores it on the next launch',async()=>{
  const f=await fixture(),n=f.n;
  assert.equal(n.demoMode['aria-pressed'],'true');
  assert.equal(n.realMode['aria-pressed'],'false');
  assert.equal(n.modeLabel.textContent,'DEMO');
  assert.ok(!f.saved.has(modePreference));
  const requests=structuredClone([f.calls,f.sockets[0].sent]);
  n.realMode.onclick();
  assert.equal(n.demoMode['aria-pressed'],'false');
  assert.equal(n.realMode['aria-pressed'],'true');
  assert.equal(n.modeLabel.textContent,'REAL');
  assert.equal(n.modeStage.textContent,'Real');
  assert.match(n.toast.textContent,/Switch balances in Pocket Option/);
  assert.equal(f.saved.get(modePreference),'real');
  assert.deepEqual([f.calls,f.sockets[0].sent],requests);
  const g=await fixture({saved:f.saved,stored:true});
  assert.equal(g.n.realMode['aria-pressed'],'true');
  assert.equal(g.n.topBar.hidden,false);
  assert.equal(g.n.modeLabel.textContent,'REAL');
  assert.equal(g.n.toast.textContent,'');
  g.reply(frame(-1));
  assert.equal(g.n.signalStage.hidden,false);
  assert.equal(g.n.modeStage.textContent,'Real');
  assert.equal(g.n.signalWord.textContent,'LOWER');
  assert.doesNotMatch(JSON.stringify([g.calls,g.sockets[0].sent]),/accountMode|[Dd]emo|[Rr]eal/);
  g.n.signalCard.onclick();
  g.n.demoMode.onclick();
  assert.equal(g.saved.get(modePreference),'demo');
  assert.equal(g.n.modeStage.textContent,'Demo');
  assert.equal((await fixture({saved:g.saved})).n.demoMode['aria-pressed'],'true');
});

test('a missing, invalid or blocked preference never selects Real by default',async()=>{
  const f=await fixture({saved:new Map([[modePreference,'unexpected']])});
  assert.equal(f.n.modeLabel.textContent,'DEMO');
  const g=await fixture({noLocalStorage:true});
  assert.equal(g.n.demoMode['aria-pressed'],'true');
  g.n.realMode.onclick();
  assert.match(g.n.toast.textContent,/session only/);
  assert.equal(g.n.realMode['aria-pressed'],'true');
  g.reply();
  assert.equal(g.n.outlook.textContent,'HIGHER');
  assert.equal(g.n.modeStage.textContent,'Real');
  assert.equal(g.saved.size,0);
});

test('switching views never renews, replays or reissues the live five-second call',async()=>{
  const f=await fixture(),n=f.n;
  f.reply();n.signalCard.onclick();
  const stamp=n.timeValue.textContent;
  f.advance(4100);
  f.reply({...frame(1,start+4100),call:call(1),history:[call(1)],held_ms:4100});
  const ws=f.sockets[0],requests=ws.sent.length;
  n.realMode.onclick();n.demoMode.onclick();n.realMode.onclick();
  assert.equal(n.signalStage.hidden,true);
  assert.equal(n.timeValue.textContent,stamp);
  assert.equal(n.lastFlag.textContent,'Live');
  assert.equal(f.haptic.length,1);
  assert.equal(f.sockets.length,1);
  assert.equal(ws.sent.length,requests);
  assert.ok(!ws.closed);
  f.advance(900);f.timeout(900);
  assert.equal(n.outlook.textContent,'Analyzing…');
  assert.equal(n.lastFlag.textContent,'Past');
  assert.equal(n.modeLabel.textContent,'REAL');
});

test('document PiP and video PiP follow the selector without reopening or flashing Demo',async()=>{
  const f=await fixture({pip:true});
  f.reply(frame(0));await f.n.pinBtn.onclick();
  const heading=f.pop.document.body.children[0].children[0];
  assert.equal(heading.textContent,'EUR/USD OTC · 5s · Demo');
  f.n.realMode.onclick();
  assert.equal(heading.textContent,'EUR/USD OTC · 5s · Real');
  assert.equal(f.win.documentPictureInPicture.requests,1);
  await f.n.pinBtn.onclick();

  const g=await fixture({saved:f.saved,video:true,platform:'tdesktop'});
  g.reply(frame(0));g.n.pinBtn.fire('pointerdown');
  assert.ok(g.paint.includes('REAL'));
  assert.ok(!g.paint.includes('DEMO'));
  await g.n.pinBtn.onclick();
  assert.ok(!g.paint.includes('DEMO'));
  const player=g.doc.pictureInPictureElement, before=g.paint.length;
  g.n.demoMode.onclick();
  assert.ok(g.paint.slice(before).includes('DEMO'));
  assert.equal(g.doc.pictureInPictureElement,player);
  assert.equal(g.n.pinBtn['aria-pressed'],'true');
  await g.n.pinBtn.onclick();
  assert.ok(g.trackStopped());
});

test('signal score uses only decided calls, refreshes a live sheet and never double counts',async()=>{
  const f=await fixture(), n=f.n;
  assert.equal(n.scoreRate.textContent,'');
  f.reply({...frame(0),score:score({since_ms:null})});
  assert.equal(n.scoreWins.textContent,'0');
  assert.equal(n.scoreLosses.textContent,'0');
  assert.equal(n.scoreRate.textContent,'—');
  assert.equal(n.scoreMeter.dataset.ready,'no');
  n.scoreBtn.onclick();
  assert.ok(n.scoreSheet.open);
  const packet={...frame(),score:score({wins:2,losses:1,ties:17,skipped:9,pending:true})};
  f.reply(packet);f.reply(packet);f.reply(packet);
  assert.equal(n.scoreRate.textContent,'66.7%');
  assert.equal(n.scorePercent.textContent,'66.7%');
  assert.equal(n.winDetail.textContent,'2 wins');
  assert.equal(n.lossDetail.textContent,'1 loss');
  assert.equal(n.scoreDecided.textContent,'3 decided');
  assert.equal(n.scoreTies.textContent,'17');
  assert.equal(n.scoreSkipped.textContent,'9');
  assert.equal(n.scorePending.textContent,'1');
  assert.match(n.scoreSince.textContent,/All tracked signals/);
  assert.equal(n.signalStage.hidden,true);
  n.scoreHistory.onclick();
  assert.ok(!n.scoreSheet.open);
  assert.equal(n['view-history'].hidden,false);
  n.historyScore.onclick();assert.ok(n.scoreSheet.open);
  f.events.back();assert.ok(!n.scoreSheet.open);
  f.tabs[0].onclick();
  n.realMode.onclick();
  assert.equal(n.scoreRate.textContent,'66.7%');
  assert.equal(f.sockets.length,1);
  assert.deepEqual(f.calls.map(c=>c.path),['/api/me']);
});

test('last signal, selected call and History all resolve without a new signal or a full history',async()=>{
  const f=await fixture({video:true}),n=f.n;
  f.reply({...frame(),score:score({pending:true})});
  n.signalCard.onclick();
  await n.pinBtn.onclick();
  n.lastBtn.onclick();
  assert.equal(n.detailResult.textContent,'Pending');
  f.advance(5100);
  const settlement={...frame(0,start+5100),held_ms:5100,history:undefined,
    score:score({wins:1}),last_result:{...call(1),result:'win',offset_ms:-190}};
  f.reply(settlement);
  assert.equal(n.lastFlag.textContent,'Past');
  assert.equal(n.myWins.textContent,'0');
  assert.equal(n.detailState.textContent,'Past call · not live');
  assert.match(n.detailResult.textContent,/Win.*190 ms before/);
  assert.equal(n.scoreRate.textContent,'100.0%');
  assert.equal(n.outlook.textContent,'Analyzing…');
  assert.ok(f.paint.some(t=>/Past:.*HIGHER/.test(t)));
  assert.ok(!f.paint.some(t=>/Past:.*(Win|Loss)/.test(t)));
  n.backToLive.onclick();n.historyBtn.onclick();
  const row=n.historyList.children[0].children[0];
  assert.equal(row.children[2].textContent,'Win');
  assert.equal(row.children[2].dataset.result,'win');
  assert.equal(row.dataset.active,'no');
  await n.pinBtn.onclick();
});

test('wins, losses, ties, skips, stale scores and disconnected storage are not conflated',async()=>{
  const f=await fixture(),n=f.n;
  for(const [result,offset_ms,word] of [['loss',55,'55 ms after'],['tie',0,'At expiry'],['skipped',null,'Incomplete data']]){
    const data=frame(0);
    Object.assign(data.history[0],{result,offset_ms});
    f.reply({...data,score:score({losses:3,ties:1,skipped:2,scope:'session'})});
    n.lastBtn.onclick();
    assert.ok(n.detailResult.textContent.includes(word));
    assert.equal(n.lastFlag.textContent,'Past');
    assert.equal(n.detailResult.dataset.result,result);
    assert.equal(n.scoreRate.textContent,'0.0%');
    assert.match(n.scoreSince.textContent,/session only/);
    n.backToLive.onclick();
  }
  f.reply({...frame(),score:score({wins:12345,losses:12345,scope:'cached'})});
  assert.equal(n.scoreWins.textContent,'12,345');
  assert.equal(n.scoreLosses.textContent,'12,345');
  assert.equal(n.scoreRate.textContent,'50.0%');
  assert.equal(n.stageStats.hidden,true);
  assert.equal(n.stageWins.textContent,'0 W');
  assert.match(n.scoreSince.textContent,/sync unavailable/i);
  for(const broken of [undefined,score({wins:-1}),score({losses:'30'}),score({since_ms:1e20}),score({scope:'wrong'})]){
    f.reply({...frame(),score:broken});
    assert.equal(n.scoreRate.textContent,'—');
    assert.equal(n.scoreWins.textContent,'—');
    assert.equal(n.stageStats.hidden,true);
    assert.equal(n.outlook.textContent,'HIGHER');
  }
});

test('both floating surfaces show MY selected win percentage, never the global market score',async()=>{
  for(const video of [false,true]){
    const log=journalFixture([record('win'),record('win',start-22000),record('loss',start-32000),record('tie',start-42000)],
      [record('loss')]);
    const f=await fixture({video,pip:!video,platform:video?'tdesktop':'web',log,stored:true});
    f.reply({...frame(0),score:score({wins:8,losses:12})});
    await f.n.pinBtn.onclick();
    const strip=f.pop.document.body.children[3];
    assert.equal(f.n.topRate.textContent,'66.7%');
    const before=f.doc.pictureInPictureElement;
    if(video){
      assert.ok(f.paint.includes('W 2') && f.paint.includes('L 1'));
      assert.ok(!f.paint.includes('W 8'));
      assert.ok(f.ink.some(p=>p.s==='My rate 66.7%'&&p.x<60&&p.y>300));
      assert.ok(f.ink.every(p=>p.y>100&&p.y<=340));
    }else{
      assert.equal(strip.hidden,false);
      assert.deepEqual(strip.children.map(x=>x.textContent),['My rate 66.7%','W 2','L 1']);
    }
    f.n.realMode.onclick();
    f.reply({...frame(0),score:score({wins:123,losses:12})});
    assert.equal(f.n.topRate.textContent,'0.0%');
    assert.equal(f.doc.pictureInPictureElement,before);
    if(video) assert.ok(f.paint.includes('My rate 0.0%'));
    else assert.deepEqual(strip.children.map(x=>x.textContent),['My rate 0.0%','W 0','L 1']);
    await f.n.pinBtn.onclick();
  }
});

test('disconnecting does not leave a pending score stuck on screen',async()=>{
  const f=await fixture(),n=f.n;
  const frameNow={...frame(),score:score({wins:6,losses:4,pending:true})};
  f.reply(frameNow);
  f.advance(2700);f.tick();
  assert.match(n.scoreSince.textContent,/Last received/);
  assert.equal(n.scoreRate.textContent,'60.0%');
  assert.equal(n.scorePending.textContent,'—');
  f.reply({...frameNow,server_ms:start+2700,sample_ms:start+2700,
    fresh_until_ms:start+5150,held_ms:2700,trace:undefined});
  assert.equal(n.scorePending.textContent,'1');
  assert.match(n.scoreSince.textContent,/All tracked/);
});

test('a result for another call cannot be attached to the current history row',async()=>{
  const f=await fixture(),n=f.n;
  f.reply(frame(0));
  for(const patch of [{issued_ms:start-1},{side:1},{offset_ms:1700},{result:'unexpected'}]){
    f.reply({...frame(0),history:undefined,
      last_result:{...call(-1,start-20000),offset_ms:0,result:'win',...patch}});
    assert.equal(n.lastFlag.textContent,'Past');
  }
});

test('outside Telegram there is no market connection, account read or writable button',async()=>{
  const f=await fixture({guest:true});
  assert.equal(f.sockets.length,0);
  assert.equal(f.calls.length,0);
  assert.equal(f.n.launch.hidden,false);
  f.n.realMode.onclick();
  assert.ok(!f.saved.has(modePreference));
  await f.n.testBtn.onclick();
  assert.equal(f.calls.length,0);
});

test('opening the Mini App starts a signed connection without sending anything to chat',async()=>{
  const f=await fixture(),s=f.sockets[0];
  assert.equal(s.url,'wss://example.test/api/live');
  assert.equal(s.sent[0].initData,signed);
  assert.equal(s.sent[0].after,-1);
  assert.deepEqual(f.calls.map(c=>c.path),['/api/me']);
  f.reply();
  assert.equal(s.sent[1].initData,undefined);
  assert.equal(s.sent[1].after,10);
  assert.equal(f.n.outlook.textContent,'HIGHER');
  assert.equal(f.n.lastFlag.textContent,'Live');
  assert.equal(f.n.status.textContent,'Live');
  assert.equal(f.haptic.length,1);
  assert.equal(f.n.moves.children.length,4);
  assert.equal(f.n.watchBtn.textContent,'Start banners · 5 min');
  assert.ok(![...f.saved.values()].includes(signed));
});

test('holds only a fresh five-second call; stale and delayed responses clear all arrows',async()=>{
  const f=await fixture({stored:true}),n=f.n;
  f.reply();
  f.advance(2451);f.tick();
  assert.equal(n.outlook.textContent,'No data');
  assert.equal(n.topSide.textContent,'No data');
  assert.equal(n.lastFlag.textContent,'Past');
  f.advance(5000);
  f.reply(frame(-1));
  assert.notEqual(n.outlook.textContent,'LOWER');
  assert.equal(n.lastFlag.textContent,'Past');
  const g=await fixture();
  g.reply();
  g.advance(4000);
  g.reply({...frame(1,start+4000),call:call(1),history:[call(1)],held_ms:4000});
  assert.equal(g.n.outlook.textContent,'HIGHER');
  g.advance(1000);g.tick();
  assert.equal(g.n.outlook.textContent,'Analyzing…');
  assert.equal(g.n.lastFlag.textContent,'Past');
});

test('a clock rollback, wrong symbol, malformed duration or transport failure cannot show a call',async()=>{
  const f=await fixture();f.reply();
  f.wallJump(-10000);f.tick();
  assert.equal(f.n.outlook.textContent,'No data');
  for(const edit of [{symbol:'EUR/USD'},{instrument:'fx.EURUSD'},{period_seconds:60},
    {call:{...call(1),expires_ms:start+9000}},{call:{...call(1),side:0}},{moves:[3]}]){
    const g=await fixture();
    g.reply({...frame(),...edit});
    assert.equal(g.n.outlook.textContent,'No data');
  }
  const h=await fixture();
  h.reply();
  h.sockets[0].onclose();
  assert.equal(h.n.status.textContent,'Offline');
  h.timeout(0);await flush();
  assert.equal(h.calls.at(-1).path,'/api/live');
  assert.equal(h.n.outlook.textContent,'HIGHER');
});

test('HTTP fallback waits for changes and explicitly releases its viewing lease',async()=>{
  const f=await fixture({http:true});
  assert.equal(f.n.outlook.textContent,'HIGHER');
  f.timeout(24);await flush();
  const sent=f.calls.filter(c=>c.path==='/api/live');
  assert.equal(sent.length,2);
  assert.equal(sent[1].body.after,10);
  assert.equal(sent[1].body.last_ms,start);
  f.doc.hidden=true;f.doc.fire('visibilitychange');
  assert.equal(f.calls.at(-1).body.leave,true);
  assert.equal(f.n.outlook.textContent,'Paused');
  assert.equal(f.n.lastFlag.textContent,'Past');
});

test('invalid Telegram launch data locks the scanner and does not retry as a guest',async()=>{
  const f=await fixture({http:true,failure:401});
  assert.equal(f.n.launch.hidden,false);
  assert.equal(f.n.desk.hidden,true);
  assert.match(f.n.launchHint.textContent,/Telegram/);
  assert.ok(f.calls.every(c=>c.body.initData===signed));
  f.events.activated();f.tick();
  assert.equal(f.calls.filter(c=>c.path==='/api/live'&&!c.body.leave).length,1);
});

test('last call stays reviewable, history is filterable, past calls cannot become active',async()=>{
  const f=await fixture(),n=f.n;
  f.reply(frame(0));
  assert.equal(n.outlook.textContent,'Analyzing…');
  assert.equal(n.lastFlag.textContent,'Past');
  n.lastBtn.onclick();
  assert.equal(n.detailSheet.open,true);
  assert.equal(n.detailState.textContent,'Past call · not live');
  assert.match(n.detailSide.textContent,/LOWER/);
  n.backToLive.onclick();
  f.reply();
  n.historyBtn.onclick();
  assert.equal(n.historyList.children.length,2);
  n.downFilter.onclick();
  assert.equal(n.historyList.children.length,1);
  n.upFilter.onclick();
  n.historyList.children[0].children[0].onclick();
  assert.equal(n.detailState.textContent,'Live call');
  f.advance(3000);f.tick();
  assert.equal(n.detailState.textContent,'Past call · not live');
});

test('hiding and Telegram minimization both stop listening; resume is automatic',async()=>{
  const f=await fixture();f.reply();
  f.events.deactivated();
  assert.equal(f.sockets[0].closed,true);
  assert.equal(f.n.outlook.textContent,'Paused');
  f.events.activated();
  assert.equal(f.sockets.length,2);
  f.open();f.reply(frame(-1));
  assert.equal(f.n.outlook.textContent,'LOWER');
  f.doc.hidden=true;f.doc.fire('visibilitychange');
  assert.equal(f.sockets[1].closed,true);
  f.doc.hidden=false;f.doc.fire('visibilitychange');
  assert.equal(f.sockets.length,3);
  f.win.fire('offline');
  assert.equal(f.sockets[2].closed,true);
  f.win.fire('online');
  assert.equal(f.sockets.length,4);
});

test('Mini App pin, chat pin, test and banner consent are separate actions',async()=>{
  const f=await fixture(),n=f.n;
  f.reply();
  n.displayBtn.onclick();
  n.barToggle.checked=true;n.barToggle.onchange();
  assert.equal(n.topBar.hidden,false);
  assert.equal(n.head.classList.contains('sticky'),true);
  assert.equal(f.calls.length,1);
  assert.deepEqual([...f.saved.values()],['1']);
  n.chatToggle.checked=true;await n.chatToggle.onchange();
  assert.equal(f.calls.at(-1).path,'/api/pin');
  assert.equal(f.calls.at(-1).body.enabled,true);
  f.events.back();
  f.tabs[3].onclick();
  assert.equal(n.topBar.hidden,false);
  n.topJump.onclick();
  assert.equal(n['view-signals'].hidden,false);
  n.topClose.onclick();assert.equal(n.topBar.hidden,true);
  n.alertBtn.onclick();
  assert.equal(n.watchBtn.disabled,false);
  await n.watchBtn.onclick();
  assert.equal(f.calls.at(-1).path,'/api/watch');
  assert.equal(f.calls.at(-1).body.enabled,true);
  assert.equal(n.alertStatus.textContent,'On');
  await n.watchBtn.onclick();
  assert.equal(f.calls.at(-1).body.enabled,false);
  await n.testBtn.onclick();
  assert.equal(n.testBtn.disabled,true);
  assert.equal(f.calls.at(-1).path,'/api/test');
});

test('no external links or invented overlay if Telegram does not support picture-in-picture',async()=>{
  for(const pip of [false,'blocked']){
    const f=await fixture({pip});
    await f.n.pinBtn.onclick();
    assert.equal(f.n.pinSheet.open,true);
    assert.equal(f.n.pinMark.hidden,true);
    assert.equal(f.n.floatBtn.hidden,!pip);
    assert.match(f.n.floatHint.textContent,/Telegram/);
    f.n.pinBanners.onclick();
    assert.equal(f.n.alertSheet.open,true);
    assert.equal(f.calls.length,1);
  }
});

test('document PiP follows the signal, can show last, and stays active with parent hidden',async()=>{
  const f=await fixture({pip:true});
  f.reply();
  await f.n.pinBtn.onclick();
  const [head,side,time]=f.pop.document.body.children;
  assert.match(side.textContent,/HIGHER/);
  assert.match(time.textContent,/UTC/);
  assert.doesNotMatch(JSON.stringify(f.pop.document.body.children),/TEST_ONLY_TELEGRAM_DATA/);
  f.doc.hidden=true;f.doc.fire('visibilitychange');f.events.deactivated();
  assert.ok(!f.sockets[0].closed);
  f.advance(2500);f.pop.tick();
  assert.equal(side.textContent,'No data');
  head.children[1].onclick();
  assert.equal(head.children[0].textContent,'Past call · not live');
  assert.match(side.textContent,/HIGHER/);
  f.advance(3500);
  f.reply({...frame(-1,start+6000),held_ms:6000});
  assert.match(side.textContent,/LOWER/);
  assert.equal(head.children[0].textContent,'EUR/USD OTC · 5s · Demo');
  f.pop.close();
  assert.equal(f.sockets[0].closed,true);
});

test('video PiP draws only the scanner and releases its canvas track',async()=>{
  const f=await fixture({video:true});
  f.reply(frame(-1));
  f.n.pinBtn.fire('pointerdown');
  await f.n.pinBtn.onclick();
  assert.equal(f.n.floatBtn.hidden,false);
  assert.ok(f.paint.some(t=>t.includes('LOWER')));
  assert.ok(f.paint.every(t=>!t.includes(signed)));
  f.advance(2600);f.tick();
  assert.ok(f.paint.includes('No data'));
  await f.n.floatBtn.onclick();
  assert.equal(f.trackStopped(),true);
  const g=await fixture({video:'blocked'});
  await g.n.pinBtn.onclick();
  assert.equal(g.trackStopped(),true);
  assert.equal(g.n.pinMark.hidden,true);
  assert.equal(g.n.pinSheet.open,true);
  assert.equal(g.n.floatBtn.disabled,false);
});

test('settings store failure does not disable the signal stream',async()=>{
  const f=await fixture({storage:false});
  f.reply();
  assert.equal(f.n.outlook.textContent,'HIGHER');
  assert.equal(f.n.chatToggle.disabled,true);
  assert.equal(f.n.testBtn.disabled,true);
  assert.match(f.n.banner.textContent,/independent/);
});

test('reduced motion and vibrate switch both silence new-call haptics',async()=>{
  const f=await fixture({reduced:true});f.reply();
  assert.equal(f.haptic.length,0);
  const g=await fixture();
  g.n.vibrate.checked=false;g.n.vibrate.onchange();g.reply();
  assert.equal(g.haptic.length,0);
});

test('live cover appears once per call, dismisses without losing the feed, and expires safely',async()=>{
  const f=await fixture(),n=f.n;
  f.reply(frame(-1));
  assert.equal(n.signalStage.hidden,false);
  assert.equal(n.signalWord.textContent,'LOWER');
  assert.equal(n.signalStage.dataset.tone,'down');
  assert.match(n.signalTime.textContent,/UTC/);
  assert.equal(f.doc.body.classList.contains('showingCall'),true);
  n.signalCard.onclick();
  assert.equal(n.signalStage.hidden,true);
  assert.equal(n.outlook.textContent,'LOWER');
  f.reply(frame(-1));
  assert.equal(n.signalStage.hidden,true);
  assert.equal(f.haptic.length,1);
  f.advance(5200);
  f.reply({...frame(1,start+5200),held_ms:5200});
  assert.equal(n.signalWord.textContent,'HIGHER');
  assert.equal(n.signalStage.hidden,false);
  f.advance(2450);
  f.tick();
  assert.equal(n.signalStage.hidden,true);
  assert.equal(n.lastFlag.textContent,'Past');
  assert.equal(n.movementLine.d,'');
  assert.equal(n.momentumValue.textContent,'—');
  assert.equal(n.activityBars.children.length,0);
  assert.equal(f.doc.body.classList.contains('showingCall'),false);
});

test('large calls do not take over other tabs or sheets and can be turned off locally',async()=>{
  const f=await fixture(),n=f.n;
  f.reply(frame(0));
  n.trendCard.onclick();
  assert.equal(n.infoSheet.open,true);
  f.reply();
  assert.equal(n.signalStage.hidden,true);
  f.events.back();f.tabs[2].onclick();
  f.advance(5000);
  f.reply({...frame(-1,start+5000),held_ms:5000});
  assert.equal(n.signalStage.hidden,true);
  f.tabs[3].onclick();
  n.fullCalls.checked=false;n.fullCalls.onchange();
  assert.equal(f.saved.get('tradergpt.otc.largeCards.v1'),'0');
  f.tabs[0].onclick();
  f.advance(5000);f.reply({...frame(1,start+10000),held_ms:5000});
  assert.equal(n.signalStage.hidden,true);
  assert.equal(n.outlook.textContent,'HIGHER');
  assert.equal(f.calls.length,1);
});

test('one tap tries document then video; closing clears the indicator even with other pins on',async()=>{
  const f=await fixture({pip:'blocked',video:true,stored:true});
  f.reply();
  const n=f.n;
  n.chatToggle.checked=true;await n.chatToggle.onchange();
  assert.equal(n.pinMark.hidden,true);
  assert.equal(n.pinBtn['aria-pressed'],'false');
  n.pinBtn.fire('pointerdown');
  await n.pinBtn.onclick();
  assert.equal(n.pinBtn['aria-pressed'],'true');
  assert.equal(n.pinMark.hidden,false);
  assert.equal(n.pinStatus.textContent,'Floating');
  assert.match(n.floatLabel.textContent,/Close/);
  assert.equal(f.paint.includes('↗ HIGHER'),true);
  f.doc.hidden=true;f.doc.fire('visibilitychange');f.events.deactivated();
  assert.ok(!f.sockets[0].closed);
  f.advance(2600);f.tick();
  assert.equal(f.paint.some(x=>x.startsWith('Past: ↗ HIGHER')),true);
  await n.pinBtn.onclick();
  assert.equal(f.sockets[0].closed,true);
  assert.equal(n.pinMark.hidden,true);
  assert.equal(n.pinBtn['aria-pressed'],'false');
  assert.equal(n.topBar.hidden,false);
  assert.equal(n.chatToggle.checked,true);
  assert.deepEqual(f.calls.map(c=>c.path),['/api/me','/api/pin']);
});

test('embedded Telegram skips document mode and video failure is never reported as success',async()=>{
  const f=await fixture({pip:true,video:true,embed:true});
  f.reply();
  await f.n.pinBtn.onclick();
  assert.equal(f.pop.document.body.children.length,0);
  assert.equal(f.n.pinMark.hidden,false);
  assert.ok(f.paint.includes('↗ HIGHER'));
  await f.n.pinBtn.onclick();
  for(const video of ['unconfirmed','blocked','no-play']){
    const g=await fixture({video});
    await g.n.pinBtn.onclick();
    assert.equal(g.n.pinSheet.open,true);
    assert.equal(g.n.pinBtn['aria-pressed'],'false');
    assert.ok(g.trackStopped());
    assert.equal(g.n.floatBtn.disabled,false);
    assert.equal(g.calls.length,1);
  }
});

test('when native activation is consumed the user can explicitly retry video mode',async()=>{
  const f=await fixture({pip:'blocked',video:true,gesture:false});f.reply();
  await f.n.pinBtn.onclick();
  assert.equal(f.n.pinSheet.open,true);
  assert.equal(f.n.pinMark.hidden,true);
  assert.match(f.n.floatHint.textContent,/another tap/);
  await f.n.floatBtn.onclick();
  assert.equal(f.n.pinSheet.open,false);
  assert.equal(f.n.pinMark.hidden,false);
  await f.n.pinBtn.onclick();
  assert.equal(f.trackStopped(),true);
});

test('a hung or closed window request recovers; late success cannot create a ghost window',async()=>{
  for(const opts of [{pip:'hang'},{video:'slow'},{pip:'closed'}]){
    const f=await fixture(opts);
    const pending=f.n.pinBtn.onclick();
    if(opts.pip!=='closed'){
      assert.equal(f.n.pinBtn.disabled,true);
      f.timeout(3200);
    }
    await pending;
    assert.equal(f.n.pinMark.hidden,true);
    assert.equal(f.n.pinSheet.open,true);
    assert.equal(f.n.pinBtn.disabled,false);
    if(opts.video)assert.equal(f.trackStopped(),true);
    if(f.win.finish){
      f.win.finish();await flush();
      assert.equal(f.pop.closed,true);
      assert.equal(f.n.pinMark.hidden,true);
    }
  }
});

test('wrong totals, duplicate rows and missing entries cannot invent a personal loss',async()=>{
  const valid=ledger('demo',[record('win')],null,1);
  for (const demo of [
    {...valid,loss:1,win:0},{...valid,net_cents:-1000},{...valid,entries:[]},
    {...valid,entries:[...valid.entries,...valid.entries],win:2,net_cents:1800}
  ]) {
    const log=journalFixture();
    log.serve=async()=>({journals:{demo,real:ledger('real')}});
    const f=await fixture({log}),n=f.n;
    n.myTradeBtn.onclick();
    assert.equal(n.stripLosses.textContent,'—');
    assert.ok(n.tradeDown.disabled);
    assert.ok(!n.retryJournal.hidden);
    assert.equal(writes(f).length,0);
  }
});

test('a full personal history stays readable, and deletion makes room without dropping old rows',async()=>{
  const records=Array.from({length:10000},(_,i)=>record('win',start-(i+1)*5001));
  const f=await fixture({log:journalFixture(records)}),n=f.n;
  n.myTradeBtn.onclick();
  assert.equal(n.myWins.textContent,'10,000');
  assert.equal(n.myRate.textContent,'100.0%');
  assert.match(n.journalNotice.textContent,/full/);
  assert.ok(n.tradeUp.disabled);
  await n.tradeDown.onclick();
  assert.equal(writes(f).length,0);
  n.journalList.children[0].children[1].onclick();
  await n.eraseTrades.onclick();
  assert.equal(n.myWins.textContent,'9,999');
  assert.ok(!n.tradeUp.disabled);
  assert.equal(f.log.db.demo.at(-1).id,start-10000*5001);
});

test('an overlapping account refresh cannot reverse a win or repeat a lost save',async()=>{
  const log=journalFixture();
  const f=await fixture({log,stored:true}),n=f.n;
  n.myTradeBtn.onclick();
  await n.tradeDown.onclick();
  const original=log.serve;
  let release;
  log.serve=async(b,t)=>{
    const result=await original(b,t);
    if(!b.action && !release) await new Promise(resolve=>{release=resolve;});
    if(b.action?.kind==='confirm')throw Error('lost acknowledgement');
    return result;
  };
  f.advance(11000);f.tick();await flush();
  assert.equal(typeof release,'function');
  await n.resultWin.onclick();
  release();await flush();
  assert.ok(n.resultLoss.disabled);
  f.tick();await flush();
  assert.equal(n.myRate.textContent,'100.0%');
  assert.equal(n.topRate.textContent,'100.0%');
  assert.equal(n.myLosses.textContent,'0');
  assert.equal(n.tradePending.hidden,true);
  assert.equal(writes(f).length,2);
  assert.equal(log.db.demo.length,1);
});

test('failed save stays unconfirmed, never auto-retries and leaves the original pending row intact',async()=>{
  const log=journalFixture(),f=await fixture({log}),n=f.n;
  n.myTradeBtn.onclick();
  await n.tradeUp.onclick();
  const original=log.serve;
  log.serve=async(b,t)=>b.action?.kind==='confirm'?{status:503}:original(b,t);
  f.advance(5100);f.tick();await n.resultLoss.onclick();
  assert.match(n.journalNotice.textContent,/Save not confirmed/);
  assert.ok(!n.tradePending.hidden);
  assert.equal(n.myLosses.textContent,'0');
  f.advance(15000);f.tick();await flush();
  assert.equal(writes(f).length,2);
  assert.equal(n.myRate.textContent,'—');
  assert.ok(!n.resultWin.disabled);
});

test('WebKit presentation and a frozen document release local media and viewing leases',async()=>{
  const f=await fixture({video:true,webkit:true});
  f.reply();
  await f.n.pinBtn.onclick();
  assert.equal(f.n.pinMark.hidden,false);
  f.doc.fire('freeze');await flush();
  assert.equal(f.sockets[0].closed,true);
  assert.equal(f.trackStopped(),true);
  assert.equal(f.n.pinMark.hidden,true);
  f.doc.fire('resume');await flush();
  assert.equal(f.sockets.length,2);
});

test('relative plots use only bounded, contiguous observation bands, not speculative prices',async()=>{
  const f=await fixture();
  f.reply(frame(0));
  assert.match(f.n.movementLine.d,/^M1 /);
  assert.doesNotMatch(f.n.momentumLine.d,/NaN|Infinity/);
  assert.equal(f.n.activityBars.children.length,4);
  assert.equal(f.n.momentumValue.textContent,'+67');
  assert.equal(f.n.alignmentValue.textContent,'2 / 3');
  assert.equal(f.n.activityValue.textContent,'Low');
  assert.equal(f.n.trendValue.textContent,'Rising');
  f.advance(100);f.reply({...frame(0,start+100),trace:[[start+100,0]]});
  assert.equal(f.n.movementLine.d,'');
  assert.equal(f.n.trendValue.textContent,'—');
  for(const trace of [[[start-3000,0],[start,1]],[[start,5]],[[start,3.5]],[[start-1,1]],
    [[start,0],[start,1]],[[start,1,2]],Array(41).fill([start,1]),null]){
    const g=await fixture();
    g.reply({...frame(1),trace});
    assert.equal(g.n.outlook.textContent,'No data');
    assert.equal(g.n.movementLine.d,'');
    assert.equal(g.n.signalStage.hidden,true);
  }
});

test('five-second metrics skip the left boundary, while trend retains earlier movement',async()=>{
  const f=await fixture();
  const data=runInContext('marketSeries([[1,0],[1000,-4],[2600,0],[4200,1],[6000,2]])',f.ctx);
  assert.deepEqual(Array.from(data.values),['+100','Falling','2 / 2','Low']);
  const flat=runInContext('marketSeries([[10,0],[1350,0],[2600,0]])',f.ctx);
  assert.deepEqual(Array.from(flat.values),['0','Flat','Flat','Flat']);
  assert.deepEqual(Array.from(runInContext('marketSeries([]).values',f.ctx)),['—','—','—','—']);
  assert.equal(runInContext('lineShape([0,0,0], 100, 24).y',f.ctx),12);
});

test('the new view is self-hosted and there is no external pop-out or credential relay',()=>{
  assert.match(html,/id="signalStage"/);
  assert.match(html,/id="activityBars"/);
  assert.match(html,/id="floatDock"/);
  assert.match(css,/--bg:#000000/);
  assert.match(css,/url\('\/static\/inter-latin\.woff2'\)/);
  assert.doesNotMatch(js,/window\.open|window\.location|sendBeacon|openLink\(|navigator\.clipboard|requestNotificationPermission|postMessage\(/);
  assert.doesNotMatch(asset('float.js'),/initData|fetch\(|https?:\/\/|localStorage/);
});

test('deadline removes a direction without waiting for the next sample or the poll interval',async()=>{
  const f=await fixture({pip:true}); f.reply();
  await f.n.pinBtn.onclick();
  const c=call(1,start);
  // A fresh sample arrives near the end of this same signal, not a new one.
  f.advance(4500);
  f.reply({...frame(1,start+4500),call:c,history:[c],held_ms:4500});
  assert.equal(f.n.signalStage.hidden,false);
  f.advance(500);f.timeout(500);
  assert.equal(f.n.signalStage.hidden,true);
  assert.equal(f.n.lastFlag.textContent,'Past');
  assert.equal(f.pop.document.body.children[1].textContent,'Analyzing…');
  assert.equal(f.n.movementLine.d.startsWith('M1 '),true);
});

test('missing native exit events clear the floating badge and release the hidden session',async()=>{
  for(const opts of [{pip:true},{video:true}]){
    const f=await fixture(opts);f.reply();
    await f.n.pinBtn.onclick();
    f.doc.hidden=true;f.doc.fire('visibilitychange');
    assert.ok(!f.sockets[0].closed);
    if(opts.pip)f.pop.closed=true;
    else f.doc.pictureInPictureElement=null;
    f.tick();await flush();
    assert.equal(f.n.pinMark.hidden,true);
    assert.equal(f.n.pinBtn['aria-pressed'],'false');
    assert.equal(f.sockets[0].closed,true);
    if(opts.video)assert.equal(f.trackStopped(),true);
  }
});

test('stable time ticks do not churn bars; a new sample reuses them, then stale data clears them',async()=>{
  const f=await fixture();f.reply(frame(0));
  const first=f.n.activityBars.children[0];
  let changes=0;
  const previous=f.n.lastBtn.setAttribute.bind(f.n.lastBtn);
  f.n.lastBtn.setAttribute=(...args)=>{changes++;previous(...args);};
  f.advance(200);f.tick();
  assert.equal(changes,0);
  f.advance(1400);
  f.reply({...frame(0,start+1600),held_ms:1600});
  assert.equal(f.n.activityBars.children[0],first);
  f.advance(2450);f.timeout(2450);
  assert.equal(f.n.activityBars.children.length,0);
  assert.equal(f.n.outlook.textContent,'No data');
});

test('a native surface must stay open through the handoff before a floating badge appears', async()=>{
  for(const opts of [{pip:true},{video:true}]){
    const f=await fixture({...opts,manualHandoff:true});f.reply();
    const pending=f.n.pinBtn.onclick();
    await flush();
    assert.equal(f.n.pinBtn.disabled,true);
    assert.equal(f.n.pinMark.hidden,true);
    assert.equal(f.n.pinBtn['aria-pressed'],'false');
    assert.equal(f.n.floatLabel.textContent,'Opening…');
    if(opts.pip)f.pop.close();
    else await f.doc.exitPictureInPicture();
    f.timeout(360);
    await pending;
    assert.equal(f.n.pinBtn.disabled,false);
    assert.equal(f.n.pinMark.hidden,true);
    assert.equal(f.n.pinSheet.open,true);
    assert.match(f.n.floatHint.textContent,/Telegram/);
    assert.equal(f.calls.length,1);
  }
});

test('a hidden or detached document falls back to video, not a bogus system pin',async()=>{
  for(const pip of ['hidden','detached']){
    const f=await fixture({pip,video:true});
    f.reply();
    await f.n.pinBtn.onclick();
    assert.equal(f.pop.closed,true);
    assert.equal(f.n.pinMark.hidden,false);
    assert.ok(f.doc.pictureInPictureElement);
    assert.ok(f.paint.includes('↗ HIGHER'));
    await f.n.pinBtn.onclick();
    assert.equal(f.trackStopped(),true);
  }
});

test('leaving during the native handoff cannot reopen a window or keep the feed running',async()=>{
  const f=await fixture({pip:true,video:true,manualHandoff:true});f.reply();
  const pending=f.n.pinBtn.onclick();
  await flush();
  f.win.fire('pagehide');f.timeout(360);
  await pending;
  assert.equal(f.n.pinMark.hidden,true);
  assert.ok(f.pop.closed);
  assert.equal(f.sockets.length,1);
  assert.equal(f.sockets[0].closed,true);
  assert.ok(!f.doc.pictureInPictureElement);
});

test('Telegram Desktop goes straight to native video and keeps text below the origin bar',async()=>{
  const f=await fixture({platform:'tdesktop',pip:'hidden',video:true,gesture:false});
  const n=f.n;
  f.reply(frame(1));
  n.pinBtn.fire('pointerdown');
  await n.pinBtn.onclick();
  assert.equal(f.win.documentPictureInPicture.requests,0);
  assert.ok(f.doc.pictureInPictureElement);
  assert.equal(n.pinBtn['aria-pressed'],'true');
  assert.equal(n.pinSheet.hidden || !n.pinSheet.open,true);
  assert.ok(f.paint.includes('↗ HIGHER'));
  assert.ok(f.paint.includes('DEMO'));
  assert.ok(f.ink.every(p=>p.y>100 && p.y<=340));
  f.doc.hidden=true;
  f.events.deactivated();
  f.advance(2500);
  f.tick();
  assert.ok(f.paint.at(-1).startsWith('Past: ↗ HIGHER'));
  assert.equal(f.sockets[0].closed,undefined);
  f.reply({...frame(null,start+2500),held_ms:1650});
  f.advance(1500);
  f.reply({...frame(null,start+4000),held_ms:1470});
  f.advance(1500);
  f.reply({...frame(-1,start+5500),held_ms:1470});
  assert.equal(f.paint.slice(-3)[0],'↘ LOWER');
  assert.equal(f.paint.at(-1),'My rate —');
  assert.equal(f.calls.some(r=>r.path!=='/api/me'),false);
  await n.pinBtn.onclick();
  assert.equal(f.sockets[0].closed,true);
  assert.equal(f.trackStopped(),true);
  assert.equal(n.pinMark.hidden,true);
});

test('Telegram Desktop keeps a document option if native video is missing or declined',async()=>{
  for(const video of [false,'blocked']){
    const f=await fixture({platform:'tdesktop',video,pip:true});
    f.reply(frame(null));
    await f.n.pinBtn.onclick();
    if(video){
      assert.equal(f.n.pinSheet.open,true);
      assert.equal(f.n.pinBtn['aria-pressed'],'false');
      await f.n.floatBtn.onclick();
    }
    assert.equal(f.win.documentPictureInPicture.requests,1);
    assert.equal(f.n.pinBtn['aria-pressed'],'true');
    assert.equal(f.pop.document.body.children[1].textContent,'Analyzing…');
    await f.n.pinBtn.onclick();
    assert.ok(f.pop.closed);
  }
});

const writes = f => f.calls.filter(r => r.path==='/api/trades' && r.body.action.kind!=='page');
const rowBtn = (f,i=0) => f.n.journalList.children[i].children[0];

test('personal log stays empty when watching HIGHER/LOWER through losses, expiry, pins and reconnect',async()=>{
  const f=await fixture({video:true}),n=f.n;
  f.reply({...frame(-1),score:score({wins:4500,losses:2103})});
  assert.ok(n.stageStats.hidden);
  f.advance(5200);f.tick();
  f.reply({...frame(0,start+5200),held_ms:5200,score:score({losses:2104}),
    last_result:{...call(-1),result:'loss',offset_ms:0}});
  n.myTradeBtn.onclick();
  assert.equal(n['view-trades'].hidden,false);
  assert.equal(n.tradeUp.disabled,false);
  assert.equal(n.tradeDot.hidden,true);
  assert.equal(n.myWins.textContent,'0');
  assert.equal(n.myLosses.textContent,'0');
  assert.equal(n.topRate.textContent,'—');
  assert.equal(n.myNet.textContent,'$0.00');
  assert.equal(n.clearTrades.disabled,true);
  assert.equal(n.journalList.hidden,true);
  assert.equal(n.scoreLosses.textContent,'2,104');
  await n.tradesPin.onclick();
  f.doc.hidden=true;f.doc.fire('visibilitychange');f.advance(20_000);f.tick();
  f.doc.hidden=false;f.doc.fire('visibilitychange');await flush();
  assert.ok(f.paint.includes('My rate —'));
  assert.equal(n.stripLosses.textContent,'0');
  assert.equal(writes(f).length,0);
  await n.tradesPin.onclick();
});

test('two taps cannot create duplicates; only a user-confirmed result at 5s counts',async()=>{
  const f=await fixture(),n=f.n;
  f.tabs[1].onclick();
  n.tradeStake.value='451';n.tradeStake.oninput();
  assert.equal(n.tradeReturn.textContent,'+90% ($856.90)');
  const a=n.tradeUp.onclick();
  await n.tradeDown.onclick();
  await a;
  assert.equal(writes(f).length,1);
  const {action,...who}=writes(f)[0].body;
  assert.equal(who.initData,signed);
  assert.equal(who.mode,'demo');
  assert.equal(action.kind,'start');
  assert.equal(action.side,'up');
  assert.equal(action.cents,45100);
  assert.equal(action.bps,9000);
  assert.match(action.request_id,/^[a-f0-9]{24}$/);
  assert.equal(n.tradeEntry.hidden,true);
  assert.equal(n.tradePending.hidden,false);
  assert.equal(n.tradeDot.hidden,false);
  assert.equal(n.myWins.textContent,'0');
  f.advance(4999);f.tick();
  assert.equal(n.resultWin.disabled,true);
  await n.resultLoss.onclick();
  assert.equal(writes(f).length,1);
  f.advance(1);f.tick();
  assert.equal(n.resultWin.disabled,false);
  assert.equal(n.pendingTime.textContent,'00:00');
  assert.equal(n.myLosses.textContent,'0');
  f.advance(300_000);f.tick();await flush();
  assert.equal(n.myRate.textContent,'—');
  assert.equal(n.tradePending.hidden,false);
  const first=n.resultWin.onclick();
  await n.resultLoss.onclick();
  await first;
  assert.equal(writes(f).length,2);
  assert.equal(n.myWins.textContent,'1');
  assert.equal(n.stripWins.textContent,'1');
  assert.equal(n.myNet.textContent,'+$405.90');
  assert.equal(n.topRate.textContent,'100.0%');
  assert.equal(n.journalList.children.length,1);
  assert.equal(n.tradeDot.hidden,true);
  f.tabs[0].onclick();
  f.reply({...frame(1,start+305000),held_ms:305000,score:score({losses:95})});
  assert.equal(n.stageRate.textContent,'100.0%');
  assert.equal(n.stageWins.textContent,'1 W');
  assert.equal(n.stageLosses.textContent,'0 L');
  assert.equal(n.stripLosses.textContent,'0');
  assert.equal(writes(f).length,2);
});

test('confirm, edit, delete one, cancel clear and clear recalculate only the chosen mode, including PiP',async()=>{
  const log=journalFixture([record('loss'),record('win',start-24000,'down')],[record('win')]);
  const f=await fixture({log,pip:true}),n=f.n;
  n.myTradeBtn.onclick();
  await n.tradesPin.onclick();
  const compact=f.pop.document.body.children[3].children;
  assert.equal(compact[0].textContent,'My rate 50.0%');
  assert.equal(n.myNet.textContent,'−$1.00');
  rowBtn(f).onclick();
  assert.ok(n.tradeSheet.open);
  n.editTie.onclick();
  await n.saveTrade.onclick();
  assert.equal(n.myNet.textContent,'+$9.00');
  assert.equal(n.myTies.textContent,'1');
  assert.equal(n.myRate.textContent,'100.0%');
  assert.equal(compact[0].textContent,'My rate 100.0%');
  rowBtn(f,1).onclick();n.removeTrade.onclick();
  assert.ok(n.deleteSheet.open);
  assert.match(n.deleteMessage.textContent,/DOWN/);
  n.keepTrades.onclick();
  await n.eraseTrades.onclick();
  assert.equal(writes(f).length,1);
  rowBtn(f,1).onclick();n.removeTrade.onclick();
  await n.eraseTrades.onclick();
  assert.equal(n.myRate.textContent,'—');
  assert.equal(n.myTies.textContent,'1');
  assert.equal(n.myNet.textContent,'$0.00');
  assert.equal(n.journalList.children.length,1);
  assert.equal(compact[0].textContent,'My rate —');
  await n.tradeDown.onclick();
  n.clearTrades.onclick();assert.match(n.deleteMessage.textContent,/pending trade stays/);
  n.keepTrades.onclick();
  assert.equal(n.myTies.textContent,'1');
  n.clearTrades.onclick();await n.eraseTrades.onclick();
  assert.equal(n.myTies.textContent,'0');
  assert.equal(n.journalList.hidden,true);
  assert.equal(n.tradeDot.hidden,false);
  n.tradeReal.onclick();
  assert.equal(n.topRate.textContent,'100.0%');
  assert.equal(n.myWins.textContent,'1');
  assert.equal(n.tradeDot.hidden,true);
  n.tradeDemo.onclick();
  n.discardTrade.onclick();
  await n.eraseTrades.onclick();
  assert.equal(n.tradePending.hidden,true);
  assert.equal(n.myWins.textContent,'0');
  assert.equal(n.myLosses.textContent,'0');
  assert.deepEqual(writes(f).map(c=>c.body.action.kind),['edit','delete','start','clear','cancel']);
  await n.tradesPin.onclick();
});

test('a pending trade survives re-opening; only the selected journal changes; ties never count in percentage',async()=>{
  const log=journalFixture();
  const a=await fixture({log});
  a.n.myTradeBtn.onclick();
  await a.n.tradeDown.onclick();
  const f=await fixture({log}),n=f.n;
  n.myTradeBtn.onclick();
  f.advance(5100);f.tick();
  assert.equal(n.myStripHint.textContent,'Confirm');
  assert.equal(n.myNet.textContent,'$0.00');
  n.tradeReal.onclick();assert.equal(n.tradePending.hidden,true);
  await n.tradeUp.onclick();
  f.advance(5000);f.tick();
  await n.resultTie.onclick();
  assert.equal(n.myRate.textContent,'—');
  assert.equal(n.myTies.textContent,'1');
  n.tradeDemo.onclick();
  await n.resultLoss.onclick();
  assert.equal(n.myNet.textContent,'−$10.00');
  assert.equal(n.myRate.textContent,'0.0%');
  assert.equal(n.myTies.textContent,'0');
  const g=await fixture({log});
  assert.equal(g.n.stripRate.textContent,'0.0%');
  g.n.realMode.onclick();
  assert.equal(g.n.stripRate.textContent,'—');
  assert.equal(g.n.myTies.textContent,'1');
  assert.ok(![...f.saved.values()].some(x=>String(x).includes('loss')));
});

test('payout and stake use decimal cents, never guess a result or accept malformed values',async()=>{
  const f=await fixture(),n=f.n;
  n.myTradeBtn.onclick();
  n.stakePlus.onclick();assert.equal(n.tradeStake.value,'11');
  n.stakeMinus.onclick();assert.equal(n.tradeStake.value,'10');
  for(const invalid of ['0','-1',' ','x','0.004','1e4','100000.01','1.2.3']){
    n.tradeStake.value=invalid;n.tradeStake.oninput();assert.equal(n.tradeUp.disabled,true);
    await n.tradeUp.onclick();
  }
  assert.equal(writes(f).length,0);
  n.tradeStake.value='2,75';n.tradeStake.oninput();
  n.payoutLine.onclick();
  n.payoutValue.value='100.01';n.payoutValue.oninput();
  assert.ok(n.applyPayout.disabled);
  n.payoutValue.value='87.5';n.payoutValue.oninput();
  n.applyPayout.onclick();
  assert.equal(n.tradeReturn.textContent,'+87.50% ($5.16)');
  n.tradeReal.onclick();
  assert.equal(n.tradeReturn.textContent,'+90% ($19.00)');
  n.tradeDemo.onclick();
  await n.tradeUp.onclick();
  f.advance(5000);f.tick();
  await n.resultWin.onclick();
  assert.equal(n.myNet.textContent,'+$2.41');
  assert.equal(f.log.db.demo[0].bps,8750);
});

test('pagination can delete the oldest trade and returns to the new first page',async()=>{
  const demo=Array.from({length:13},(_,i)=>record(i===12?'loss':'win',start-(i+1)*10000));
  const f=await fixture({log:journalFixture(demo)}),n=f.n;
  n.myTradeBtn.onclick();
  assert.equal(n.journalList.children.length,12);
  await n.tradeNext.onclick();
  assert.equal(n.journalList.children.length,1);
  assert.equal(n.tradeNext.disabled,true);
  assert.equal(n.tradePrev.disabled,false);
  const direct=n.journalList.children[0].children[1];assert.match(direct['aria-label'],/Delete.*loss/);
  direct.onclick();assert.ok(n.deleteSheet.open);await n.eraseTrades.onclick();
  assert.equal(writes(f)[0].body.action.id,start-130000);
  assert.equal(n.tradePages.hidden,true);
  assert.equal(n.myLosses.textContent,'0');
  assert.equal(n.journalList.children.length,12);
});

test('stale clear is refused and a saved trade survives a lost reply without a duplicate',async()=>{
  const log=journalFixture([record('win')]);
  const f=await fixture({log}),n=f.n;
  n.myTradeBtn.onclick();
  n.clearTrades.onclick();
  log.db.demo.unshift(record('loss',start-6000));log.rev.demo++;
  await n.eraseTrades.onclick();
  assert.equal(n.myRate.textContent,'50.0%');
  assert.match(n.journalNotice.textContent,/changed/);
  const original=log.serve;
  log.serve=async(b,t)=>{
    const res=await original(b,t);
    if(b.action?.kind==='confirm')throw Error('reply lost after commit');
    return res;
  };
  await n.tradeUp.onclick();
  f.advance(5000);f.tick();await n.resultWin.onclick();
  assert.equal(n.myWins.textContent,'2');
  assert.equal(n.myLosses.textContent,'1');
  assert.equal(n.tradePending.hidden,true);
  assert.equal(writes(f).filter(c=>c.body.action.kind==='confirm').length,1);
});

test('storage outage, logged-out session and malformed journal stay read-only even with a live bot score',async()=>{
  const broken=journalFixture();
  broken.serve=async()=>({journals:{demo:{...ledger(),win:-1},real:ledger('real')}});
  for(const options of [{guest:true},{storage:false},{log:broken}]){
    const f=await fixture(options),n=f.n;
    if(!options.guest) f.reply({...frame(),score:score({wins:599,losses:310})});
    n.myTradeBtn.onclick();
    await n.tradeDown.onclick();
    assert.equal(writes(f).length,0);
    assert.ok(n.tradeDown.disabled);
    if(!options.guest){
      assert.equal(n.myWins.textContent,'—');
      assert.equal(n.myLosses.textContent,'—');
      assert.equal(n.scoreWins.textContent,'599');
    }
  }
});
