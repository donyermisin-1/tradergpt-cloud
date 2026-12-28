// Exercise the real Mini App scripts, without Telegram credentials or a network.
import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {readFileSync} from 'node:fs';
import {createContext, runInContext} from 'node:vm';
import {webcrypto} from 'node:crypto';

const asset = name => readFileSync(new URL('./static/'+name,import.meta.url),'utf8');
const html = asset('index.html');
const js = ['float.js','live-client.js','app.js'].map(asset).join('\n');
const css = asset('style.css');
const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]);
const signed = 'TEST_ONLY_TELEGRAM_DATA';
const start = 1798400000000;
const flush = () => new Promise(r => setImmediate(r));

function el(name) {
  const events={},classes=new Set();
  return {name, children:[], dataset:{}, textContent:'', hidden:false, style:{setProperty(){}},
    classList:{toggle(k,on){ if(on) classes.add(k); else classes.delete(k); },
      add(k){classes.add(k);}, remove(k){classes.delete(k);}, contains(k){return classes.has(k);}},
    addEventListener(k,fn){events[k]=fn;}, fire(k,data={}){return events[k]?.(data);},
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
    history:[...(c?[c]:[]),call(-1,ms-20000)],watch_until_ms:null};
}

async function fixture({guest=false, reduced=false, pip=false, video=false, stored=false,
  failure=0,http=false,storage=true}={}) {
  let ms=start,mono=0,nowTimer=0,latest=frame(),trackStopped=false;
  const sockets=[],calls=[],timers=new Map(),intervals=[],saved=new Map(),haptic=[],events={},paint=[];
  if(stored) saved.set('tradergpt.otc.pin.v1','1');
  const nodes=Object.fromEntries(ids.map(id=>[id,el(id)]));
  const tabs=[...html.matchAll(/data-view="([^"]+)"/g)].map(m=>({...el('tab'),dataset:{view:m[1]}}));
  const doc={...el('document'),body:el('body'),hidden:false,createElement:el,
    querySelectorAll(sel){return sel==='.tabs button'?tabs:[];},
    getElementById(id){assert.ok(nodes[id],id);return nodes[id];}};
  const win={...el('window'),isSecureContext:true,matchMedia:()=>({matches:reduced}),
    scrollTo(){},localStorage:{getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v)}};
  const pop={...el('popup'),document:{head:el('head'),body:el('body'),createElement:el},
    setInterval(fn){this.tick=fn;return 2;},clearInterval(){},
    close(){this.closed=true;this.fire('pagehide');}};
  if(pip)win.documentPictureInPicture={async requestWindow(){
    if(pip==='blocked')throw Error('denied');return pop;}};
  if(video) {
    doc.pictureInPictureEnabled=true;
    win.HTMLVideoElement={prototype:{requestPictureInPicture(){}}};
    win.HTMLCanvasElement={prototype:{captureStream(){}}};
    doc.createElement=name=>{
      const x=el(name);
      if(name==='video')Object.assign(x,{async play(){},pause(){},async requestPictureInPicture(){
        if(video==='blocked')throw Error('denied');
        doc.pictureInPictureElement=x;
      }});
      if(name==='canvas')Object.assign(x,{captureStream:()=>({getTracks:()=>[{stop(){trackStopped=true;}}]}),
        getContext(){return {fillRect(){},fillText(s){paint.push(s);}};}});
      return x;
    };
    doc.exitPictureInPicture=async()=>{
      const v=doc.pictureInPictureElement;doc.pictureInPictureElement=null;v.fire('leavepictureinpicture');};
  }
  if(!guest)win.Telegram={WebApp:{initData:signed,isActive:true,ready(){},expand(){},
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
    setTimeout(fn,delay){timers.set(++nowTimer,{fn,delay});return nowTimer;},
    clearTimeout(id){timers.delete(id);},setInterval(fn){intervals.push(fn);return intervals.length;},
    async fetch(path, opts){
      const body=JSON.parse(opts.body);
      calls.push({path,body});
      assert.equal(body.initData,signed);
      if(failure)return {ok:false,status:failure};
      if(path==='/api/live')return {ok:true,json:async()=>structuredClone(latest)};
      if(path==='/api/pin')user.pinned=body.enabled;
      if(path==='/api/test')user.test_after=ms/1000+60;
      if(path==='/api/watch')latest.watch_until_ms=body.enabled?ms+300000:null;
      return {ok:true,json:async()=>({ok:true,notice:'Saved',user:structuredClone(user),storage,
        server_ms:ms,watch_until_ms:latest.watch_until_ms})};
    }});
  runInContext(js,ctx);
  await flush();
  const out={ctx,n:nodes,tabs,win,doc,pop,haptic,events,sockets,saved,calls,paint,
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

test('outside Telegram there is no market connection, account read or writable button',async()=>{
  const f=await fixture({guest:true});
  assert.equal(f.sockets.length,0);
  assert.equal(f.calls.length,0);
  assert.equal(f.n.launch.hidden,false);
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
  assert.equal(g.n.outlook.textContent,'Scanning');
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
  assert.equal(n.outlook.textContent,'Scanning');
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
  n.pinBtn.onclick();
  n.barToggle.checked=true;n.barToggle.onchange();
  assert.equal(n.topBar.hidden,false);
  assert.equal(n.head.classList.contains('sticky'),true);
  assert.equal(f.calls.length,1);
  assert.deepEqual([...f.saved.values()],['1']);
  n.chatToggle.checked=true;await n.chatToggle.onchange();
  assert.equal(f.calls.at(-1).path,'/api/pin');
  assert.equal(f.calls.at(-1).body.enabled,true);
  f.events.back();
  f.tabs[2].onclick();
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
    f.n.pinBtn.onclick();
    if(pip)await f.n.floatBtn.onclick();
    assert.equal(f.n.floatBtn.hidden,true);
    assert.match(f.n.floatHint.textContent,/Telegram/);
    f.n.pinBanners.onclick();
    assert.equal(f.n.alertSheet.open,true);
    assert.equal(f.calls.length,1);
  }
});

test('document PiP follows the signal, can show last, and stays active with parent hidden',async()=>{
  const f=await fixture({pip:true});
  f.reply();
  f.n.pinBtn.onclick();await f.n.floatBtn.onclick();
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
  assert.equal(head.children[0].textContent,'EUR/USD OTC · 5s');
  f.pop.close();
  assert.equal(f.sockets[0].closed,true);
});

test('video PiP draws only the scanner and releases its canvas track',async()=>{
  const f=await fixture({video:true});
  f.reply(frame(-1));
  f.n.pinBtn.onclick();
  assert.equal(f.n.floatBtn.hidden,false);
  await f.n.floatBtn.onclick();
  assert.ok(f.paint.some(t=>t.includes('LOWER')));
  assert.ok(f.paint.every(t=>!t.includes(signed)));
  f.advance(2600);f.tick();
  assert.ok(f.paint.includes('No data'));
  await f.n.floatBtn.onclick();
  assert.equal(f.trackStopped(),true);
  const g=await fixture({video:'blocked'});
  g.n.pinBtn.onclick();await g.n.floatBtn.onclick();
  assert.equal(g.trackStopped(),true);
  assert.equal(g.n.floatBtn.hidden,true);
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
