"""TraderGPT cloud signal service — Telegram bot with full menu/account system + API.

Features:
  - Telegram bot (webhook on Render; TELEGRAM_POLLING=1 for long polling on a VPS)
  - Inline menu: Latest Signals, Auto Signals toggle, Settings (symbols, min confidence),
    Account, Stats, Help
  - Per-chat accounts stored in a state file (state.json / STATE_PATH)
  - REST POST /v1/signal and WS /ws/extension run the 21-feature model and broadcast
    confident signals to users whose settings match.

Env:
  TELEGRAM_BOT_TOKEN   from @BotFather
  TELEGRAM_CHAT_IDS    optional comma-separated allowlist (auto-subscribed)
  MODEL_PATH           path to model.json (default ./model.json)
  STATE_PATH           path to state JSON (default ./state.json)
  SIGNAL_COOLDOWN      seconds between broadcasts per symbol (default 11)
  TELEGRAM_POLLING     "1" to enable long polling instead of webhook
"""
import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl

import numpy as np
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

MODEL_PATH = Path(os.environ.get('MODEL_PATH', Path(__file__).with_name('model.json')))
STATE_PATH = Path(os.environ.get('STATE_PATH', Path(tempfile.gettempdir()) / 'tradergpt-state.json'))
RAW_LAGS = (1, 2, 3, 5, 8, 13, 21, 34, 55)
NORM_LAGS = (1, 2, 3, 5, 10, 20, 34, 55)
COOLDOWN = float(os.environ.get('SIGNAL_COOLDOWN', '11'))
TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
ALLOWED = {c.strip() for c in os.environ.get('TELEGRAM_CHAT_IDS', '').split(',') if c.strip()}
SYMBOLS = ['EUR/USD OTC', 'GBP/USD OTC', 'AUD/USD OTC', 'USD/JPY OTC', 'BTC/USD OTC']
PUBLIC_URL = os.environ.get('PUBLIC_URL', 'https://tradergpt-cloud.onrender.com').rstrip('/')
STATIC_DIR = Path(__file__).with_name('static')

MODEL = json.loads(MODEL_PATH.read_text())
MU = np.asarray(MODEL['mu'], dtype=np.float64)
SD = np.asarray(MODEL['sd'], dtype=np.float64)
LAYERS = [(np.asarray(l['w'], dtype=np.float64), np.asarray(l['b'], dtype=np.float64)) for l in MODEL['layers']]

app = FastAPI(title='TraderGPT Cloud')
if STATIC_DIR.is_dir():
    app.mount('/static', StaticFiles(directory=STATIC_DIR), name='static')
STATE = {'users': {}, 'signals': {}, 'sent': 0}
last_broadcast = {}


def load_state():
    global STATE
    try:
        STATE = json.loads(STATE_PATH.read_text())
        STATE.setdefault('users', {})
        STATE.setdefault('signals', {})
        STATE.setdefault('sent', 0)
    except Exception:
        STATE = {'users': {}, 'signals': {}, 'sent': 0}


def save_state():
    try:
        tmp = STATE_PATH.with_suffix('.tmp')
        tmp.write_text(json.dumps(STATE))
        tmp.replace(STATE_PATH)
    except Exception as e:
        print('state write error', e, flush=True)


def user_for(chat, name=None):
    users = STATE['users']
    u = users.get(str(chat))
    if not u:
        u = {
            'name': name or 'Trader',
            'joined': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'enabled': True,
            'symbols': list(SYMBOLS),
            'min_conf': 0.58,
            'received': 0,
            'plan': 'Free',
        }
        users[str(chat)] = u
    elif name and u.get('name') == 'Trader':
        u['name'] = name
    return u


