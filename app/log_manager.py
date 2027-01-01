from __future__ import annotations

import logging
import sys
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    JST = ZoneInfo("Asia/Tokyo")
except Exception:
    JST = timezone(timedelta(hours=9))


def now_jst() -> datetime:
    return datetime.now(tz=JST)


class LogManager:
    """In-memory ring buffer + rotating file + stdout logger."""

    def __init__(self, log_path: Path, max_entries: int = 2000) -> None:
        self._lock = threading.Lock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)
        self._next_id = 1
        self._log_path = log_path
        self._file_logger = self._setup_file_logger(log_path)

    def _setup_file_logger(self, log_path: Path) -> logging.Logger | None:
        logger = logging.getLogger("radiko_downloader_file")
        logger.setLevel(logging.INFO)
        logger.handlers.clear()
        logger.propagate = False
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                log_path,
                maxBytes=2 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            logger.addHandler(handler)
            return logger
        except Exception as exc:
            print(f"[WARN] ログファイルの初期化に失敗しました: {exc}", flush=True)
            return None

    def load_recent_from_file(self, limit: int = 300) -> None:
        if not self._log_path.exists():
            return
        try:
            lines = self._log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            return
        with self._lock:
            for line in lines[-limit:]:
                if not line.strip():
                    continue
                level = "INFO"
                timestamp = ""
                message = line
                if line.startswith("[") and "]" in line:
                    end_ts = line.find("]")
                    timestamp = line[1:end_ts]
                    rest = line[end_ts + 1 :].lstrip()
                    if rest.startswith("[") and "]" in rest:
                        end_lv = rest.find("]")
                        candidate = rest[1:end_lv].upper()
                        if candidate in {"INFO", "OK", "WARN", "ERROR", "SKIP", "DEBUG"}:
                            level = candidate
                            message = rest[end_lv + 1 :].lstrip()
                self._entries.append(
                    {
                        "id": self._next_id,
                        "timestamp": timestamp,
                        "level": level,
                        "message": message,
                    }
                )
                self._next_id += 1

    def log(self, level: str, message: str) -> dict[str, Any]:
        lvl = level.upper()
        if lvl == "WARNING":
            lvl = "WARN"
        ts = now_jst().strftime("%Y-%m-%d %H:%M:%S")
        clean_msg = str(message).rstrip("\r\n")
        formatted = f"[{ts}] [{lvl}] {clean_msg}"

        with self._lock:
            entry = {
                "id": self._next_id,
                "timestamp": ts,
                "level": lvl,
                "message": clean_msg,
            }
            self._entries.append(entry)
            self._next_id += 1

        try:
            print(formatted, file=sys.stdout, flush=True)
        except Exception:
            pass

        if self._file_logger is not None:
            try:
                self._file_logger.info(formatted)
            except Exception:
                pass

        return entry

    def info(self, message: str) -> None:
        self.log("INFO", message)

    def ok(self, message: str) -> None:
        self.log("OK", message)

    def warn(self, message: str) -> None:
        self.log("WARN", message)

    def error(self, message: str) -> None:
        self.log("ERROR", message)

    def skip(self, message: str) -> None:
        self.log("SKIP", message)

    def get_entries(
        self,
        after_id: int = 0,
        limit: int = 300,
        level: str | None = None,
    ) -> dict[str, Any]:
        lvl_filter = level.upper() if level else None
        with self._lock:
            items = list(self._entries)
            latest_id = self._next_id - 1

        if after_id > 0:
            items = [item for item in items if item["id"] > after_id]
        if lvl_filter and lvl_filter != "ALL":
            items = [item for item in items if item["level"] == lvl_filter]
        if limit > 0 and len(items) > limit:
            items = items[-limit:]

        return {
            "entries": items,
            "latest_id": latest_id,
        }

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
        if self._log_path.exists():
            try:
                self._log_path.write_text("", encoding="utf-8")
            except Exception:
                pass
        self.info("ログをクリアしました")
