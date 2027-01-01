from __future__ import annotations

import base64
import importlib.metadata
import json
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from .config_store import sanitize_filename
from .log_manager import JST, LogManager, now_jst

try:
    import yt_dlp
except ImportError:  # pragma: no cover - allows syntax checks without deps installed
    yt_dlp = None  # type: ignore[assignment]

try:
    from mutagen.mp4 import MP4
except ImportError:  # pragma: no cover
    MP4 = None  # type: ignore[assignment]


AUDIO_EXTS = ("m4a", "aac", "mp4", "ts", "mp3")
MAX_DOWNLOAD_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (5, 12)
BATCH_COOLDOWN_SECONDS = 2

TRANSIENT_ERROR_PATTERNS = (
    "http error 502",
    "http error 503",
    "http error 504",
    "http error 429",
    "bad gateway",
    "gateway timeout",
    "service unavailable",
    "temporarily unavailable",
    "url must be a string",
    "failed to get dr-wowza",
    "timed out",
    "connection reset",
    "remote end closed",
    "incomplete read",
)


class DownloadCancelled(Exception):
    """Raised when the user requests cancellation of an active run."""


def _is_transient_error(text: str) -> bool:
    low = text.lower()
    return any(pat in low for pat in TRANSIENT_ERROR_PATTERNS)


class _YtDlpLogger:
    """Routes yt-dlp log lines into LogManager with smart classification."""

    def __init__(self, logger: LogManager, has_premium: bool, stats: dict[str, Any]) -> None:
        self._logger = logger
        self._has_premium = has_premium
        self._stats = stats

    def debug(self, msg: str) -> None:
        text = str(msg).strip()
        if not text:
            return
        if text.startswith("[download]") and "%" in text:
            return
        if (
            "has already been recorded in the archive" in text
            or "Downloading item " in text
            or "Extracting URL:" in text
            or "Finished downloading playlist:" in text
            or "Adding metadata to" in text
            or "Embedding thumbnail in" in text
        ):
            self._logger.info(text)

    def info(self, msg: str) -> None:
        text = str(msg).strip()
        if text:
            self._logger.info(text)

    def warning(self, msg: str) -> None:
        text = str(msg).strip()
        if not text:
            return
        if _is_transient_error(text):
            self._stats["transient_error"] = True
        if "dr-wowza" in text.lower():
            self._stats["dr_wowza_failed"] = True
        self._logger.warn(text)

    def error(self, msg: str) -> None:
        text = str(msg).strip()
        if not text:
            return
        if "only available with a Timefree 30 subscription" in text and not self._has_premium:
            self._stats["skipped"] = int(self._stats.get("skipped", 0)) + 1
            self._logger.skip(f"タイムフリー30対象外のためスキップ: {text}")
            return
        if _is_transient_error(text):
            self._stats["transient_error"] = True
        if "dr-wowza" in text.lower():
            self._stats["dr_wowza_failed"] = True
        self._stats["errors"] = int(self._stats.get("errors", 0)) + 1
        self._logger.error(text)


def extract_jst_datetime_parts(info: dict[str, Any]) -> dict[str, str]:
    """UTC timestamp 等を日本時間 (+9h) に変換し、日付・時刻パーツを返す。"""
    ts = info.get("timestamp") or info.get("release_timestamp")
    if ts:
        dt = datetime.fromtimestamp(float(ts), tz=JST)
        return {
            "yyyymmdd": dt.strftime("%Y%m%d"),
            "yyyy": dt.strftime("%Y"),
            "mmdd": dt.strftime("%m%d"),
            "iso_date": dt.strftime("%Y-%m-%d"),
            "hhmm": dt.strftime("%H%M"),
            "time_colon": dt.strftime("%H:%M"),
        }

    # radiko のタイムフリー URL / ID から YYYYMMDDHHMMSS をフォールバック抽出
    for candidate_key in ("webpage_url", "original_url", "url", "id"):
        raw = str(info.get(candidate_key) or "")
        match = re.search(r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})\d{2}(?:$|\D)", raw)
        if match:
            yyyy, mm, dd, hh, mi = match.groups()
            return {
                "yyyymmdd": f"{yyyy}{mm}{dd}",
                "yyyy": yyyy,
                "mmdd": f"{mm}{dd}",
                "iso_date": f"{yyyy}-{mm}-{dd}",
                "hhmm": f"{hh}{mi}",
                "time_colon": f"{hh}:{mi}",
            }

    for key in ("release_date", "upload_date"):
        val = info.get(key)
        if val and re.match(r"^\d{8}$", str(val)):
            s = str(val)
            return {
                "yyyymmdd": s,
                "yyyy": s[:4],
                "mmdd": s[4:8],
                "iso_date": f"{s[:4]}-{s[4:6]}-{s[6:8]}",
                "hhmm": "",
                "time_colon": "",
            }

    dt = now_jst()
    return {
        "yyyymmdd": dt.strftime("%Y%m%d"),
        "yyyy": dt.strftime("%Y"),
        "mmdd": dt.strftime("%m%d"),
        "iso_date": dt.strftime("%Y-%m-%d"),
        "hhmm": "",
        "time_colon": "",
    }


