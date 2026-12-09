"""Launch the isolated ingestor service as a separate sanitized Python process (no Docker required)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRUBBED_ENV_KEYS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
    "MISTRAL_API_KEY",
    "COHERE_API_KEY",
    "HUGGINGFACEHUB_API_TOKEN",
    "AZURE_OPENAI_API_KEY",
    "UPSTOX_API_KEY",
    "UPSTOX_API_SECRET",
    "UPSTOX_ACCESS_TOKEN",
    "ZERODHA_API_KEY",
    "ZERODHA_API_SECRET",
    "KITE_API_KEY",
    "KITE_ACCESS_TOKEN",
    "ANGEL_API_KEY",
    "DHAN_ACCESS_TOKEN",
    "FYERS_ACCESS_TOKEN",
)


def build_isolated_env() -> dict[str, str]:
    """Construct child process environment with zero LLM or broker keys."""
    env = dict(os.environ)
    for key in SCRUBBED_ENV_KEYS:
        env.pop(key, None)
    env["PYTHONPATH"] = str(ROOT)
    env["PAPER_ONLY"] = "true"
    env["STRICT_NO_LLM_ENV"] = "true"
    env.setdefault(
        "DATABASE_URL",
        "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment",
    )
    env.setdefault("INGESTOR_HOST", "127.0.0.1")
    env.setdefault("INGESTOR_PORT", "8001")
    return env


def start_ingestor_subprocess(env: dict[str, str] | None = None) -> subprocess.Popen[str]:
    """Start ingestor in an isolated Python child process after running DB migrations."""
    child_env = env or build_isolated_env()
    subprocess.run(
        [sys.executable, "-m", "ingestor.migrate"],
        cwd=str(ROOT),
        env=child_env,
        check=True,
    )

    cmd = [sys.executable, "-m", "ingestor.worker"]
    return subprocess.Popen(cmd, cwd=str(ROOT), env=child_env, text=True)


def main() -> None:
    proc = start_ingestor_subprocess()
    print(f"[ingestor] Started isolated process PID={proc.pid} on {os.environ.get('INGESTOR_HOST', '127.0.0.1')}:{os.environ.get('INGESTOR_PORT', '8001')}")
    proc.wait()
    sys.exit(proc.returncode or 0)


if __name__ == "__main__":
    main()
