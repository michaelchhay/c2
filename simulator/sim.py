import os
import time
import httpx

BACKEND_URL = os.getenv("BACKEND_URL", "http://backend:8000")

def main():
    print(f"[SIM] Starting up. Target backend: {BACKEND_URL}")
    while True:
        try:
            resp = httpx.get(f"{BACKEND_URL}/health", timeout=2.0)
            print(f"[SIM] Backend health check: {resp.status_code} {resp.json()}")
        except Exception as e:
            print(f"[SIM] Waiting for backend... ({e})")
        time.sleep(3)

if __name__ == "__main__":
    main()