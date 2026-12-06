import importlib.util
from pathlib import Path

import pytest

CONF = Path(__file__).resolve().parent.parent / "gunicorn.conf.py"


def load(monkeypatch, **env):
    for key in ("BIND", "HOST", "PORT", "GUNICORN_WORKERS", "GUNICORN_THREADS"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location("gunicorn_conf_under_test", CONF)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_defaults_are_one_worker_with_threads(monkeypatch):
    conf = load(monkeypatch)
    assert conf.workers == 1
    assert conf.threads == 4
    assert conf.worker_class == "gthread"


def test_bind_follows_host_and_port(monkeypatch):
    assert load(monkeypatch, HOST="127.0.0.1", PORT="5001").bind == "127.0.0.1:5001"


def test_explicit_bind_wins(monkeypatch):
    assert load(monkeypatch, BIND="unix:/run/blog.sock", PORT="5001").bind == "unix:/run/blog.sock"


def test_warns_when_scaling_past_one_worker(monkeypatch):
    conf = load(monkeypatch, GUNICORN_WORKERS="3")
    messages = []

    class Log:
        def warning(self, msg, *args):
            messages.append(msg % args)

    conf.on_starting(type("Server", (), {"log": Log()})())
    assert messages and "per worker" in messages[0]


def test_no_warning_with_single_worker(monkeypatch):
    conf = load(monkeypatch)
    conf.on_starting(type("Server", (), {"log": pytest.fail})())  # would blow up if it logged
