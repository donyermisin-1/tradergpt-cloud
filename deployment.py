"""Public deployment addresses and a one-way verifier, never a secret."""
import os

PUBLIC_URL = "https://tradergpt-cloud.onrender.com"
CLOCK_URL = "https://tradergpt-otc-clock.dony-apps-ba4cc6.workers.dev"
SCAN_SHA256 = "eb466fcd3006866dbaba9383058147f0191c940f05865dd7c0a83a813159bbb9"
RELEASE = os.getenv("RENDER_GIT_COMMIT", "local")[:10]
