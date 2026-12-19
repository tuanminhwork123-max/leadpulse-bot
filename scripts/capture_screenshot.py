from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCREENSHOT_PATH = PROJECT_ROOT / "docs" / "screenshots" / "dashboard.png"
CHROME_PATH = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
HOST = "127.0.0.1"
PORT = 8102
BASE_URL = f"http://{HOST}:{PORT}"


def wait_for_health(timeout_seconds: float = 20.0) -> None:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            resp = httpx.get(f"{BASE_URL}/api/health", timeout=2.0)
            if resp.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.35)
    raise RuntimeError(f"Server did not become healthy at {BASE_URL}/api/health within {timeout_seconds}s")


def main() -> None:
    if not CHROME_PATH.exists():
        raise FileNotFoundError(f"Chrome executable not found at {CHROME_PATH}")

    SCREENSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="leadpulse_shot_", ignore_cleanup_errors=True) as tmp_dir:
        tmp_db = Path(tmp_dir) / "screenshot.db"
        env = os.environ.copy()
        env["LEADPULSE_DB_PATH"] = str(tmp_db)
        env["LEADPULSE_AUTO_SEED"] = "1"

        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                HOST,
                "--port",
                str(PORT),
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        try:
            wait_for_health()
            # Trigger one idempotent rescan so the Duplicates Filtered KPI shows live dedup in action
            httpx.post(
                f"{BASE_URL}/api/scan",
                json={"include_fixtures": True, "custom_rss_urls": [], "use_llm": False},
                timeout=10.0,
            ).raise_for_status()

            cmd = [
                str(CHROME_PATH),
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--hide-scrollbars",
                "--window-size=1440,920",
                "--virtual-time-budget=6000",
                f"--screenshot={SCREENSHOT_PATH}",
                f"{BASE_URL}/?demo=1",
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                raise RuntimeError(
                    f"Chrome headless capture failed (rc={result.returncode}): {result.stderr}"
                )
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
            time.sleep(0.25)

    if not SCREENSHOT_PATH.exists():
        raise RuntimeError(f"Screenshot was not created at {SCREENSHOT_PATH}")

    size_bytes = SCREENSHOT_PATH.stat().st_size
    if size_bytes <= 30_000:
        raise RuntimeError(f"Screenshot too small ({size_bytes} bytes <= 30,000 bytes)")

    print(f"Captured {SCREENSHOT_PATH} ({size_bytes:,} bytes)")


if __name__ == "__main__":
    main()
