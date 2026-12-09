"""Local non-Docker launcher for FastAPI app (main.py) and Streamlit Demo UI."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env.setdefault("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment")
    env.setdefault("INGESTOR_URL", "http://127.0.0.1:8001")
    env.setdefault("API_BASE_URL", "http://127.0.0.1:8000")
    env["PAPER_ONLY"] = "true"

    subprocess.run([sys.executable, "-m", "ingestor.migrate"], cwd=str(ROOT), env=env, check=True)

    api_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=str(ROOT),
        env=env,
    )
    ui_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            "ui/streamlit_app.py",
            "--server.address=127.0.0.1",
            "--server.port=8501",
            "--server.headless=true",
        ],
        cwd=str(ROOT),
        env=env,
    )
    print(f"[app] FastAPI PID={api_proc.pid} on http://127.0.0.1:8000")
    print(f"[ui] Streamlit PID={ui_proc.pid} on http://127.0.0.1:8501")
    try:
        api_proc.wait()
    finally:
        ui_proc.terminate()


if __name__ == "__main__":
    main()