def extract_jst_date_str(info: dict[str, Any]) -> str:
    """UTC timestamp を日本時間 (+9h) に変換して YYYYMMDD を確定する。"""
    return extract_jst_datetime_parts(info)["yyyymmdd"]


def finalize_and_move(
    info_path: Path,
    target_folder: str,
    program_override: str,
    download_root: Path,
    logger: LogManager,
    auto_folder: bool = False,
    use_archive: bool = True,
    will_retry: bool = False,
) -> dict[str, Any] | None:
    """ダウンロード済み音声ファイルを Emby 向け命名・MP4 タグ付きで配置する。"""
    with info_path.open("r", encoding="utf-8") as f:
        info = json.load(f)

    if info.get("_type") == "playlist":
        return None

    video_id = str(info.get("id", ""))
    base_stem = info_path.name.removesuffix(".info.json")
    base_path = info_path.parent / base_stem

    audio_file: Path | None = None
    for ext in AUDIO_EXTS:
        candidate = Path(f"{base_path}.{ext}")
        if candidate.exists() and candidate.stat().st_size > 0:
            audio_file = candidate
            break

    if not audio_file:
        if will_retry:
            logger.warn(f"音声ファイルが取得できなかったため再試行します: {video_id}")
        elif use_archive:
            logger.warn(
                f"有効な音声ファイルが見つかりません（0Bまたは欠損）: {video_id} "
                f"— 再取得したい場合はアーカイブタブから該当IDを削除してください"
            )
        else:
            logger.warn(f"有効な音声ファイルが見つかりません（0Bまたは欠損）: {video_id}")
        return None

    raw_program = (
        program_override
        or info.get("series")
        or info.get("album")
        or info.get("playlist_title")
        or target_folder
        or info.get("title")
        or "radiko"
    )
    program_name = sanitize_filename(str(raw_program))
    episode_title = str(info.get("title") or program_name)

    dt_parts = extract_jst_datetime_parts(info)
    yyyy = dt_parts["yyyy"]
    mmdd = dt_parts["mmdd"]
    iso_date = dt_parts["iso_date"]
    hhmm = dt_parts["hhmm"]
    time_colon = dt_parts["time_colon"]

    if hhmm:
        tagged_title = f"{iso_date} {time_colon} {episode_title}"
        out_filename = f"S{yyyy}E{mmdd}.{program_name}_{iso_date}_{hhmm}.m4a"
    else:
        tagged_title = f"{iso_date} {episode_title}"
        out_filename = f"S{yyyy}E{mmdd}.{program_name}_{iso_date}.m4a"
    resolved_folder = str(raw_program) if (auto_folder or not target_folder.strip()) else target_folder
    safe_folder = sanitize_filename(resolved_folder)
    dest_dir = download_root / safe_folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / out_filename
    tmp_dest_path = dest_dir / f".{out_filename}.tmp"

    shutil.copy2(audio_file, tmp_dest_path)

    if MP4 is not None:
        try:
            mp4 = MP4(str(tmp_dest_path))
            mp4["\xa9nam"] = [tagged_title]
            mp4["\xa9alb"] = [program_name]
            mp4["\xa9day"] = [iso_date]
            mp4.save()
        except Exception as exc:
            logger.warn(f"タグの追加更新をスキップしました ({video_id}): {exc}")
    else:
        logger.warn("mutagen がインストールされていないため MP4 タグ更新をスキップしました")

    tmp_dest_path.replace(dest_path)
    size_mb = dest_path.stat().st_size / (1024 * 1024)
    logger.ok(f"保存完了 ({size_mb:.1f}MB): {safe_folder}/{out_filename}")

    # 番組フォルダ一覧表示用に folder.jpg を無ければ生成
    folder_jpg = dest_dir / "folder.jpg"
    if not folder_jpg.exists() and shutil.which("ffmpeg"):
        for thumb_ext in ("jpg", "jpeg", "png", "webp"):
            thumb_candidate = Path(f"{base_path}.{thumb_ext}")
            if thumb_candidate.exists():
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-i",
                        str(thumb_candidate),
                        str(folder_jpg),
                    ],
                    check=False,
                )
                break

    return {
        "video_id": video_id,
        "folder": safe_folder,
        "filename": out_filename,
        "title": tagged_title,
        "size_mb": round(size_mb, 2),
    }


