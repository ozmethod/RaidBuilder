"""A small local error log, so a problem in the windowed program leaves a trace."""

import sys
import threading
import traceback
from datetime import datetime

from raid_paths import DATA_DIR

LOG_PATH = DATA_DIR / "error_log.txt"
MAX_LOG_BYTES = 500_000


def write(where, detail=None):
    """Append one entry (the active exception when no detail is given). Never raises."""
    try:
        text = detail if detail is not None else traceback.format_exc()
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > MAX_LOG_BYTES:
            LOG_PATH.replace(LOG_PATH.with_name("error_log_old.txt"))
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"=== {datetime.now():%Y-%m-%d %H:%M:%S}  {where}\n{text.rstrip()}\n\n")
    except OSError:
        pass  # logging must never become a second problem


def write_exception(where, kind, value, tb):
    write(where, "".join(traceback.format_exception(kind, value, tb)))


def install():
    """Log anything that escapes the main thread or a background thread."""

    def main_hook(kind, value, tb):
        write_exception("Unhandled error", kind, value, tb)
        if sys.stderr is not None:
            sys.__excepthook__(kind, value, tb)

    def thread_hook(args):
        if args.exc_type is not SystemExit:
            write_exception(
                f"Background task {getattr(args.thread, 'name', '')}",
                args.exc_type,
                args.exc_value,
                args.exc_traceback,
            )

    sys.excepthook = main_hook
    threading.excepthook = thread_hook
