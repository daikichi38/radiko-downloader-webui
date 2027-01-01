from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "run_time": "04:30",
    "run_on_startup": True,
    "programs": [],
    "emby_url": "",
    "emby_api_key": "",
    "ntfy_url": "",
    "ntfy_token": "",
    "ntfy_user": "",
    "ntfy_password": "",
    "radiko_email": "",
    "radiko_password": "",
}


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]', "_", name).strip()
    return cleaned or "radiko"


def get_paths() -> tuple[Path, Path, Path]:
    config_dir = Path(os.getenv("CONFIG_DIR", "/config"))
    download_dir = Path(os.getenv("DOWNLOAD_DIR", "/downloads"))
    work_dir = Path(os.getenv("WORK_DIR", "/tmp/radiko_work"))
    return config_dir, download_dir, work_dir


class ConfigStore:
    """Thread-safe, atomic config.json store with backward compatibility and env overrides."""

    def __init__(self, config_dir: Path) -> None:
        self._lock = threading.RLock()
        self.config_dir = config_dir
        self.config_path = config_dir / "config.json"
        self.archive_path = config_dir / "archive.txt"
        self.state_path = config_dir / "state.json"
        self.last_error: str | None = None
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        with self._lock:
            if not self.config_path.exists():
                self._atomic_write(self.config_path, DEFAULT_CONFIG)
                self.last_error = None
            else:
                try:
                    raw = self._read_raw()
                    normalized, changed = self._normalize(raw)
                    if changed:
                        self._atomic_write(self.config_path, normalized)
                    self.last_error = None
                except json.JSONDecodeError as exc:
                    self.last_error = f"config.json のJSON構文エラー: {exc}"
                except Exception as exc:
                    self.last_error = f"config.json の読み込みエラー: {exc}"

    def _read_raw(self) -> dict[str, Any]:
        with self.config_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("config.json のルートはオブジェクト形式である必要があります")
        return data

    def _normalize(self, raw: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        changed = False
        cfg = deepcopy(DEFAULT_CONFIG)
        for key in (
            "run_time",
            "run_on_startup",
            "emby_url",
            "emby_api_key",
            "ntfy_url",
            "ntfy_token",
            "ntfy_user",
            "ntfy_password",
            "radiko_email",
            "radiko_password",
        ):
            if key in raw:
                cfg[key] = raw[key]
            else:
                changed = True

        run_time = str(cfg.get("run_time") or "04:30").strip()
        if not re.match(r"^([01]\d|2[0-3]):([0-5]\d)$", run_time):
            cfg["run_time"] = "04:30"
            changed = True
        else:
            cfg["run_time"] = run_time

        cfg["run_on_startup"] = bool(cfg.get("run_on_startup", True))

        for str_key in (
            "emby_url",
            "emby_api_key",
            "ntfy_url",
            "ntfy_token",
            "ntfy_user",
            "ntfy_password",
            "radiko_email",
            "radiko_password",
        ):
            cfg[str_key] = str(cfg.get(str_key) or "").strip()

        raw_programs = raw.get("programs", [])
        if not isinstance(raw_programs, list):
            raw_programs = []
            changed = True

        normalized_programs: list[dict[str, Any]] = []
        for item in raw_programs:
            if not isinstance(item, dict):
                changed = True
                continue
            url = str(item.get("url") or "").strip()
            folder = str(item.get("folder") or "radiko").strip() or "radiko"
            program_name = str(item.get("program_name") or "").strip()
            prog_id = str(item.get("id") or "").strip()
            if not prog_id:
                prog_id = uuid.uuid4().hex[:12]
                changed = True
            if "enabled" not in item:
                enabled = True
                changed = True
            else:
                enabled = bool(item.get("enabled", True))
            normalized_programs.append(
                {
                    "id": prog_id,
                    "url": url,
                    "folder": folder,
                    "program_name": program_name,
                    "enabled": enabled,
                }
            )

        cfg["programs"] = normalized_programs
        return cfg, changed

    def _atomic_write(self, target: Path, data: dict[str, Any]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        # Validate JSON before touching disk
        json.loads(serialized)
        tmp_path = target.with_name(f".{target.name}.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            f.write(serialized)
            f.flush()
            os.fsync(f.fileno())
        tmp_path.replace(target)

    def _backup_corrupt_file(self) -> None:
        if self.config_path.exists() and self.last_error:
            bak_path = self.config_path.with_name("config.json.broken.bak")
            try:
                shutil.copy2(self.config_path, bak_path)
            except Exception:
                pass

    def load(self) -> dict[str, Any]:
        """Load config without crashing on corrupt JSON."""
        with self._lock:
            if not self.config_path.exists():
                self.last_error = None
                return deepcopy(DEFAULT_CONFIG)
            try:
                raw = self._read_raw()
                cfg, _ = self._normalize(raw)
                self.last_error = None
                return cfg
            except Exception as exc:
                self.last_error = f"config.json の読み込みエラー: {exc}"
                return deepcopy(DEFAULT_CONFIG)

    def get_effective_config(self) -> dict[str, Any]:
        """Return config with environment variable overrides applied (for runtime use)."""
        cfg = self.load()
        env_map = {
            "emby_url": "EMBY_URL",
            "emby_api_key": "EMBY_API_KEY",
            "ntfy_url": "NTFY_URL",
            "ntfy_token": "NTFY_TOKEN",
            "ntfy_user": "NTFY_USER",
            "ntfy_password": "NTFY_PASSWORD",
            "radiko_email": "RADIKO_EMAIL",
            "radiko_password": "RADIKO_PASSWORD",
        }
        for cfg_key, env_key in env_map.items():
            env_val = os.getenv(env_key, "").strip()
            if env_val:
                cfg[cfg_key] = env_val
        return cfg

    def get_env_override_flags(self) -> dict[str, bool]:
        return {
            "emby_url": bool(os.getenv("EMBY_URL", "").strip()),
            "emby_api_key": bool(os.getenv("EMBY_API_KEY", "").strip()),
            "ntfy_url": bool(os.getenv("NTFY_URL", "").strip()),
            "ntfy_token": bool(os.getenv("NTFY_TOKEN", "").strip()),
            "ntfy_user": bool(os.getenv("NTFY_USER", "").strip()),
            "ntfy_password": bool(os.getenv("NTFY_PASSWORD", "").strip()),
            "radiko_email": bool(os.getenv("RADIKO_EMAIL", "").strip()),
            "radiko_password": bool(os.getenv("RADIKO_PASSWORD", "").strip()),
        }

    def save(self, cfg: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._backup_corrupt_file()
            normalized, _ = self._normalize(cfg)
            self._atomic_write(self.config_path, normalized)
            self.last_error = None
            return normalized

    def list_programs(self) -> list[dict[str, Any]]:
        return self.load()["programs"]

    def get_program(self, program_id: str) -> dict[str, Any] | None:
        for prog in self.load()["programs"]:
            if prog["id"] == program_id:
                return prog
        return None

    def add_program(self, url: str, folder: str, program_name: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            cfg = self.load()
            new_prog = {
                "id": uuid.uuid4().hex[:12],
                "url": url.strip(),
                "folder": folder.strip(),
                "program_name": program_name.strip(),
                "enabled": bool(enabled),
            }
            cfg["programs"].append(new_prog)
            self.save(cfg)
            return new_prog

    def update_program(self, program_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            cfg = self.load()
            for prog in cfg["programs"]:
                if prog["id"] == program_id:
                    for key in ("url", "folder", "program_name", "enabled"):
                        if key in updates and updates[key] is not None:
                            prog[key] = updates[key]
                    self.save(cfg)
                    return deepcopy(prog)
            return None

    def delete_program(self, program_id: str) -> dict[str, Any] | None:
        with self._lock:
            cfg = self.load()
            removed = None
            remaining = []
            for prog in cfg["programs"]:
                if prog["id"] == program_id and removed is None:
                    removed = prog
                else:
                    remaining.append(prog)
            if removed is None:
                return None
            cfg["programs"] = remaining
            self.save(cfg)
            return removed

    def update_settings(
        self,
        *,
        run_time: str | None = None,
        run_on_startup: bool | None = None,
        emby_url: str | None = None,
        emby_api_key: str | None = None,
        clear_emby_api_key: bool = False,
        ntfy_url: str | None = None,
        ntfy_token: str | None = None,
        clear_ntfy_token: bool = False,
        ntfy_user: str | None = None,
        ntfy_password: str | None = None,
        clear_ntfy_password: bool = False,
        radiko_email: str | None = None,
        radiko_password: str | None = None,
        clear_radiko_password: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            cfg = self.load()
            if run_time is not None:
                cfg["run_time"] = run_time
            if run_on_startup is not None:
                cfg["run_on_startup"] = bool(run_on_startup)
            if emby_url is not None:
                cfg["emby_url"] = emby_url.rstrip("/")
            if clear_emby_api_key:
                cfg["emby_api_key"] = ""
            elif emby_api_key is not None and emby_api_key != "":
                cfg["emby_api_key"] = emby_api_key
            if ntfy_url is not None:
                cfg["ntfy_url"] = ntfy_url
            if clear_ntfy_token:
                cfg["ntfy_token"] = ""
            elif ntfy_token is not None and ntfy_token != "":
                cfg["ntfy_token"] = ntfy_token
            if ntfy_user is not None:
                cfg["ntfy_user"] = ntfy_user
            if clear_ntfy_password:
                cfg["ntfy_password"] = ""
            elif ntfy_password is not None and ntfy_password != "":
                cfg["ntfy_password"] = ntfy_password
            if radiko_email is not None:
                cfg["radiko_email"] = radiko_email
            if clear_radiko_password:
                cfg["radiko_password"] = ""
            elif radiko_password is not None and radiko_password != "":
                cfg["radiko_password"] = radiko_password
            return self.save(cfg)

    def read_state(self) -> dict[str, Any]:
        with self._lock:
            if not self.state_path.exists():
                return {}
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

    def write_state(self, state: dict[str, Any]) -> None:
        with self._lock:
            try:
                self._atomic_write(self.state_path, state)
            except Exception:
                pass

    def list_archive(self, query: str = "") -> list[str]:
        with self._lock:
            if not self.archive_path.exists():
                return []
            try:
                lines = [
                    line.strip()
                    for line in self.archive_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    if line.strip()
                ]
            except Exception:
                return []
        if query.strip():
            q = query.strip().lower()
            lines = [line for line in lines if q in line.lower()]
        return list(reversed(lines))

    def remove_archive_entry(self, entry: str) -> bool:
        target = entry.strip()
        if not target:
            return False
        with self._lock:
            if not self.archive_path.exists():
                return False
            lines = self.archive_path.read_text(encoding="utf-8", errors="replace").splitlines()
            new_lines = [line for line in lines if line.strip() != target]
            if len(new_lines) == len(lines):
                return False
            tmp_path = self.archive_path.with_name(f".{self.archive_path.name}.tmp")
            content = "\n".join(new_lines) + ("\n" if new_lines else "")
            tmp_path.write_text(content, encoding="utf-8")
            tmp_path.replace(self.archive_path)
            return True
