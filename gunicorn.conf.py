"""Gunicorn configuration for production.

Run with:  gunicorn --config gunicorn.conf.py app:app

One worker with several threads is deliberate. Two things in this app are
per-process: the Flask-Limiter counters (in-memory storage) and the APScheduler
instance that auto-publishes scheduled posts. With N workers, rate limits would
be N times looser and every scheduled-post job would run N times. Threads give
enough concurrency for a SQLite-backed blog. See DEPLOYMENT.md before raising
GUNICORN_WORKERS.
"""
import os

from dotenv import load_dotenv

load_dotenv()

# Same HOST/PORT variables app.py used, so nginx and .env need no changes.
bind = os.getenv("BIND") or f"{os.getenv('HOST', '127.0.0.1')}:{os.getenv('PORT', '5000')}"

workers = int(os.getenv("GUNICORN_WORKERS", "1"))
threads = int(os.getenv("GUNICORN_THREADS", "4"))
worker_class = "gthread"

# Image uploads are converted to WebP in-request; nginx allows 300s upstream.
timeout = 120
graceful_timeout = 30
keepalive = 5

# Log to stdout/stderr so systemd/journald collects everything.
accesslog = "-"
errorlog = "-"
capture_output = True
loglevel = os.getenv("GUNICORN_LOGLEVEL", "info")


def on_starting(server):
    if workers > 1:
        server.log.warning(
            "GUNICORN_WORKERS=%d: rate limits are per worker and the scheduler runs in every "
            "worker. Use shared limiter storage and SCHEDULER_ENABLED=false (separate scheduler "
            "process) first, see DEPLOYMENT.md.", workers)


def post_worker_init(worker):
    """Publish anything that became due while the service was down (python app.py did this too)."""
    from core import update_scheduled_posts
    update_scheduled_posts()
