"""Clean WSGI entrypoint for running the isolated ingestor as a separate Python process."""

from __future__ import annotations

from ingestor.app import create_app
from ingestor.config import IngestorConfig


def main() -> None:
    cfg = IngestorConfig.from_env()
    app = create_app(config=cfg)
    try:
        from waitress import serve  # type: ignore

        print(f"[ingestor] Serving via waitress on http://{cfg.host}:{cfg.port}")
        serve(app, host=cfg.host, port=cfg.port, threads=4)
    except ImportError:
        app.run(host=cfg.host, port=cfg.port, use_reloader=False)


if __name__ == "__main__":
    main()
