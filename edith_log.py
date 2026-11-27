"""Small shared error logger for EDITH's local voice and dashboard process."""

import re
import traceback
from datetime import datetime
from pathlib import Path


LOG_PATH = Path(__file__).resolve().parent / "edith.log"


def log_exception(stage: str, error: BaseException) -> None:
    """Print and persist a full traceback while redacting API secrets."""
    details = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    details = re.sub(r"gsk_[A-Za-z0-9_-]+", "[REDACTED_GROQ_KEY]", details)
    details = re.sub(
        r"(?i)(api[_ -]?key\s*[:=]\s*)[^\s,;]+",
        r"\1[REDACTED]",
        details,
    )
    entry = f"[{datetime.now().astimezone().isoformat(timespec='seconds')}] {stage} failed:\n{details}"
    print(entry, flush=True)
    try:
        with LOG_PATH.open("a", encoding="utf-8") as log_file:
            log_file.write(entry)
            if not entry.endswith("\n"):
                log_file.write("\n")
            log_file.write("\n")
    except OSError as log_error:
        print(f"Could not write {LOG_PATH}: {type(log_error).__name__}: {log_error}", flush=True)
