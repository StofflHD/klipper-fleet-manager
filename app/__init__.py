from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def _read_version() -> str:
    try:
        return (_ROOT / "VERSION").read_text().strip()
    except OSError:
        return "dev"


__version__ = _read_version()
