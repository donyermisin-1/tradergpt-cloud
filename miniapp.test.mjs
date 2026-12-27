// Run real Mini App code against a virtual clock and isolated Telegram/DOM adapters.
import test from 'node:test';
import {strict as assert} from 'node:assert';
import {readFileSync} from 'node:fs';
import {createContext, runInContext} from 'node:vm';
const js = readFileSync(new URL('./static/app.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('./static/index.html', import.meta.url), 'utf8');
const css = readFileSync(new URL('./static/style.css', import.meta.url), 'utf8');
const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]);
const slot = 1798399800;
const auth = 'test-only-signed-launch';
const flush = () => new Promise(resolve => setImmediate(resolve));

function el(name) {
  const events = {}, classes = new Set();
  return {name, dataset:{}, children:[], textContent:'', hidden:false, style:{setProperty(){}},
    classList:{toggle(key, on) { if (on) classes.add(key); else classes.delete(key); },
      add(key){classes.add(key);}, remove(key){classes.delete(key);}, contains(key){return classes.has(key);}},
    addEventListener(key, fn){events[key] = fn;}, fire(key, data={}){return events[key]?.(data);},
    append(...items){this.children.push(...items);}, replaceChildren(...items){this.children=items;},
    setAttribute(k,v){this[k]=v;}, removeAttribute(k){delete this[k];},
    showModal(){this.open=true;}, close(){this.open=false;}};
}

function row(side, offset=0) {
  const t = slot + 1800 * offset;
  return {side, slot:t, checked_at:t+90, expires:t+1800, valid:true,
    last_closed_at:t, directional:side!==0, reason:side===null?'Direction not recorded':'Rule result'};
}

async function fixture({guest=false, side=1, pip=false, expires=false, stored=false, reduced=false,
                        username='ExampleBot', online=true, search=''}={}) {
  let ms = (slot+100)*1000, elapsed = 0, reject = expires, connected = online, suspended = null;
  const calls = [], timers = [], saved = new Map(), openLinks = [], haptics = [];
  if (stored) saved.set('tradergpt.otc.pin.v1','1');
  const user = {enabled:true,received:1,joined:'2026-12-27',name:'Test',pinned:false,pin_status:'off'};
  const data = {symbol:'EUR/USD OTC', storage:true, read_only:guest, bot_username:username, user,
    valid_checks:20, checks:23, signals:3, next_scan:slot+1860, latest_check:slot+90,
    evaluation:{...row(side),tier:'preview'},history:[row(side), row(-1,-1), row(null,-2),row(0,-3)]};
  data.last_signal = data.history.find(r=>r.directional);
  const nodes=Object.fromEntries(ids.map(id=>[id,el(id)]));
  const tabs=[...html.matchAll(/data-view="([^"]+)"/g)].map(m=>({...el('button'),dataset:{view:m[1]}}));
  const tabBar=el('nav');
  const document={...el('document'),body:el('body'),hidden:false,
    querySelectorAll:()=>tabs, querySelector:()=>tabBar, createElement:el,
    getElementById(id){assert.ok(nodes[id],id);return nodes[id];}};
  const popup={...el('popup'),document:{head:el('head'),body:el('body'),createElement:el},
    setInterval(fn){this.tick=fn;return 5;},clearInterval(){},
    close(){this.closed=true;this.fire('pagehide');}};
  const window={...el('window'),scrollTo(){},isSecureContext:true,matchMedia:()=>({matches:reduced}),
    localStorage:{getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v)}};
  if (!guest) window.Telegram={WebApp:{initData:auth,platform:'tdesktop',ready(){},expand(){},
    isVersionAtLeast:()=>true,openLink:url=>openLinks.push(url), HapticFeedback:{
      selectionChanged(){haptics.push('selection');},notificationOccurred(){haptics.push('new');}}}};
  if (pip) window.documentPictureInPicture={async requestWindow(){if (pip==='blocked') throw Error('denied'); return popup;}};
  class Clock extends Date {static now(){return ms;}}
  const ctx=createContext({window,document,Date:Clock,AbortController,URLSearchParams,performance:{now:()=>elapsed},
    location:{origin:'https://test.example',search},setTimeout(){return 1;},clearTimeout(){},
    setInterval(fn){timers.push(fn);},
    async fetch(path,{body}) {
      const parsed = JSON.parse(body);
      calls.push({path,body:parsed});
      if(!connected)throw Error('offline');
      if(parsed.initData && reject) return {status:401,ok:false};
      const response = {ok:true,notice:'Saved'};
      if (path==='/api/me') {
        Object.assign(response,structuredClone(data),{server_time:Math.floor(ms/1000)});
        if (!parsed.initData) Object.assign(response,{read_only:true,user:{name:'Guest',enabled:false}});
        if (suspended) await suspended;
      } else {
        assert.equal(parsed.initData,auth);
        if(path==='/api/settings')user.enabled=parsed.enabled;
        if(path==='/api/pin')user.pinned=parsed.enabled;
        if(path==='/api/test')user.test_after=Math.floor(ms/1000)+60;
        response.user=structuredClone(user);
      }
      return {ok:true,json:async()=>response};
    }});
  runInContext(js,ctx);
  await flush();
  return {nodes,ctx,data,tabs,calls,saved,document,popup,window,openLinks,haptics,
    tick(){timers[0]();},advance(seconds){ms+=seconds*1000;elapsed+=seconds*1000;},
    offline(){connected=false;},online(){connected=true;},expire(){reject=true;},
    hold(){let done; suspended=new Promise(resolve=>{done=resolve;});return done;},
    load(){return runInContext('load()',ctx);}};
}

