"""Deploy TraderGPT Cloud on Modal (https://modal.com) — free tier includes monthly credits.

Setup:
  pip install modal
  modal setup                     # login
  modal secret create tradergpt-secrets TELEGRAM_BOT_TOKEN=123456:ABC...
  modal deploy modal_app.py

Then open the printed URL + /telegram/set_webhook, and set PUBLIC_URL in the secret to
that base URL (e.g. https://you--tradergpt-cloud-fastapi-app.modal.run) so bot buttons
point at the right Mini App URL.
"""
from pathlib import Path

import modal

app = modal.App("tradergpt-cloud")
image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("fastapi", "uvicorn[standard]", "numpy>=2.0")
    .add_local_dir(str(Path(__file__).parent), remote_path="/app")
)


@app.function(image=image, secrets=[modal.Secret.from_name("tradergpt-secrets")])
@modal.asgi_app()
def fastapi_app():
    import sys
    sys.path.insert(0, "/app")
    from app import app as fastapi
    return fastapi