def features(rows):
    if len(rows) < 61:
        return None
    recent = rows[-61:]
    ts = np.asarray([float(r['t']) for r in recent])
    lv = np.asarray([float(r['level']) for r in recent])
    if np.median(np.diff(ts)) > 0.45:
        return None
    p21 = lv[-21:]
    sd21 = max(float(np.std(p21)), 1e-6)
    sd60 = max(float(np.std(lv)), 1e-6)
    lo, hi = float(lv.min()), float(lv.max())
    last = lv[-1]
    f = [last - lv[-1 - k] for k in RAW_LAGS]
    f += [(last - lv[-1 - k]) / sd21 for k in NORM_LAGS]
    f += [sd21, sd60, 0.0 if hi == lo else (last - lo) / (hi - lo), (ts[-1] % 86400) / 86400]
    return np.asarray(f, dtype=np.float64)


def predict(rows):
    f = features(rows)
    if f is None:
        return {'side': 0, 'prob': 0.5, 'status': 'Need 61 samples at ~300 ms cadence'}
    x = np.clip((f - MU) / SD, -8, 8)
    for i, (w, b) in enumerate(LAYERS):
        x = w @ x + b
        if i < len(LAYERS) - 1:
            x = x / (1 + np.exp(-np.clip(x, -30, 30))) * x
    p = float(1 / (1 + np.exp(-np.clip(x[0], -30, 30))))
    if p >= .58:
        return {'side': 1, 'prob': p, 'status': f'BUY / Higher ({p * 100:.0f}%)'}
    if p <= .42:
        return {'side': -1, 'prob': p, 'status': f'SELL / Lower ({(1 - p) * 100:.0f}%)'}
    return {'side': 0, 'prob': p, 'status': f'WAIT ({p * 100:.0f}% up)'}


def confidence(result):
    return result['prob'] if result['side'] == 1 else 1 - result['prob']


def telegram(method, **params):
    if not TOKEN:
        return None
    if 'reply_markup' in params and not isinstance(params['reply_markup'], str):
        params['reply_markup'] = json.dumps(params['reply_markup'])
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f'https://api.telegram.org/bot{TOKEN}/{method}', data=data)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        print('telegram error', e, flush=True)
        return None


def keyboard(rows):
    return {'inline_keyboard': [[{'text': t, 'callback_data': c} for t, c in row] for row in rows]}


def main_menu():
    return {'inline_keyboard': [
        [{'text': '🚀 Open TraderGPT App', 'web_app': {'url': PUBLIC_URL + '/app'}}],
        [{'text': '📈 Latest Signals', 'callback_data': 'menu:signals'}, {'text': '🔔 Auto Signals', 'callback_data': 'menu:toggle'}],
        [{'text': '⚙️ Settings', 'callback_data': 'menu:settings'}, {'text': '👤 Account', 'callback_data': 'menu:account'}],
        [{'text': '📊 Stats', 'callback_data': 'menu:stats'}, {'text': 'ℹ️ Help', 'callback_data': 'menu:help'}],
        [{'text': 'Terms', 'url': PUBLIC_URL + '/terms'}, {'text': 'Privacy', 'url': PUBLIC_URL + '/privacy'}],
    ]}


def settings_menu(chat):
    u = user_for(chat)
    rows = []
    for s in SYMBOLS:
        on = s in u['symbols']
        rows.append([(f"{'✅' if on else '⬜'} {s}", f'toggle:{s}')])
    rows.append([('Confidence 55%', 'conf:0.55'), ('60%', 'conf:0.60'), ('65%', 'conf:0.65')])
    rows.append([('⬅️ Back', 'menu:main')])
    return keyboard(rows)


def menu_text(chat):
    u = user_for(chat)
    return (f"👋 Welcome to TraderGPT, {u['name']}!\n\n"
            f"Plan: {u['plan']} · Auto signals: {'ON 🔔' if u['enabled'] else 'OFF 🔕'}\n"
            f"Symbols: {len(u['symbols'])}/{len(SYMBOLS)} · Min confidence: {u['min_conf'] * 100:.0f}%\n\n"
            f"Choose an option below. Signals arrive automatically when the model fires.")


def send_menu(chat, text=None, mark=None):
    telegram('sendMessage', chat_id=chat, text=text or menu_text(chat), reply_markup=mark or main_menu())


