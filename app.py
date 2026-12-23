"""TraderGPT cloud — free Hugging Face Gradio Space version.

Runs the trained 21-feature pixel model, exposes a Gradio API endpoint named `signal`,
and runs the Telegram bot (long polling) when TELEGRAM_BOT_TOKEN is set as a Space secret.

API (Gradio 5):
  POST https://<user>-<space>.hf.space/gradio_api/call/signal  {"data":["EUR/USD OTC","[...rows...]"]}
  -> {"event_id": "..."} then GET .../gradio_api/call/signal/<event_id> (SSE) -> result JSON
"""
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import gradio as gr
import numpy as np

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

subscribers = set(ALLOWED)
last_broadcast = {}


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


def poll_telegram():
    if not TOKEN:
        return
    offset = 0
    while True:
        try:
            res = telegram('getUpdates', offset=offset, timeout=25)
            for update in (res or {}).get('result', []):
                offset = update['update_id'] + 1
                msg = update.get('message') or {}
                chat = str((msg.get('chat') or {}).get('id', ''))
                text = (msg.get('text') or '').strip().lower()
                if not chat:
                    continue
                if text.startswith('/start'):
                    subscribers.add(chat)
                    telegram('sendMessage', chat_id=chat, text='TraderGPT signals on. Send /stop to pause, /status for model info.')
                elif text.startswith('/stop'):
                    subscribers.discard(chat)
                    telegram('sendMessage', chat_id=chat, text='Signals paused.')
                elif text.startswith('/status'):
                    telegram('sendMessage', chat_id=chat, text=f'TraderGPT cloud online. Model features: {len(MU)}. Subscribers: {len(subscribers)}.')
        except Exception as e:
            print('poll error', e, flush=True)
            time.sleep(3)


if TOKEN:
    threading.Thread(target=poll_telegram, daemon=True).start()


def signal(symbol, rows_json):
    try:
        rows = json.loads(rows_json) if isinstance(rows_json, str) else rows_json
    except Exception:
        return json.dumps({'error': 'rows_json must be a JSON array of {t, level}'})
    result = predict(rows or [])
    maybe_broadcast(symbol or 'EUR/USD OTC', result)
    return json.dumps({'symbol': symbol or 'EUR/USD OTC', **result})


def status():
    return json.dumps({'ok': True, 'features': len(MU), 'telegram': bool(TOKEN), 'subscribers': len(subscribers)})


demo = gr.Interface(
    fn=signal,
    inputs=[gr.Textbox(label='Symbol', value='EUR/USD OTC'), gr.Textbox(label='Rows JSON (last 61 {t, level})', lines=4)],
    outputs=gr.Textbox(label='Signal JSON'),
    api_name='signal',
    title='TraderGPT Cloud',
    description='Send the last 61 chart samples as JSON to get BUY / SELL / WAIT. Telegram bot subscribes with /start.',
)

if __name__ == '__main__':
    demo.launch(server_name='0.0.0.0', server_port=7860, ssr_mode=False)