test('selectors, assets and motion accessibility',()=>{
  assert.equal(ids.length,new Set(ids).size);
  for(const [,id] of js.matchAll(/(?:\$|put|feedback)\('([^']+)'(?=[,)])/g))assert.ok(ids.includes(id),id);
  for(const [,id] of html.matchAll(/<use href="#([^"]+)"/g))assert.ok(ids.includes(id),id);
  assert.match(css,/prefers-reduced-motion:reduce/);
  assert.doesNotMatch(js,/innerHTML|document\.write\(/);
});

test('read-only public link and controls cannot send or pin a private message',async()=>{
  const f=await fixture({guest:true}),n=f.nodes;
  assert.equal(n.startLink.href,'https://t.me/ExampleBot?start=otc');
  for(const id of ['enabledToggle','saveBtn','chatToggle','quickTest','testBtn'])assert.equal(n[id].disabled,true,id);
  await n.quickTest.onclick(); await n.chatToggle.onchange();
  assert.equal(f.calls.length,1);
  assert.equal(n.outlook.textContent,'HIGHER');
  n.pinBtn.onclick();
  assert.equal(n.browserLink.hidden,true);
  const bad = await fixture({guest:true,username:'test.com/bot'});
  assert.equal(bad.nodes.startLink.hidden,true);
});

test('expiry and lost connection remove the live arrow but retain labelled history',async()=>{
  const f=await fixture({side:-1}),n=f.nodes;
  assert.equal(n.outlook.textContent,'LOWER');
  assert.equal(n.lastFlag.textContent,'Active');
  f.advance(41); f.tick();
  assert.equal(n.outlook.textContent,'WAIT');
  assert.equal(n.lastFlag.textContent,'Not live');
  await flush();
  f.advance(1660);f.tick();
  assert.equal(n.outlook.textContent,'WAIT');
  assert.equal(n.lastFlag.textContent,'Expired');
  assert.equal(n.expires.textContent,'—');
  const g=await fixture();
  g.offline();await g.load();
  assert.equal(g.nodes.status.textContent,'Offline');
  assert.equal(g.nodes.topSide.textContent,'OFFLINE');
  assert.equal(g.nodes.lastFlag.textContent,'Not live');
  assert.equal(g.nodes.quickTest.disabled,true);
  g.online();await g.load();
  assert.equal(g.nodes.outlook.textContent,'HIGHER');
});

test('valid WAIT shows next check and last expired signal, unknown sign is never guessed',async()=>{
  const f=await fixture({side:0}),n=f.nodes;
  assert.equal(n.outlook.textContent,'WAIT');
  assert.equal(n.status.textContent,'Checked');
  assert.equal(n.countdown.textContent,'29:20');
  assert.equal(n.lastSide.textContent,'LOWER');
  assert.equal(n.lastFlag.textContent,'Expired');
  n.lastBtn.onclick();
  assert.equal(n['view-history'].hidden,false);
  assert.equal(n.historyList.children.length,2);
  assert.equal(n.historyList.children[1].children[1].textContent,'Signal');
  assert.equal(n.historyList.children[1].children[4].textContent,'Direction not recorded');
  n.allFilter.onclick();
  assert.equal(n.historyList.children.length,4);
  f.data.history[0].valid=false;
  f.data.history[0].reason='<script>never execute</script>';
  await f.load();
  assert.equal(n.historyList.children[0].children[2].textContent,'No data');
  assert.equal(n.historyList.children[0].children[4].textContent,'<script>never execute</script>');
});

test('settings draft survives refresh; stale poll cannot roll back a save',async()=>{
  const f=await fixture(),n=f.nodes;
  n.enabledToggle.checked=false;n.enabledToggle.onchange();
  await f.load();
  assert.equal(n.enabledToggle.checked,false);
  assert.equal(n.saveBtn.disabled,false);
  const release=f.hold(),poll=f.load();
  await n.saveBtn.onclick();
  release();await poll;
  assert.deepEqual(f.calls.at(-1),{path:'/api/settings',body:{initData:auth,enabled:false}});
  assert.equal(n.accAuto.textContent,'OFF');
  assert.equal(n.saveBtn.disabled,true);
});

test('expiring signed session degrades to public history, no mutation or private data kept',async()=>{
  const f=await fixture();
  f.expire();await f.load();
  assert.match(f.nodes.banner.textContent,/Reopen/);
  assert.equal(f.nodes.accName.textContent,'Guest');
  assert.equal(f.nodes.testBtn.disabled,true);
  assert.equal(f.nodes.outlook.textContent,'HIGHER');
  assert.equal(f.calls.at(-1).body.initData,'');
  await f.load();
  assert.equal(f.calls.at(-1).body.initData,'');
});

test('device bar remains across tabs and chat pin is separate and opt-in',async()=>{
  const f=await fixture(),n=f.nodes;
  n.pinBtn.onclick();assert.equal(n.pinSheet.open,true);
  n.barToggle.checked=true;n.barToggle.onchange();
  f.tabs[2].onclick();assert.equal(n.topBar.hidden,false);
  assert.equal(n.head.classList.contains('sticky'),true);
  assert.equal(f.calls.length,1);
  assert.deepEqual([...f.saved.values()],['1']);
  n.chatToggle.checked=true;await n.chatToggle.onchange();
  assert.deepEqual(f.calls.at(-1),{path:'/api/pin',body:{initData:auth,enabled:true}});
  n.doneBtn.onclick();
  n.topClose.onclick();
  assert.equal(n.topBar.hidden,true);
  assert.equal(n.chatToggle.checked,true);
  const restored=await fixture({stored:true});
  assert.equal(restored.nodes.topBar.hidden,false);
});

test('test alert is opt-in and test buttons share the same cooldown',async()=>{
  const f=await fixture(),n=f.nodes;
  assert.equal(f.calls.length,1);
  await n.quickTest.onclick();
  assert.deepEqual(f.calls[1],{path:'/api/test',body:{initData:auth}});
  assert.equal(n.testBtn.disabled,true);
  assert.match(n.quickTest.textContent,/60s/);
  f.advance(60);await f.load();
  assert.equal(n.testBtn.disabled,false);
});

test('unsupported or denied floating window offers clean browser URL without launch data',async()=>{
  for(const pip of [false,'blocked']){
    const f=await fixture({pip}),n=f.nodes;
    n.pinBtn.onclick();
    if (pip) await n.floatBtn.onclick();
    assert.equal(n.browserLink.hidden,false);
    n.browserLink.onclick({preventDefault(){}});
    assert.deepEqual(f.openLinks,['https://test.example/app?pin=1']);
  }
  const guest=await fixture({guest:true,pip:true,search:'?pin=1'});
  assert.equal(guest.nodes.pinSheet.open,true);
  assert.equal(guest.nodes.floatBtn.hidden,false);
});

test('PiP keeps checking while parent hidden; expiry and failure never leave a live sign',async()=>{
  const f=await fixture({pip:true}),n=f.nodes;
  n.pinBtn.onclick();await n.floatBtn.onclick();
  const children=f.popup.document.body.children;
  assert.equal(children[1].textContent,'HIGHER');
  assert.doesNotMatch(JSON.stringify(children),/test-only|Telegram|Test/);
  f.document.hidden=true;
  f.advance(16);f.popup.tick();await flush();
  assert.equal(f.calls.length,2);
  f.offline();f.advance(16);f.popup.tick();await flush();
  assert.equal(children[1].textContent,'OFFLINE');
  f.popup.close();f.advance(16);f.tick();
  assert.equal(f.calls.length,3);
});

test('reduced motion also suppresses haptics',async()=>{
  const f=await fixture({reduced:true});
  f.tabs[3].onclick();
  assert.deepEqual(f.haptics,[]);
});
