from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config_store import ConfigStore, get_paths
from .downloader import (
    get_folder_stats,
    get_runtime_versions,
    list_downloaded_files,
    probe_program_url,
    send_ntfy_notification,
    trigger_emby_refresh,
)
from .log_manager import LogManager
from .models import (
    AdhocDownloadRequest,
    ArchiveDeleteRequest,
    ProbeRequest,
    ProbeResponse,
    ProgramCreate,
    ProgramOut,
    ProgramUpdate,
    RunRequest,
    SettingsUpdate,
    StatusResponse,
    TestActionResponse,
)
from .scheduler import DownloadScheduler

CONFIG_DIR, DOWNLOAD_DIR, WORK_DIR = get_paths()
STATIC_DIR = Path(__file__).parent / "static"

store = ConfigStore(CONFIG_DIR)
log_manager = LogManager(CONFIG_DIR / "app.log")
log_manager.load_recent_from_file(limit=300)
scheduler = DownloadScheduler(
    store=store,
    logger=log_manager,
    download_root=DOWNLOAD_DIR,
    work_dir=WORK_DIR,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    log_manager.info("Radiko Downloader WebUI を起動しました")
    scheduler.start()
    yield
    scheduler.stop()
    log_manager.info("Radiko Downloader WebUI を停止しました")


app = FastAPI(
    title="Radiko Downloader WebUI",
    version="1.0.0",
    lifespan=lifespan,
)


def _enrich_program(prog: dict[str, Any]) -> ProgramOut:
    stats = get_folder_stats(DOWNLOAD_DIR, prog["folder"])
    return ProgramOut(
        id=prog["id"],
        url=prog["url"],
        folder=prog["folder"],
        program_name=prog.get("program_name", ""),
        enabled=bool(prog.get("enabled", True)),
        sanitized_folder=stats["sanitized_folder"],
        file_count=stats["file_count"],
        total_size_mb=stats["total_size_mb"],
        latest_file=stats["latest_file"],
        latest_mtime=stats["latest_mtime"],
    )


def _serialize_settings() -> dict[str, Any]:
    raw_cfg = store.load()
    eff_cfg = store.get_effective_config()
    env_flags = store.get_env_override_flags()
    return {
        "run_time": raw_cfg["run_time"],
        "run_on_startup": raw_cfg["run_on_startup"],
        "emby_url": eff_cfg["emby_url"] if env_flags["emby_url"] else raw_cfg["emby_url"],
        "has_emby_api_key": bool(eff_cfg["emby_api_key"]),
        "ntfy_url": eff_cfg["ntfy_url"] if env_flags["ntfy_url"] else raw_cfg["ntfy_url"],
        "has_ntfy_token": bool(eff_cfg["ntfy_token"]),
        "ntfy_user": eff_cfg["ntfy_user"] if env_flags["ntfy_user"] else raw_cfg["ntfy_user"],
        "has_ntfy_password": bool(eff_cfg["ntfy_password"]),
        "radiko_email": eff_cfg["radiko_email"] if env_flags["radiko_email"] else raw_cfg["radiko_email"],
        "has_radiko_password": bool(eff_cfg["radiko_password"]),
        "env_overrides": env_flags,
        "config_error": store.last_error,
        "config_path": str(store.config_path),
        "download_dir": str(DOWNLOAD_DIR),
        "versions": get_runtime_versions(),
    }


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    return {"status": "ok"}


@app.get("/api/status", response_model=StatusResponse)
def api_status() -> dict[str, Any]:
    return scheduler.get_status()


@app.get("/api/programs", response_model=list[ProgramOut])
def api_list_programs() -> list[ProgramOut]:
    return [_enrich_program(p) for p in store.list_programs()]


@app.post("/api/programs", response_model=ProgramOut, status_code=201)
def api_create_program(payload: ProgramCreate) -> ProgramOut:
    created = store.add_program(
        url=payload.url,
        folder=payload.folder,
        program_name=payload.program_name,
        enabled=payload.enabled,
    )
    log_manager.info(f"番組を追加しました: {created['folder']} ({created['url']})")
    return _enrich_program(created)


@app.put("/api/programs/{program_id}", response_model=ProgramOut)
def api_update_program(program_id: str, payload: ProgramUpdate) -> ProgramOut:
    updated = store.update_program(program_id, payload.model_dump(exclude_unset=True))
    if not updated:
        raise HTTPException(status_code=404, detail="指定された番組が見つかりません")
    log_manager.info(f"番組を更新しました: {updated['folder']}")
    return _enrich_program(updated)


@app.delete("/api/programs/{program_id}")
def api_delete_program(program_id: str) -> dict[str, Any]:
    removed = store.delete_program(program_id)
    if not removed:
        raise HTTPException(status_code=404, detail="指定された番組が見つかりません")
    log_manager.info(f"番組を削除しました: {removed['folder']}")
    return {"ok": True, "removed": removed}


@app.post("/api/programs/probe", response_model=ProbeResponse)
def api_probe_program(payload: ProbeRequest) -> ProbeResponse:
    url = payload.url.strip()
    if not (url.startswith("https://") or url.startswith("http://")):
        return ProbeResponse(ok=False, error="URLは http:// または https:// で始めてください")
    cfg = store.get_effective_config()
    result = probe_program_url(url, cfg)
    return ProbeResponse(**result)


@app.post("/api/run")
def api_run(payload: RunRequest | None = None) -> dict[str, Any]:
    program_id = payload.program_id if payload else None
    ok, msg = scheduler.trigger_run(mode="manual", program_id=program_id)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"ok": True, "message": msg}


