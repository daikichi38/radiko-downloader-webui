from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from .config_store import ConfigStore
from .downloader import list_downloaded_files, run_download_batch
from .log_manager import LogManager, now_jst

RunMode = Literal["startup", "scheduled", "manual", "single", "adhoc"]


def compute_next_run(run_time: str, now: datetime | None = None) -> str:
    current = now or now_jst()
    try:
        hour_s, min_s = run_time.split(":")
        hour, minute = int(hour_s), int(min_s)
    except Exception:
        hour, minute = 4, 30
    candidate = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= current:
        candidate = candidate + timedelta(days=1)
    return candidate.strftime("%Y-%m-%d %H:%M")


class DownloadScheduler:
    """Manages periodic scheduling and single-flight background downloads."""

    def __init__(
        self,
        store: ConfigStore,
        logger: LogManager,
        download_root: Path,
        work_dir: Path,
    ) -> None:
        self._store = store
        self._logger = logger
        self._download_root = download_root
        self._work_dir = work_dir

        self._lock = threading.Lock()
        self._stop_app_event = threading.Event()
        self._cancel_run_event = threading.Event()
        self._scheduler_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None

        self._running = False
        self._current_mode: RunMode | None = None
        self._current_program: str | None = None
        self._started_at: str | None = None
        self._last_finished_at: str | None = None
        self._last_summary: dict[str, Any] = {}
        self._last_run_date: str = ""

        state = self._store.read_state()
        self._last_run_date = str(state.get("last_run_date") or "")
        self._last_finished_at = state.get("last_finished_at")
        if isinstance(state.get("last_summary"), dict):
            self._last_summary = state["last_summary"]

    def start(self) -> None:
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            return
        self._stop_app_event.clear()
        self._scheduler_thread = threading.Thread(target=self._loop, name="radiko-scheduler", daemon=True)
        self._scheduler_thread.start()

    def stop(self) -> None:
        self._stop_app_event.set()
        self._cancel_run_event.set()
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            self._scheduler_thread.join(timeout=3)

    def _loop(self) -> None:
        cfg = self._store.load()
        if self._store.last_error:
            self._logger.error(f"起動時設定エラー: {self._store.last_error}")
        elif cfg.get("run_on_startup", True):
            self._logger.info("起動時チェックを実行します")
            self.trigger_run(mode="startup")

        while not self._stop_app_event.is_set():
            now = now_jst()
            cfg = self._store.load()
            target_time = str(cfg.get("run_time") or "04:30")
            today_str = now.strftime("%Y-%m-%d")

            if (
                not self._store.last_error
                and now.strftime("%H:%M") == target_time
                and self._last_run_date != today_str
            ):
                started, _ = self.trigger_run(mode="scheduled")
                if started:
                    self._last_run_date = today_str
                    self._persist_state()

            self._stop_app_event.wait(15)

    def _persist_state(self) -> None:
        self._store.write_state(
            {
                "last_run_date": self._last_run_date,
                "last_finished_at": self._last_finished_at,
                "last_summary": self._last_summary,
            }
        )

    def _set_current_program(self, folder: str | None) -> None:
        with self._lock:
            self._current_program = folder

    def trigger_run(
        self,
        *,
        mode: RunMode = "manual",
        program_id: str | None = None,
    ) -> tuple[bool, str]:
        with self._lock:
            if self._running:
                return False, "現在ダウンロード処理を実行中です。完了または停止後に再実行してください。"

            cfg = self._store.get_effective_config()
            if self._store.last_error:
                return False, self._store.last_error

            all_programs = cfg.get("programs", [])
            if program_id:
                selected = [p for p in all_programs if p.get("id") == program_id]
                if not selected:
                    return False, "指定された番組が見つかりません"
                mode = "single"
            else:
                selected = [p for p in all_programs if p.get("enabled", True)]
                if not selected:
                    return False, "有効な番組が登録されていません"

            self._running = True
            self._cancel_run_event.clear()
            self._current_mode = mode
            self._current_program = selected[0].get("folder")
            self._started_at = now_jst().strftime("%Y-%m-%d %H:%M:%S")

            self._worker_thread = threading.Thread(
                target=self._run_worker,
                args=(selected, cfg, mode),
                name="radiko-worker",
                daemon=True,
            )
            self._worker_thread.start()
            return True, f"ダウンロードチェックを開始しました（{len(selected)}番組）"

    def trigger_adhoc(
        self,
        *,
        urls: list[str],
        folder: str = "",
        program_name: str = "",
        use_archive: bool = False,
    ) -> tuple[bool, str]:
        with self._lock:
            if self._running:
                return False, "現在ダウンロード処理を実行中です。完了または停止後に再実行してください。"

            clean_urls = [str(u).strip() for u in urls if str(u).strip()]
            if not clean_urls:
                return False, "ダウンロードするURLを1件以上指定してください"

            cfg = self._store.get_effective_config()
            clean_folder = folder.strip()
            clean_program_name = program_name.strip()
            items = [
                {
                    "id": f"adhoc-{idx}",
                    "url": u,
                    "folder": clean_folder,
                    "program_name": clean_program_name,
                    "auto_folder": not bool(clean_folder),
                    "use_archive": bool(use_archive),
                }
                for idx, u in enumerate(clean_urls, start=1)
            ]

            self._running = True
            self._cancel_run_event.clear()
            self._current_mode = "adhoc"
            self._current_program = clean_folder or clean_urls[0]
            self._started_at = now_jst().strftime("%Y-%m-%d %H:%M:%S")

            self._worker_thread = threading.Thread(
                target=self._run_worker,
                args=(items, cfg, "adhoc"),
                name="radiko-worker",
                daemon=True,
            )
            self._worker_thread.start()
            return True, f"単発ダウンロードを開始しました（{len(items)}件）"

    def _run_worker(self, programs: list[dict[str, Any]], cfg: dict[str, Any], mode: RunMode) -> None:
        summary: dict[str, Any] = {}
        try:
            summary = run_download_batch(
                programs=programs,
                cfg=cfg,
                archive_path=self._store.archive_path,
                work_dir=self._work_dir,
                download_root=self._download_root,
                logger=self._logger,
                stop_event=self._cancel_run_event,
                on_program_change=self._set_current_program,
            )
        except Exception as exc:
            self._logger.error(f"予期しないダウンロードエラー: {exc}")
            summary = {
                "checked": len(programs),
                "downloaded": 0,
                "skipped": 0,
                "errors": 1,
                "cancelled": False,
                "items": [],
            }
        finally:
            with self._lock:
                self._running = False
                self._current_mode = None
                self._current_program = None
                self._last_finished_at = now_jst().strftime("%Y-%m-%d %H:%M:%S")
                self._last_summary = summary
                if mode == "scheduled":
                    self._last_run_date = now_jst().strftime("%Y-%m-%d")
                self._persist_state()

    def request_stop(self) -> tuple[bool, str]:
        with self._lock:
            if not self._running:
                return False, "実行中の処理はありません"
            self._cancel_run_event.set()
            return True, "停止リクエストを送信しました（現在のチャンク完了後に中断します）"

    def get_status(self) -> dict[str, Any]:
        cfg = self._store.load()
        programs = cfg.get("programs", [])
        dl_summary = list_downloaded_files(self._download_root)

        with self._lock:
            return {
                "running": self._running,
                "stop_requested": self._cancel_run_event.is_set() if self._running else False,
                "current_mode": self._current_mode,
                "current_program": self._current_program,
                "started_at": self._started_at,
                "last_finished_at": self._last_finished_at,
                "last_summary": dict(self._last_summary),
                "next_run_at": compute_next_run(str(cfg.get("run_time") or "04:30")),
                "run_time": str(cfg.get("run_time") or "04:30"),
                "run_on_startup": bool(cfg.get("run_on_startup", True)),
                "config_error": self._store.last_error,
                "program_count": len(programs),
                "enabled_program_count": sum(1 for p in programs if p.get("enabled", True)),
                "total_files": dl_summary["total_files"],
                "total_size_mb": dl_summary["total_size_mb"],
            }
