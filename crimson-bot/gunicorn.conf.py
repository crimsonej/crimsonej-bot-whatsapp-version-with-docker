import json
import os


def _config_port() -> str:
    """Read the port without importing bot (importing it here loaded the whole
    bot into the gunicorn master as well as the worker: double the memory)."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"), encoding="utf-8") as fh:
            return str(json.load(fh).get("port") or 5000)
    except Exception:
        return "5000"


bind = "0.0.0.0:" + (os.environ.get("BOT_PORT") or os.environ.get("PORT") or _config_port())

# One process: the bot keeps per-chat state in memory and runs background
# services that must exist exactly once. Threads handle concurrent chats; each
# request mostly waits on the LLM API, so threads are cheap here.
workers = 1
threads = int(os.environ.get("GUNICORN_THREADS") or 8)
worker_class = "gthread"
timeout = 120
graceful_timeout = 20
preload_app = False
accesslog = None


def post_worker_init(worker):
    import bot  # noqa: WPS433 - imported lazily on purpose

    bot.start_background_services()