def show_signals(chat):
    sig = STATE.get('signals') or {}
    if not sig:
        return "📈 No live signals yet.\n\nThe TraderGPT extension hasn't sent samples to the cloud yet."
    lines = []
    for sym, s in sig.items():
        when = datetime.fromtimestamp(s['t'], timezone.utc).strftime('%H:%M:%S UTC')
        lines.append(f"• {sym}: {s['status']} ({when})")
    return "📈 Latest signals:\n" + "\n".join(lines)


def show_account(chat):
    u = user_for(chat)
    return (f"👤 Account\nName: {u['name']}\nChat ID: {chat}\nPlan: {u['plan']}\n"
            f"Joined: {u['joined']}\nAuto signals: {'ON' if u['enabled'] else 'OFF'}\n"
            f"Symbols: {', '.join(u['symbols']) or 'none'}\nMin confidence: {u['min_conf'] * 100:.0f}%\n"
            f"Signals received: {u['received']}")


def show_stats(chat):
    u = user_for(chat)
    return (f"📊 Stats\nModel: TraderGPT pixel model ({len(MU)} features)\n"
            f"Signals broadcast: {STATE.get('sent', 0)}\nYour signals received: {u['received']}\n"
            f"Active users: {sum(1 for x in STATE['users'].values() if x.get('enabled'))}")


HELP = ("ℹ️ Commands:\n"
        "/app — open the TraderGPT Mini App\n/menu — open the menu\n/signals — latest signals\n"
        "/settings — symbols & confidence\n/account — your account\n/stats — bot stats\n"
        "/stop — pause signals\n/start — resume signals\n/terms — Terms of Service\n/privacy — Privacy Policy\n\n"
        "Auto signals are sent when the TraderGPT extension posts fresh EUR/USD OTC chart samples to the cloud.")


def app_button():
    return {'inline_keyboard': [[{'text': '🚀 Open TraderGPT App', 'web_app': {'url': PUBLIC_URL + '/app'}}]]}


def broadcast(symbol, result):
    if result['side'] == 0:
        return
    now = time.time()
    if now - last_broadcast.get(symbol, 0) < COOLDOWN:
        return
    last_broadcast[symbol] = now
    STATE['signals'][symbol] = {'t': now, 'side': result['side'], 'prob': result['prob'], 'status': result['status']}
    direction = '🟢 BUY / Higher' if result['side'] == 1 else '🔴 SELL / Lower'
    text = f"{symbol}: {direction} — model {confidence(result) * 100:.0f}%"
    conf = confidence(result)
    sent = 0
    for chat, u in list(STATE['users'].items()):
        try:
            if not u.get('enabled', True):
                continue
            if symbol not in u.get('symbols', SYMBOLS):
                continue
            if conf < float(u.get('min_conf', 0.58)):
                continue
            telegram('sendMessage', chat_id=chat, text=text, reply_markup=app_button())
            u['received'] = int(u.get('received', 0)) + 1
            sent += 1
        except Exception as e:
            print('broadcast error', e, flush=True)
    STATE['sent'] = int(STATE.get('sent', 0)) + sent
    save_state()


def maybe_broadcast(symbol, result):
    broadcast(symbol, result)


def handle_callback(cq):
    chat = str((cq.get('message') or {}).get('chat', {}).get('id', ''))
    data = cq.get('data', '')
    if not chat:
        return
    telegram('answerCallbackQuery', callback_query_id=cq.get('id'))
    u = user_for(chat, (cq.get('from') or {}).get('first_name'))
    if data == 'menu:main':
        send_menu(chat)
    elif data == 'menu:signals':
        send_menu(chat, show_signals(chat))
    elif data == 'menu:account':
        send_menu(chat, show_account(chat))
    elif data == 'menu:stats':
        send_menu(chat, show_stats(chat))
    elif data == 'menu:help':
        send_menu(chat, HELP)
    elif data == 'menu:toggle':
        u['enabled'] = not u.get('enabled', True)
        save_state()
        send_menu(chat, f"Auto signals are now {'ON 🔔' if u['enabled'] else 'OFF 🔕'}.")
    elif data == 'menu:settings':
        send_menu(chat, "⚙️ Settings — tap a symbol to toggle it, or pick a minimum confidence.", settings_menu(chat))
    elif data.startswith('toggle:'):
        sym = data.split(':', 1)[1]
        if sym in u['symbols']:
            u['symbols'].remove(sym)
        else:
            u['symbols'].append(sym)
        save_state()
        send_menu(chat, f"Updated: {sym} {'ON ✅' if sym in u['symbols'] else 'OFF ⬜'}", settings_menu(chat))
    elif data.startswith('conf:'):
        u['min_conf'] = float(data.split(':', 1)[1])
        save_state()
        send_menu(chat, f"Minimum confidence set to {u['min_conf'] * 100:.0f}%.", settings_menu(chat))