def trigger_emby_refresh(emby_url: str, emby_api_key: str) -> tuple[bool, str]:
    base = emby_url.strip().rstrip("/")
    key = emby_api_key.strip()
    if not base or not key:
        return False, "Emby URL と API キーが設定されていません"

    endpoint = f"{base}/Library/Refresh"
    req = urllib.request.Request(
        endpoint,
        method="POST",
        headers={
            "X-Emby-Token": key,
            "Content-Type": "application/json",
        },
        data=b"",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = getattr(resp, "status", 200)
            if 200 <= code < 300:
                return True, f"Emby ライブラリスキャンを開始しました (HTTP {code})"
            return False, f"Emby API から予期しない応答: HTTP {code}"
    except urllib.error.HTTPError as exc:
        return False, f"Emby API エラー: HTTP {exc.code} {exc.reason}"
    except Exception as exc:
        return False, f"Emby 接続エラー: {exc}"


def send_ntfy_notification(
    ntfy_url: str,
    title: str,
    message: str,
    priority: str = "default",
    *,
    ntfy_token: str = "",
    ntfy_user: str = "",
    ntfy_password: str = "",
) -> tuple[bool, str]:
    url = ntfy_url.strip()
    if not url:
        return False, "ntfy URL が設定されていません"

    headers = {
        "Title": title.encode("ascii", errors="ignore").decode("ascii") or "Radiko Downloader",
        "Priority": priority,
        "Content-Type": "text/plain; charset=utf-8",
    }
    token = ntfy_token.strip()
    user = ntfy_user.strip()
    password = ntfy_password.strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif user and password:
        raw = f"{user}:{password}".encode("utf-8")
        headers["Authorization"] = f"Basic {base64.b64encode(raw).decode('ascii')}"

    req = urllib.request.Request(
        url,
        method="POST",
        data=message.encode("utf-8"),
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = getattr(resp, "status", 200)
            if 200 <= code < 300:
                return True, f"ntfy 通知を送信しました (HTTP {code})"
            return False, f"ntfy から予期しない応答: HTTP {code}"
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = exc.read().decode("utf-8", errors="replace").strip()
            if body:
                detail = f" - {body[:160]}"
        except Exception:
            pass
        hint = ""
        if exc.code in (401, 403):
            hint = "（ntfy のアクセストークンまたはユーザー名・パスワードを設定してください）"
        return False, f"ntfy 送信エラー: HTTP {exc.code} {exc.reason}{detail}{hint}"
    except Exception as exc:
        return False, f"ntfy 接続エラー: {exc}"


def run_download_batch(
    *,
    programs: list[dict[str, Any]],
    cfg: dict[str, Any],
    archive_path: Path,
    work_dir: Path,
    download_root: Path,
    logger: LogManager,
    stop_event: threading.Event,
    on_program_change: Any = None,
) -> dict[str, Any]:
    """指定番組リストを順番にチェック・ダウンロードする。"""
    summary: dict[str, Any] = {
        "checked": 0,
        "downloaded": 0,
        "skipped": 0,
        "errors": 0,
        "cancelled": False,
        "items": [],
    }

    if yt_dlp is None:
        logger.error("yt-dlp がインストールされていません")
        summary["errors"] = 1
        return summary

    radiko_email = str(cfg.get("radiko_email") or "").strip()
    radiko_password = str(cfg.get("radiko_password") or "").strip()
    has_premium = bool(radiko_email and radiko_password)

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    download_root.mkdir(parents=True, exist_ok=True)

    logger.info(f"=== チェック開始 ({len(programs)}番組) ===")

    for idx, prog in enumerate(programs):
        if stop_event.is_set():
            summary["cancelled"] = True
            logger.warn("停止リクエストを受信したため、チェックを中断しました")
            break

        url = str(prog.get("url") or "").strip()
        if not url:
            continue

        # 連続リクエストによる radiko 側の一時エラー (502 等) を軽減
        if idx > 0:
            if stop_event.wait(BATCH_COOLDOWN_SECONDS):
                summary["cancelled"] = True
                logger.warn("停止リクエストを受信したため、チェックを中断しました")
                break

        auto_folder = bool(prog.get("auto_folder", False))
        raw_folder = str(prog.get("folder") or "").strip()
        folder = raw_folder if raw_folder else ("" if auto_folder else "radiko")
        display_label = folder or url
        prog_override = str(prog.get("program_name") or "").strip()
        use_archive = bool(prog.get("use_archive", True))

        summary["checked"] += 1
        if on_program_change:
            on_program_change(display_label)

        logger.info(f"--- 確認中: {display_label} ({url}) ---")

        prefer_smartstream = False
        final_skipped = 0
        final_errors = 0
        is_season_url = "/r_seasons/" in url or "/r_program/" in url
        # use_archive=False でも放送回一覧ページのリトライ時に成功済み回をスキップするため一時アーカイブを使う
        temp_archive_path: Path | None = None
        if not use_archive and is_season_url:
            temp_archive_path = work_dir.parent / f".radiko_session_{idx}_{threading.get_ident()}.txt"
            temp_archive_path.parent.mkdir(parents=True, exist_ok=True)
            if temp_archive_path.exists():
                temp_archive_path.unlink(missing_ok=True)

        active_archive_path: Path | None = archive_path if use_archive else temp_archive_path

        try:
            for attempt in range(1, MAX_DOWNLOAD_ATTEMPTS + 1):
                if stop_event.is_set():
                    summary["cancelled"] = True
                    break

                if attempt > 1:
                    delay = RETRY_BACKOFF_SECONDS[min(attempt - 2, len(RETRY_BACKOFF_SECONDS) - 1)]
                    fallback_note = "（smartstream優先で再試行）" if prefer_smartstream else ""
                    logger.warn(
                        f"一時的なエラーを検出したため {delay} 秒後に再試行します "
                        f"({attempt}/{MAX_DOWNLOAD_ATTEMPTS}回目){fallback_note}: {display_label}"
                    )
                    if stop_event.wait(delay):
                        summary["cancelled"] = True
                        break

                if work_dir.exists():
                    shutil.rmtree(work_dir, ignore_errors=True)
                work_dir.mkdir(parents=True, exist_ok=True)

                yt_stats: dict[str, Any] = {
                    "skipped": 0,
                    "errors": 0,
                    "transient_error": False,
                    "dr_wowza_failed": False,
                }
                yt_logger = _YtDlpLogger(logger, has_premium=has_premium, stats=yt_stats)

                def _progress_hook(_d: dict[str, Any]) -> None:
                    if stop_event.is_set():
                        raise DownloadCancelled()

                fmt_selector = (
                    "bestaudio[format_id*=smartstream]/bestaudio/best"
                    if prefer_smartstream
                    else "bestaudio/best"
                )

                ydl_opts: dict[str, Any] = {
                    "format": fmt_selector,
                    "outtmpl": str(work_dir / "%(id)s.%(ext)s"),
                    "writeinfojson": True,
                    "writethumbnail": True,
                    "ignoreerrors": True,
                    "quiet": True,
                    "no_warnings": True,
                    "noprogress": True,
                    "retries": 5,
                    "fragment_retries": 5,
                    "file_access_retries": 3,
                    "extractor_retries": 3,
                    "sleep_interval_requests": 0.5,
                    "sleep_interval": 1,
                    "max_sleep_interval": 2,
                    "logger": yt_logger,
                    "progress_hooks": [_progress_hook],
                    "postprocessors": [
                        {
                            "key": "FFmpegMetadata",
                            "add_chapters": True,
                            "add_metadata": True,
                        },
                        {
                            "key": "EmbedThumbnail",
                            "already_have_thumbnail": True,
                        },
                    ],
                }
                if active_archive_path is not None:
                    ydl_opts["download_archive"] = str(active_archive_path)
                if has_premium:
                    ydl_opts["username"] = radiko_email
                    ydl_opts["password"] = radiko_password

                attempt_saved = 0
                attempt_exception = False
                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        ydl.download([url])

                    info_files = sorted(work_dir.glob("*.info.json"))
                    can_retry_now = (
                        attempt < MAX_DOWNLOAD_ATTEMPTS
                        and not stop_event.is_set()
                        and bool(yt_stats.get("transient_error") or yt_stats.get("errors", 0) > 0)
                    )
                    for info_file in info_files:
                        if stop_event.is_set():
                            summary["cancelled"] = True
                            break
                        item = finalize_and_move(
                            info_path=info_file,
                            target_folder=folder,
                            program_override=prog_override,
                            download_root=download_root,
                            logger=logger,
                            auto_folder=auto_folder,
                            use_archive=use_archive,
                            will_retry=can_retry_now,
                        )
                        if item:
                            attempt_saved += 1
                            summary["downloaded"] += 1
                            summary["items"].append(item)
                except DownloadCancelled:
                    summary["cancelled"] = True
                    logger.warn(f"停止リクエストにより「{display_label}」の処理を中断しました")
                    break
                except Exception as exc:
                    attempt_exception = True
                    yt_stats["errors"] = int(yt_stats.get("errors", 0)) + 1
                    if _is_transient_error(str(exc)):
                        yt_stats["transient_error"] = True
                    logger.error(f"{display_label} の処理中にエラー: {exc}")
                finally:
                    if work_dir.exists():
                        shutil.rmtree(work_dir, ignore_errors=True)

                if summary["cancelled"]:
                    break

                is_single_episode_url = not is_season_url
                should_retry = (
                    attempt < MAX_DOWNLOAD_ATTEMPTS
                    and not (is_single_episode_url and attempt_saved > 0)
                    and (bool(yt_stats.get("transient_error")) or (attempt_exception and attempt_saved == 0))
                )
                if should_retry:
                    if yt_stats.get("dr_wowza_failed"):
                        prefer_smartstream = True
                    continue

                final_skipped = int(yt_stats.get("skipped", 0))
                final_errors = int(yt_stats.get("errors", 0))
                break
        finally:
            if temp_archive_path and temp_archive_path.exists():
                temp_archive_path.unlink(missing_ok=True)

        summary["skipped"] += final_skipped
        summary["errors"] += final_errors

    if on_program_change:
        on_program_change(None)

    # ダウンロードが1件以上あった場合に Emby スキャン実行
    emby_url = str(cfg.get("emby_url") or "").strip()
    emby_api_key = str(cfg.get("emby_api_key") or "").strip()
    if summary["downloaded"] > 0 and emby_url and emby_api_key:
        ok, msg = trigger_emby_refresh(emby_url, emby_api_key)
        if ok:
            logger.ok(msg)
        else:
            logger.warn(msg)

    # ntfy 通知（新規保存またはエラーがあった場合）
    ntfy_url = str(cfg.get("ntfy_url") or "").strip()
    if ntfy_url and (summary["downloaded"] > 0 or summary["errors"] > 0):
        lines = [
            f"確認番組: {summary['checked']}件",
            f"新規保存: {summary['downloaded']}件",
        ]
        if summary["skipped"] > 0:
            lines.append(f"スキップ(Timefree30): {summary['skipped']}件")
        if summary["errors"] > 0:
            lines.append(f"エラー: {summary['errors']}件")
        if summary["items"]:
            lines.append("")
            for item in summary["items"][:10]:
                lines.append(f"- {item['folder']}: {item['filename']}")
        priority = "high" if summary["errors"] > 0 and summary["downloaded"] == 0 else "default"
        ok, msg = send_ntfy_notification(
            ntfy_url,
            "Radiko Downloader",
            "\n".join(lines),
            priority=priority,
            ntfy_token=str(cfg.get("ntfy_token") or ""),
            ntfy_user=str(cfg.get("ntfy_user") or ""),
            ntfy_password=str(cfg.get("ntfy_password") or ""),
        )
        if ok:
            logger.ok(msg)
        else:
            logger.warn(msg)

    logger.info(
        f"=== チェック完了 (保存: {summary['downloaded']}件 / スキップ: {summary['skipped']}件 / エラー: {summary['errors']}件) ==="
    )
    return summary


def probe_program_url(url: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """URLから番組メタデータ（タイトル・エピソード数等）を試行取得する。"""
    if yt_dlp is None:
        return {"ok": False, "error": "yt-dlp がインストールされていません"}

    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": True,
        "playlistend": 200,
    }
    email = str(cfg.get("radiko_email") or "").strip()
    password = str(cfg.get("radiko_password") or "").strip()
    if email and password:
        ydl_opts["username"] = email
        ydl_opts["password"] = password

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url.strip(), download=False)
        if not info:
            return {"ok": False, "error": "番組情報を取得できませんでした"}

        title = str(info.get("title") or info.get("playlist_title") or "").strip()
        series = str(info.get("series") or info.get("album") or title).strip()
        entries = info.get("entries")
        release_date = ""
        release_time = ""
        if isinstance(entries, list):
            episode_count = len([e for e in entries if e])
        else:
            episode_count = 1
            if (
                info.get("timestamp")
                or info.get("release_timestamp")
                or info.get("release_date")
                or info.get("upload_date")
                or info.get("id")
            ):
                parts = extract_jst_datetime_parts(info)
                release_date = parts["iso_date"]
                release_time = parts["time_colon"]
        suggested = sanitize_filename(series or title) if (series or title) else ""
        return {
            "ok": True,
            "title": title,
            "series": series,
            "release_date": release_date,
            "release_time": release_time,
            "episode_count": episode_count,
            "suggested_folder": suggested,
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def get_folder_stats(download_root: Path, folder_name: str) -> dict[str, Any]:
    safe_folder = sanitize_filename(folder_name)
    folder_path = download_root / safe_folder
    if not folder_path.exists() or not folder_path.is_dir():
        return {
            "sanitized_folder": safe_folder,
            "file_count": 0,
            "total_size_mb": 0.0,
            "latest_file": None,
            "latest_mtime": None,
        }

    files = [
        p
        for p in folder_path.iterdir()
        if p.is_file() and p.suffix.lower() in {".m4a", ".aac", ".mp4", ".mp3"} and not p.name.startswith(".")
    ]
    if not files:
        return {
            "sanitized_folder": safe_folder,
            "file_count": 0,
            "total_size_mb": 0.0,
            "latest_file": None,
            "latest_mtime": None,
        }

    total_bytes = sum(p.stat().st_size for p in files)
    latest = max(files, key=lambda p: p.stat().st_mtime)
    latest_dt = datetime.fromtimestamp(latest.stat().st_mtime, tz=JST).strftime("%Y-%m-%d %H:%M")
    return {
        "sanitized_folder": safe_folder,
        "file_count": len(files),
        "total_size_mb": round(total_bytes / (1024 * 1024), 1),
        "latest_file": latest.name,
        "latest_mtime": latest_dt,
    }


def list_downloaded_files(download_root: Path, folder_filter: str = "") -> dict[str, Any]:
    if not download_root.exists():
        return {"folders": [], "files": [], "total_files": 0, "total_size_mb": 0.0}

    folders = sorted([p.name for p in download_root.iterdir() if p.is_dir() and not p.name.startswith(".")])
    target_folders = [f for f in folders if not folder_filter or f == folder_filter]

    items: list[dict[str, Any]] = []
    total_bytes = 0
    for f_name in target_folders:
        f_path = download_root / f_name
        for p in f_path.iterdir():
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.suffix.lower() not in {".m4a", ".aac", ".mp4", ".mp3"}:
                continue
            st = p.stat()
            total_bytes += st.st_size
            items.append(
                {
                    "folder": f_name,
                    "filename": p.name,
                    "size_mb": round(st.st_size / (1024 * 1024), 2),
                    "mtime": datetime.fromtimestamp(st.st_mtime, tz=JST).strftime("%Y-%m-%d %H:%M"),
                    "mtime_ts": st.st_mtime,
                }
            )

    items.sort(key=lambda x: x["mtime_ts"], reverse=True)
    for item in items:
        item.pop("mtime_ts", None)

    return {
        "folders": folders,
        "files": items,
        "total_files": len(items),
        "total_size_mb": round(total_bytes / (1024 * 1024), 1),
    }


def get_runtime_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for pkg in ("yt-dlp", "yt-dlp-rajiko", "mutagen", "fastapi", "uvicorn"):
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = "未インストール"

    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        try:
            out = subprocess.run(
                [ffmpeg_path, "-version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            first_line = (out.stdout or "").splitlines()[0] if out.stdout else "利用可能"
            versions["ffmpeg"] = first_line.split(" Copyright")[0].strip()
        except Exception:
            versions["ffmpeg"] = "利用可能"
    else:
        versions["ffmpeg"] = "未インストール"

    return versions
