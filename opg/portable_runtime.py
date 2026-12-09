"""Choose the same CLI entry point when spawning portable practice workers."""
from pathlib import Path
import sys

_archive: Path | None = None


def set_archive_path(path: str | Path) -> None:
    """Record the launcher path supplied by the trusted zipapp bootstrap."""
    candidate = Path(path)
    if not candidate.is_absolute():
        raise ValueError("The portable archive path must be absolute")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError("The portable archive path must be a file")

    global _archive
    if _archive is not None and _archive != resolved:
        raise ValueError("The portable archive path is already configured")
    _archive = resolved


def opg_command() -> list[str]:
    """Return the interpreter and entry point for the current runtime."""
    if _archive is None:
        return [sys.executable, "-m", "opg"]
    return [sys.executable, str(_archive)]
