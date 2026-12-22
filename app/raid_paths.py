"""Shared portable paths; independent of the working directory."""

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
DEV_DIR = ROOT / "dev"
FIXTURE_DIR = ROOT / "tests" / "fixtures"


def config_file(name, root=ROOT):
    """Prefer the organized configuration; support a missing file in an old layout."""
    root = Path(root)
    path = root / "config" / name
    legacy = root / name
    return legacy if not path.exists() and legacy.is_file() else path


def migrate_local_file(name, root=ROOT):
    """Copy an old local file once; never overwrite either copy or delete the original."""
    root = Path(root)
    dest = root / "data" / name
    legacy = root / name
    if dest.exists() or not legacy.is_file():
        return dest
    contents = legacy.read_bytes()
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation protects an existing destination, including concurrent
    # launches. Leave the original unchanged for a manual rollback.
    try:
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return dest
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(contents)
            file.flush()
            os.fsync(file.fileno())
    except OSError:
        dest.unlink(missing_ok=True)
        raise
    return dest
