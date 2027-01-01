from __future__ import annotations

import re
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, field_validator


TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class ProgramBase(BaseModel):
    url: str = Field(..., min_length=1, max_length=500)
    folder: str = Field(..., min_length=1, max_length=120)
    program_name: str = Field(default="", max_length=120)
    enabled: bool = Field(default=True)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        v = value.strip()
        if not (v.startswith("https://") or v.startswith("http://")):
            raise ValueError("URLは http:// または https:// で始めてください")
        return v

    @field_validator("folder")
    @classmethod
    def validate_folder(cls, value: str) -> str:
        v = value.strip()
        if not v:
            raise ValueError("フォルダ名を入力してください")
        if v in {".", ".."}:
            raise ValueError("使用できないフォルダ名です")
        return v

    @field_validator("program_name")
    @classmethod
    def strip_program_name(cls, value: str) -> str:
        return value.strip()


class ProgramCreate(ProgramBase):
    pass


class ProgramUpdate(BaseModel):
    url: Optional[str] = Field(default=None, min_length=1, max_length=500)
    folder: Optional[str] = Field(default=None, min_length=1, max_length=120)
    program_name: Optional[str] = Field(default=None, max_length=120)
    enabled: Optional[bool] = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        v = value.strip()
        if not (v.startswith("https://") or v.startswith("http://")):
            raise ValueError("URLは http:// または https:// で始めてください")
        return v

    @field_validator("folder")
    @classmethod
    def validate_folder(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        v = value.strip()
        if not v:
            raise ValueError("フォルダ名を入力してください")
        if v in {".", ".."}:
            raise ValueError("使用できないフォルダ名です")
        return v

    @field_validator("program_name")
    @classmethod
    def strip_program_name(cls, value: Optional[str]) -> Optional[str]:
        return value.strip() if value is not None else None


class ProgramOut(ProgramBase):
    id: str
    sanitized_folder: str
    file_count: int = 0
    total_size_mb: float = 0.0
    latest_file: Optional[str] = None
    latest_mtime: Optional[str] = None


class SettingsUpdate(BaseModel):
    run_time: Optional[str] = None
    run_on_startup: Optional[bool] = None
    emby_url: Optional[str] = None
    emby_api_key: Optional[str] = None
    clear_emby_api_key: bool = False
    ntfy_url: Optional[str] = None
    ntfy_token: Optional[str] = None
    clear_ntfy_token: bool = False
    ntfy_user: Optional[str] = None
    ntfy_password: Optional[str] = None
    clear_ntfy_password: bool = False
    radiko_email: Optional[str] = None
    radiko_password: Optional[str] = None
    clear_radiko_password: bool = False

    @field_validator("run_time")
    @classmethod
    def validate_run_time(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        v = value.strip()
        if not TIME_RE.match(v):
            raise ValueError("実行時刻は HH:MM 形式（例: 04:30）で指定してください")
        return v

    @field_validator("emby_url", "ntfy_url", "ntfy_user", "radiko_email")
    @classmethod
    def strip_opt_str(cls, value: Optional[str]) -> Optional[str]:
        return value.strip() if value is not None else None


class ProbeRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=500)


class ProbeResponse(BaseModel):
    ok: bool
    title: str = ""
    series: str = ""
    release_date: str = ""
    release_time: str = ""
    episode_count: int = 0
    suggested_folder: str = ""
    error: str = ""


class AdhocDownloadRequest(BaseModel):
    url: Optional[str] = Field(default=None, max_length=500)
    urls: list[str] = Field(default_factory=list, max_length=100)
    folder: str = Field(default="", max_length=120)
    program_name: str = Field(default="", max_length=120)
    use_archive: bool = Field(default=False)

    @field_validator("folder")
    @classmethod
    def validate_folder(cls, value: str) -> str:
        v = value.strip()
        if v in {".", ".."}:
            raise ValueError("使用できないフォルダ名です")
        return v

    @field_validator("program_name")
    @classmethod
    def strip_program_name(cls, value: str) -> str:
        return value.strip()

    def get_clean_urls(self) -> list[str]:
        candidates: list[str] = []
        if self.urls:
            candidates.extend(self.urls)
        if self.url:
            candidates.append(self.url)

        seen: set[str] = set()
        cleaned: list[str] = []
        for raw in candidates:
            u = str(raw or "").strip()
            if not u:
                continue
            if not (u.startswith("https://") or u.startswith("http://")):
                raise ValueError(f"無効なURLです（http:// または https:// で始めてください）: {u}")
            if u not in seen:
                seen.add(u)
                cleaned.append(u)
        if not cleaned:
            raise ValueError("ダウンロードするURLを1件以上入力してください")
        return cleaned


class ArchiveDeleteRequest(BaseModel):
    entry: str = Field(..., min_length=1, max_length=300)


class TestActionResponse(BaseModel):
    ok: bool
    message: str


class RunRequest(BaseModel):
    program_id: Optional[str] = None


class StatusResponse(BaseModel):
    running: bool
    stop_requested: bool
    current_mode: Optional[Literal["startup", "scheduled", "manual", "single", "adhoc"]] = None
    current_program: Optional[str] = None
    started_at: Optional[str] = None
    last_finished_at: Optional[str] = None
    last_summary: dict[str, Any] = Field(default_factory=dict)
    next_run_at: Optional[str] = None
    run_time: str
    run_on_startup: bool
    config_error: Optional[str] = None
    program_count: int = 0
    enabled_program_count: int = 0
    total_files: int = 0
    total_size_mb: float = 0.0
