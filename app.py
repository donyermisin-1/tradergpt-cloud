"""TraderGPT cloud signal service — Telegram bot + WebSocket/REST for the extension.

Runs the trained 21-feature pixel model (model.json) on sample rows sent by the
extension, answers with BUY/SELL/WAIT, and broadcasts confident signals to Telegram
subscribers. Deploy on Railway / Render / Fly.io / Hugging Face Spaces (Docker).

Env:
  TELEGRAM_BOT_TOKEN   token from @BotFather (optional; without it only REST/WS works)
  TELEGRAM_CHAT_IDS    comma-separated chat ids allowed to receive signals (optional)
  MODEL_PATH           path to model.json (default: ./model.json)
  SIGNAL_COOLDOWN      seconds between Telegram broadcasts per symbol (default 11)
"""
import asyncio
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

MODEL_PATH = Path(os.environ.get('MODEL_PATH', Path(__file__).with_name('model.json')))
RAW_LAGS = (1, 2, 3, 5, 8, 13, 21, 34, 55)
NORM_LAGS = (1, 2, 3, 5, 10, 20, 34, 55)
COOLDOWN = float(os.environ.get('SIGNAL_COOLDOWN', '11'))
TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
ALLOWED = {c.strip() for c in os.environ.get('TELEGRAM_CHAT_IDS', '').split(',') if c.strip()}

MODEL = json.loads(MODEL_PATH.read_text())
MU = np.asarray(MODEL['mu'], dtype=np.float64)
SD = np.asarray(MODEL['sd'], dtype=np.float64)
LAYERS = [(np.asarray(l['w'], dtype=np.float64), np.asarray(l['b'], dtype=np.float64)) for l in MODEL['layers']]

app = FastAPI(title='TraderGPT Cloud')
subscribers = set(ALLOWED)
last_broadcast = {}


def features(rows):
    """rows: list of {t, level} oldest→newest; needs 61 samples at ~300 ms cadence."""
    if len(rows) < 61:
        return None
    recent = rows[-61:]
    ts = np.asarray([float(r['t']) for r in recent])
    lv = np.asarray([float(r['level']) for r in recent])
    gaps = np.diff(ts)
    if np.median(gaps) > 0.45:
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


def telegram(method, **params):
    if not TOKEN:
        return None
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f'https://api.telegram.org/bot{TOKEN}/{method}', data=data)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        print('telegram error', e, flush=True)
        return None


def broadcast(text):
    for chat in list(subscribers):
        telegram('sendMessage', chat_id=chat, text=text)


def maybe_broadcast(symbol, result):
    if result['side'] == 0:
        return
    now = time.time()
    if now - last_broadcast.get(symbol, 0) < COOLDOWN:
        return
    last_broadcast[symbol] = now
    direction = 'BUY / Higher' if result['side'] == 1 else 'SELL / Lower'
    conf = result['prob'] if result['side'] == 1 else 1 - result['prob']
    broadcast(f'{symbol}: {direction} — model {conf * 100:.0f}%')


def handle_update(update):
    msg = update.get('message') or {}
    chat = str((msg.get('chat') or {}).get('id', ''))
    text = (msg.get('text') or '').strip().lower()
    if not chat:
        return
    if text.startswith('/start'):
        subscribers.add(chat)
        telegram('sendMessage', chat_id=chat, text='TraderGPT signals on. Send /stop to pause, /status for model info.')
    elif text.startswith('/stop'):
        subscribers.discard(chat)
        telegram('sendMessage', chat_id=chat, text='Signals paused.')
    elif text.startswith('/status'):
        telegram('sendMessage', chat_id=chat, text=f'TraderGPT cloud online. Model features: {len(MU)}. Subscribers: {len(subscribers)}.')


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


@app.on_event('startup')
def startup():
    # Webhook mode is default (works on sleeping free hosts like Render). Set
    # TELEGRAM_POLLING=1 to use long polling instead (e.g. on a VPS).
    if TOKEN and os.environ.get('TELEGRAM_POLLING', '0') == '1':
        threading.Thread(target=poll_telegram, daemon=True).start()


@app.post('/telegram/webhook')
async def telegram_webhook(request: Request):
    update = await request.json()
    handle_update(update)
    return {'ok': True}


@app.get('/telegram/set_webhook')
def set_webhook(request: Request):
    url = str(request.base_url).rstrip('/') + '/telegram/webhook'
    return telegram('setWebhook', url=url) or {'ok': False, 'error': 'TELEGRAM_BOT_TOKEN not set'}


@app.get('/health')
def health():
    return {'ok': True, 'features': len(MU), 'telegram': bool(TOKEN), 'subscribers': len(subscribers)}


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
