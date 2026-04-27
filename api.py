"""Top-level API entry point for uvicorn and Poetry scripts."""

from app import app  # noqa: F401 — re-exported for `uvicorn api:app`


def start_server():
    """Entry point for `poetry run api`."""
    from app.main import start_server as _start_server

    _start_server()