def handle_update(update):
    if update.get('callback_query'):
        handle_callback(update['callback_query'])
        return
    msg = update.get('message') or {}
    chat = str((msg.get('chat') or {}).get('id', ''))
    text = (msg.get('text') or '').strip().lower()
    if not chat:
        return
    u = user_for(chat, (msg.get('from') or {}).get('first_name'))
    if text.startswith('/start'):
        u['enabled'] = True
        save_state()
        send_menu(chat, f"✅ TraderGPT signals ON for {u['name']}.\n\n" + menu_text(chat))
    elif text.startswith('/app'):
        telegram('sendMessage', chat_id=chat, text='📱 Open the TraderGPT Mini App:', reply_markup=app_button())
    elif text.startswith('/terms'):
        telegram('sendMessage', chat_id=chat, text='📄 Terms of Service: ' + PUBLIC_URL + '/terms')
    elif text.startswith('/privacy'):
        telegram('sendMessage', chat_id=chat, text='🔒 Privacy Policy: ' + PUBLIC_URL + '/privacy')
    elif text.startswith('/menu') or text.startswith('/help'):
        send_menu(chat)
    elif text.startswith('/signals'):
        send_menu(chat, show_signals(chat))
    elif text.startswith('/account'):
        send_menu(chat, show_account(chat))
    elif text.startswith('/stats'):
        send_menu(chat, show_stats(chat))
    elif text.startswith('/settings'):
        send_menu(chat, "⚙️ Settings — tap a symbol to toggle it, or pick a minimum confidence.", settings_menu(chat))
    elif text.startswith('/stop'):
        u['enabled'] = False
        save_state()
        telegram('sendMessage', chat_id=chat, text='🔕 Auto signals paused. Send /start to resume.')
    else:
        send_menu(chat)


def poll_telegram():
    if not TOKEN:
        return
    offset = 0
    while True:
        try:
            res = telegram('getUpdates', offset=offset, timeout=25)
            for update in (res or {}).get('result', []):
                offset = update['update_id'] + 1
                handle_update(update)
        except Exception as e:
            print('poll error', e, flush=True)
            time.sleep(3)


def validate_init_data(init_data):
    """Verify Telegram WebApp initData HMAC (https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app)."""
    if not init_data or not TOKEN:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        received = pairs.pop('hash', None)
        if not received:
            return None
        check = '\n'.join(f'{k}={v}' for k, v in sorted(pairs.items()))
        secret = hmac.new(b'WebAppData', TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, received):
            return None
        return json.loads(pairs.get('user', '{}'))
    except Exception:
        return None


def auth_user(init_data):
    user = validate_init_data(init_data)
    if user:
        chat = str(user.get('id'))
        return chat, user_for(chat, user.get('first_name') or user.get('username'))
    if os.environ.get('ALLOW_ANON', '1') == '1':
        return 'web-demo', user_for('web-demo', 'Guest')
    return None, None


class AuthBody(BaseModel):
    initData: str = ''


class SettingsBody(AuthBody):
    enabled: bool | None = None
    symbols: list[str] | None = None
    min_conf: float | None = None


def set_menu_button():
    if not TOKEN:
        return None
    return telegram('setChatMenuButton', menu_button=json.dumps(
        {'type': 'web_app', 'text': 'Open App', 'web_app': {'url': PUBLIC_URL + '/app'}}))