@app.post("/api/download-once")
def api_download_once(payload: AdhocDownloadRequest) -> dict[str, Any]:
    try:
        urls = payload.get_clean_urls()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    ok, msg = scheduler.trigger_adhoc(
        urls=urls,
        folder=payload.folder,
        program_name=payload.program_name,
        use_archive=payload.use_archive,
    )
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    log_manager.info(f"単発ダウンロードを受け付けました: {len(urls)}件 / フォルダ={payload.folder or '(自動)'}")
    return {"ok": True, "message": msg, "count": len(urls)}


@app.post("/api/stop")
def api_stop() -> dict[str, Any]:
    ok, msg = scheduler.request_stop()
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"ok": True, "message": msg}


@app.get("/api/settings")
def api_get_settings() -> dict[str, Any]:
    return _serialize_settings()


@app.put("/api/settings")
def api_update_settings(payload: SettingsUpdate) -> dict[str, Any]:
    store.update_settings(
        run_time=payload.run_time,
        run_on_startup=payload.run_on_startup,
        emby_url=payload.emby_url,
        emby_api_key=payload.emby_api_key,
        clear_emby_api_key=payload.clear_emby_api_key,
        ntfy_url=payload.ntfy_url,
        ntfy_token=payload.ntfy_token,
        clear_ntfy_token=payload.clear_ntfy_token,
        ntfy_user=payload.ntfy_user,
        ntfy_password=payload.ntfy_password,
        clear_ntfy_password=payload.clear_ntfy_password,
        radiko_email=payload.radiko_email,
        radiko_password=payload.radiko_password,
        clear_radiko_password=payload.clear_radiko_password,
    )
    log_manager.info("設定を保存しました")
    return _serialize_settings()


@app.post("/api/actions/test-emby", response_model=TestActionResponse)
def api_test_emby() -> TestActionResponse:
    cfg = store.get_effective_config()
    ok, msg = trigger_emby_refresh(cfg.get("emby_url", ""), cfg.get("emby_api_key", ""))
    if ok:
        log_manager.ok(msg)
    else:
        log_manager.warn(msg)
    return TestActionResponse(ok=ok, message=msg)


@app.post("/api/actions/test-ntfy", response_model=TestActionResponse)
def api_test_ntfy() -> TestActionResponse:
    cfg = store.get_effective_config()
    ok, msg = send_ntfy_notification(
        cfg.get("ntfy_url", ""),
        "Radiko Downloader Test",
        "Radiko Downloader WebUI からのテスト通知です。",
        ntfy_token=cfg.get("ntfy_token", ""),
        ntfy_user=cfg.get("ntfy_user", ""),
        ntfy_password=cfg.get("ntfy_password", ""),
    )
    if ok:
        log_manager.ok(msg)
    else:
        log_manager.warn(msg)
    return TestActionResponse(ok=ok, message=msg)


@app.get("/api/logs")
def api_get_logs(
    after_id: int = Query(default=0, ge=0),
    limit: int = Query(default=300, ge=1, le=2000),
    level: str | None = Query(default=None),
) -> dict[str, Any]:
    return log_manager.get_entries(after_id=after_id, limit=limit, level=level)


@app.delete("/api/logs")
def api_clear_logs() -> dict[str, Any]:
    log_manager.clear()
    return {"ok": True}


@app.get("/api/downloads")
def api_list_downloads(folder: str = Query(default="")) -> dict[str, Any]:
    return list_downloaded_files(DOWNLOAD_DIR, folder_filter=folder)


@app.get("/api/archive")
def api_list_archive(q: str = Query(default="")) -> dict[str, Any]:
    entries = store.list_archive(query=q)
    return {"entries": entries, "count": len(entries)}


@app.post("/api/archive/delete")
def api_delete_archive_entry(payload: ArchiveDeleteRequest) -> dict[str, Any]:
    removed = store.remove_archive_entry(payload.entry)
    if not removed:
        raise HTTPException(status_code=404, detail="該当するアーカイブエントリが見つかりません")
    log_manager.info(f"アーカイブから削除しました（再取得対象化）: {payload.entry}")
    return {"ok": True}


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="WebUI ファイルが見つかりません")
    return FileResponse(index_path)