@app.get('/app')
def mini_app():
    return FileResponse(STATIC_DIR / 'index.html')


@app.get('/terms')
def terms_page():
    return FileResponse(STATIC_DIR / 'terms.html')


@app.get('/privacy')
def privacy_page():
    return FileResponse(STATIC_DIR / 'privacy.html')


@app.post('/api/me')
def api_me(body: AuthBody):
    chat, u = auth_user(body.initData)
    if not u:
        raise HTTPException(401, 'Invalid Telegram initData')
    return {'user': {'chat': chat, **u}, 'symbols': SYMBOLS, 'signals': STATE['signals'],
            'stats': {'sent': STATE.get('sent', 0), 'users': len(STATE['users'])}}


@app.post('/api/settings')
def api_settings(body: SettingsBody):
    chat, u = auth_user(body.initData)
    if not u:
        raise HTTPException(401, 'Invalid Telegram initData')
    if body.enabled is not None:
        u['enabled'] = bool(body.enabled)
    if body.symbols is not None:
        u['symbols'] = [s for s in body.symbols if s in SYMBOLS]
    if body.min_conf is not None:
        u['min_conf'] = max(0.5, min(0.95, float(body.min_conf)))
    save_state()
    return {'user': {'chat': chat, **u}}


@app.get('/telegram/set_menu')
def set_menu():
    return set_menu_button() or {'ok': False, 'error': 'TELEGRAM_BOT_TOKEN not set'}


@app.on_event('startup')
def startup():
    load_state()
    for chat in ALLOWED:
        user_for(chat)
    save_state()
    if TOKEN:
        try:
            set_menu_button()
            telegram('setMyCommands', commands=json.dumps([
                {'command': 'start', 'description': 'Start / resume signals'},
                {'command': 'app', 'description': 'Open the TraderGPT Mini App'},
                {'command': 'signals', 'description': 'Latest signals'},
                {'command': 'settings', 'description': 'Symbols & confidence'},
                {'command': 'account', 'description': 'Your account'},
                {'command': 'stats', 'description': 'Bot statistics'},
                {'command': 'stop', 'description': 'Pause signals'},
                {'command': 'help', 'description': 'Help'},
                {'command': 'terms', 'description': 'Terms of Service'},
                {'command': 'privacy', 'description': 'Privacy Policy'},
            ]))
        except Exception as e:
            print('menu button error', e, flush=True)
    if TOKEN and os.environ.get('TELEGRAM_POLLING', '0') == '1':
        threading.Thread(target=poll_telegram, daemon=True).start()


@app.get('/health')
def health():
    return {'ok': True, 'features': len(MU), 'telegram': bool(TOKEN), 'users': len(STATE['users']),
            'signals': len(STATE['signals'])}


@app.get('/telegram/set_webhook')
def set_webhook(request: Request):
    url = str(request.base_url).rstrip('/') + '/telegram/webhook'
    return telegram('setWebhook', url=url) or {'ok': False, 'error': 'TELEGRAM_BOT_TOKEN not set'}


@app.post('/telegram/webhook')
async def telegram_webhook(request: Request):
    try:
        update = await request.json()
        handle_update(update)
    except Exception as e:
        print('webhook error', e, flush=True)
    return {'ok': True}


class Sample(BaseModel):
    symbol: str = 'EUR/USD OTC'
    rows: list[dict]


@app.post('/v1/signal')
def signal(body: Sample):
    result = predict(body.rows)
    maybe_broadcast(body.symbol, result)
    return {'symbol': body.symbol, **result}


@app.websocket('/ws/extension')
async def extension_ws(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            if msg.get('type') == 'sample':
                result = predict(msg.get('rows') or [])
                maybe_broadcast(msg.get('symbol') or 'EUR/USD OTC', result)
                await ws.send_text(json.dumps({'type': 'signal', **result}))
            elif msg.get('type') == 'ping':
                await ws.send_text(json.dumps({'type': 'pong'}))
    except WebSocketDisconnect:
        pass
