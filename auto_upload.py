"""Automated Scrollx video uploader: Google Sheets -> Google Drive -> YouTube (+ optional Facebook)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any

from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
import requests

DEFAULT_SPREADSHEET_ID = "1IGxU7o4IaRGvYF1LbRRHMmw8jwJOuaIKM6HyHIX9ogM"
DEFAULT_SHEET_NAME = "Schedule"
DEFAULT_DRIVE_FOLDER_ID = "1RsbZSMVUSngPpcBerXQZiYnBud6yG-IT"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
IST_TZ = timezone(timedelta(hours=5, minutes=30))
DEFAULT_SCHEDULE_GRACE_MINUTES = 45

CHUNK_SIZE_BYTES = 8 * 1024 * 1024  # 8 MB (must be a multiple of 256 KB for Google resumable uploads)
MAX_RETRIES = 4
HTTP_TIMEOUT_SECONDS = 120

VALID_PRIVACY_STATUSES = {"public", "unlisted", "private"}
MAX_YOUTUBE_TITLE_LEN = 100
MAX_YOUTUBE_DESCRIPTION_LEN = 5000
MAX_YOUTUBE_TAGS_CHARS = 480

REQUIRED_HEADERS = (
    "Drive_File_Name",
    "YouTube_Title",
    "YouTube_Description",
    "Status",
    "YouTube_Status",
)

TRANSIENT_HTTP_STATUSES = {500, 502, 503, 504}


@dataclass(frozen=True)
class UploadConfig:
    """Runtime configuration loaded from environment variables."""

    client_id: str
    client_secret: str
    refresh_token: str
    spreadsheet_id: str = DEFAULT_SPREADSHEET_ID
    sheet_name: str = DEFAULT_SHEET_NAME
    drive_folder_id: str = DEFAULT_DRIVE_FOLDER_ID
    youtube_privacy_status: str = "public"
    youtube_category_id: str = "27"
    youtube_default_language: str = "ml"
    fb_page_id: str = ""
    fb_page_access_token: str = ""
    fb_graph_api_version: str = "v21.0"
    fb_fail_workflow: bool = False
    respect_schedule_iso: bool = False
    schedule_grace_minutes: int = DEFAULT_SCHEDULE_GRACE_MINUTES
    dry_run: bool = False


def configure_utf8_console() -> None:
    """Ensure stdout/stderr support UTF-8 (Malayalam titles/logs) on Windows and CI."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _env_or_default(name: str, default: str) -> str:
    value = os.getenv(name, "").strip()
    return value if value else default


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def load_config() -> UploadConfig:
    """Load and validate configuration from environment / .env file."""
    load_dotenv()

    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("GOOGLE_REFRESH_TOKEN", "").strip()

    missing = [
        name
        for name, val in (
            ("GOOGLE_CLIENT_ID", client_id),
            ("GOOGLE_CLIENT_SECRET", client_secret),
            ("GOOGLE_REFRESH_TOKEN", refresh_token),
        )
        if not val
    ]
    if missing:
        raise RuntimeError(
            f"Missing required Google OAuth environment variable(s): {', '.join(missing)}"
        )

    privacy_status = _env_or_default("YOUTUBE_PRIVACY_STATUS", "public").lower()
    if privacy_status not in VALID_PRIVACY_STATUSES:
        raise ValueError(
            f"Invalid YOUTUBE_PRIVACY_STATUS={privacy_status!r}. "
            f"Expected one of: {sorted(VALID_PRIVACY_STATUSES)}"
        )

    return UploadConfig(
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
        spreadsheet_id=_env_or_default("SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID),
        sheet_name=_env_or_default("SHEET_TAB_NAME", DEFAULT_SHEET_NAME),
        drive_folder_id=_env_or_default("DRIVE_FOLDER_ID", DEFAULT_DRIVE_FOLDER_ID),
        youtube_privacy_status=privacy_status,
        youtube_category_id=_env_or_default("YOUTUBE_CATEGORY_ID", "27"),
        youtube_default_language=_env_or_default("YOUTUBE_DEFAULT_LANGUAGE", "ml"),
        fb_page_id=os.getenv("FB_PAGE_ID", "").strip(),
        fb_page_access_token=os.getenv("FB_PAGE_ACCESS_TOKEN", "").strip(),
        fb_graph_api_version=_env_or_default("FB_GRAPH_API_VERSION", "v21.0"),
        fb_fail_workflow=_parse_bool(os.getenv("FB_FAIL_WORKFLOW", "false")),
        respect_schedule_iso=_parse_bool(os.getenv("RESPECT_SCHEDULE_ISO", "false")),
        schedule_grace_minutes=int(
            _env_or_default("SCHEDULE_GRACE_MINUTES", str(DEFAULT_SCHEDULE_GRACE_MINUTES))
        ),
        dry_run=_parse_bool(os.getenv("DRY_RUN", "false")),
    )


def col_index_to_a1(index: int) -> str:
    """Convert a 0-based column index to an A1 column label (0 -> A, 26 -> AA)."""
    if index < 0:
        raise ValueError(f"Column index must be non-negative, got {index}")
    letters: list[str] = []
    current = index
    while True:
        current, remainder = divmod(current, 26)
        letters.append(chr(ord("A") + remainder))
        if current == 0:
            break
        current -= 1
    return "".join(reversed(letters))


def escape_drive_query(value: str) -> str:
    """Escape backslashes and single quotes for Google Drive search queries."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def truncate_text(text: str, limit: int) -> str:
    """Trim whitespace and truncate text to YouTube's character limit."""
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 3)].rstrip() + "..."


def parse_tags(hashtags_raw: str) -> list[str]:
    """Convert space-separated hashtags into deduplicated YouTube tags within API limits."""
    tags: list[str] = []
    seen: set[str] = set()
    total_chars = 0

    for token in re.split(r"[\s,]+", hashtags_raw.strip()):
        tag = token.lstrip("#").strip()
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        # YouTube counts comma separators and quotes multi-word tags when measuring the 500-char limit.
        added_cost = len(tag) + (2 if " " in tag else 0) + (1 if tags else 0)
        if total_chars + added_cost > MAX_YOUTUBE_TAGS_CHARS:
            break
        seen.add(key)
        tags.append(tag)
        total_chars += added_cost

    return tags


def build_google_credentials(config: UploadConfig) -> Credentials:
    """Build OAuth2 credentials and refresh an access token immediately."""
    creds = Credentials(
        token=None,
        refresh_token=config.refresh_token,
        token_uri=GOOGLE_TOKEN_URI,
        client_id=config.client_id,
        client_secret=config.client_secret,
    )
    creds.refresh(Request())
    return creds


def build_google_services(creds: Credentials) -> tuple[Any, Any, Any]:
    """Create Google Sheets, Drive, and YouTube API v3 service clients."""
    from googleapiclient.discovery import build

    sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
    return sheets, drive, youtube


def _quote_sheet_name(sheet_name: str) -> str:
    escaped = sheet_name.replace("'", "''")
    return f"'{escaped}'"


def parse_schedule_iso(raw_value: str) -> datetime | None:
    """Parse Schedule_ISO string into a timezone-aware datetime (defaulting naive values to IST)."""
    text = raw_value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST_TZ)
    return dt


def is_row_due(
    row_dict: dict[str, str],
    now: datetime,
    grace_minutes: int = DEFAULT_SCHEDULE_GRACE_MINUTES,
) -> tuple[bool, datetime | None]:
    """Return (is_due, parsed_schedule_dt) for a Schedule row."""
    raw_iso = row_dict.get("Schedule_ISO", "").strip()
    if not raw_iso:
        return True, None
    try:
        scheduled_dt = parse_schedule_iso(raw_iso)
    except ValueError:
        print(f"Warning: invalid Schedule_ISO={raw_iso!r}; treating row as due.")
        return True, None
    assert scheduled_dt is not None
    return scheduled_dt <= (now + timedelta(minutes=grace_minutes)), scheduled_dt


def find_first_ready_row(
    sheets_service: Any,
    spreadsheet_id: str,
    sheet_name: str,
    respect_schedule: bool = False,
    now: datetime | None = None,
    grace_minutes: int = DEFAULT_SCHEDULE_GRACE_MINUTES,
) -> tuple[int, dict[str, int], dict[str, str]] | None:
    """Return (1-based row_number, header_index, row_dict) for the first uploadable Ready row."""
    response = (
        sheets_service.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=_quote_sheet_name(sheet_name))
        .execute()
    )
    values: list[list[str]] = response.get("values", [])
    if not values:
        return None

    headers = [cell.strip() for cell in values[0]]
    header_index = {name: idx for idx, name in enumerate(headers) if name}

    missing_headers = [h for h in REQUIRED_HEADERS if h not in header_index]
    if missing_headers:
        raise KeyError(
            f"Sheet tab {sheet_name!r} is missing required column(s): {', '.join(missing_headers)}"
        )

    current_now = now or datetime.now(IST_TZ)
    earliest_future: datetime | None = None

    for row_number, raw_row in enumerate(values[1:], start=2):
        if not any(str(cell).strip() for cell in raw_row):
            continue
        row_dict = {
            header: str(raw_row[idx]).strip() if idx < len(raw_row) else ""
            for header, idx in header_index.items()
        }
        if row_dict.get("Status", "").lower() != "ready":
            continue
        if not respect_schedule:
            return row_number, header_index, row_dict

        due, scheduled_dt = is_row_due(row_dict, current_now, grace_minutes)
        if due:
            return row_number, header_index, row_dict
        if scheduled_dt is not None and (
            earliest_future is None or scheduled_dt < earliest_future
        ):
            earliest_future = scheduled_dt

    if respect_schedule and earliest_future is not None:
        print(
            "Ready row(s) exist, but none are due yet "
            f"(earliest Schedule_ISO: {earliest_future.isoformat()})."
        )

    return None


def find_drive_file(drive_service: Any, folder_id: str, file_name: str) -> dict[str, Any]:
    """Find the target MP4 file by exact name inside the specified Drive folder."""
    clean_name = file_name.strip()
    if not clean_name:
        raise ValueError("Drive_File_Name is empty in the Ready row.")

    query = (
        f"'{escape_drive_query(folder_id)}' in parents "
        f"and name = '{escape_drive_query(clean_name)}' "
        "and trashed = false"
    )
    result = (
        drive_service.files()
        .list(
            q=query,
            spaces="drive",
            fields="files(id, name, mimeType, size)",
            orderBy="modifiedTime desc",
            pageSize=5,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        .execute()
    )
    files = result.get("files", [])
    if not files:
        raise FileNotFoundError(
            f"File {clean_name!r} was not found in Google Drive folder {folder_id!r}."
        )
    if len(files) > 1:
        print(
            f"Warning: found {len(files)} files named {clean_name!r} in folder; "
            f"using most recently modified ({files[0]['id']})."
        )
    return files[0]


def download_drive_file(drive_service: Any, file_id: str, destination: Path) -> Path:
    """Stream a file from Google Drive to local disk and verify non-empty content."""
    from googleapiclient.http import MediaIoBaseDownload

    request = drive_service.files().get_media(fileId=file_id, supportsAllDrives=True)
    with io.FileIO(destination, mode="wb") as file_handle:
        downloader = MediaIoBaseDownload(
            file_handle, request, chunksize=CHUNK_SIZE_BYTES
        )
        done = False
        last_percent = -1
        while not done:
            status, done = downloader.next_chunk()
            if status:
                percent = int(status.progress() * 100)
                if percent >= last_percent + 20 or done:
                    print(f"  Drive download progress: {percent}%")
                    last_percent = percent

    if not destination.exists() or destination.stat().st_size == 0:
        raise RuntimeError(f"Downloaded file {destination} is missing or empty.")
    return destination


def _is_retryable_google_error(exc: Exception) -> bool:
    from googleapiclient.errors import HttpError

    if isinstance(exc, HttpError):
        status = getattr(exc.resp, "status", None)
        return status in TRANSIENT_HTTP_STATUSES
    return isinstance(exc, (OSError, TimeoutError))


def upload_to_youtube(
    youtube_service: Any,
    video_path: Path,
    row: dict[str, str],
    config: UploadConfig,
) -> str:
    """Upload an MP4 file to YouTube using Data API v3 resumable upload."""
    from googleapiclient.http import MediaFileUpload

    title = truncate_text(row["YouTube_Title"], MAX_YOUTUBE_TITLE_LEN)
    if not title:
        raise ValueError("YouTube_Title is empty in the Ready row.")

    description = truncate_text(
        row.get("YouTube_Description") or row.get("Caption_Under_100_Words", ""),
        MAX_YOUTUBE_DESCRIPTION_LEN,
    )
    tags = parse_tags(row.get("Hashtags_Lowercase", ""))

    snippet: dict[str, Any] = {
        "title": title,
        "description": description,
        "categoryId": config.youtube_category_id,
    }
    if tags:
        snippet["tags"] = tags
    if config.youtube_default_language:
        snippet["defaultLanguage"] = config.youtube_default_language

    body = {
        "snippet": snippet,
        "status": {
            "privacyStatus": config.youtube_privacy_status,
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(
        str(video_path),
        chunksize=CHUNK_SIZE_BYTES,
        resumable=True,
        mimetype="video/mp4",
    )
    request = youtube_service.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )

    response: dict[str, Any] | None = None
    attempt = 0
    last_percent = -1

    while response is None:
        try:
            status, response = request.next_chunk()
            attempt = 0
            if status:
                percent = int(status.progress() * 100)
                if percent >= last_percent + 20:
                    print(f"  YouTube upload progress: {percent}%")
                    last_percent = percent
        except Exception as exc:
            if not _is_retryable_google_error(exc) or attempt >= MAX_RETRIES:
                raise
            attempt += 1
            delay = 2**attempt
            print(f"  Transient YouTube upload error ({exc}); retrying in {delay}s...")
            time.sleep(delay)

    video_id = response.get("id", "")
    if not video_id:
        raise RuntimeError(f"YouTube upload succeeded without returning a video id: {response}")
    return video_id


def resolve_fb_caption(row: dict[str, str]) -> str:
    """Pick the best available caption for Facebook Page video upload."""
    full_caption = row.get("FB_IG_Caption_Full", "").strip()
    if full_caption:
        return full_caption

    short_caption = row.get("Caption_Under_100_Words", "").strip()
    hashtags = row.get("Hashtags_Lowercase", "").strip()
    if short_caption and hashtags:
        return f"{short_caption}\n\n{hashtags}"
    if short_caption:
        return short_caption

    return row.get("YouTube_Description", "").strip()


def _raise_for_fb_response(resp: requests.Response) -> dict[str, Any]:
    try:
        payload = resp.json()
    except ValueError:
        resp.raise_for_status()
        raise RuntimeError(f"Unexpected non-JSON Facebook response: {resp.text[:300]}")

    if not resp.ok or "error" in payload:
        err = payload.get("error", {})
        message = err.get("message") or resp.text[:300]
        code = err.get("code", resp.status_code)
        raise RuntimeError(f"Facebook Graph API error (code={code}): {message}")
    return payload


def upload_to_facebook_page(
    video_path: Path,
    title: str,
    description: str,
    config: UploadConfig,
) -> str:
    """Upload an MP4 to a Facebook Page via the 3-phase Graph Video API."""
    endpoint = (
        f"https://graph-video.facebook.com/"
        f"{config.fb_graph_api_version}/{config.fb_page_id}/videos"
    )
    file_size = video_path.stat().st_size

    start_resp = requests.post(
        endpoint,
        data={
            "upload_phase": "start",
            "file_size": str(file_size),
            "access_token": config.fb_page_access_token,
        },
        timeout=HTTP_TIMEOUT_SECONDS,
    )
    start_data = _raise_for_fb_response(start_resp)

    upload_session_id = start_data["upload_session_id"]
    video_id = str(start_data.get("video_id", ""))
    start_offset = int(start_data["start_offset"])
    end_offset = int(start_data["end_offset"])

    with open(video_path, "rb") as video_file:
        while start_offset < end_offset:
            video_file.seek(start_offset)
            chunk = video_file.read(end_offset - start_offset)
            transfer_resp = requests.post(
                endpoint,
                data={
                    "upload_phase": "transfer",
                    "upload_session_id": upload_session_id,
                    "start_offset": str(start_offset),
                    "access_token": config.fb_page_access_token,
                },
                files={
                    "video_file_chunk": (video_path.name, chunk, "video/mp4"),
                },
                timeout=HTTP_TIMEOUT_SECONDS,
            )
            transfer_data = _raise_for_fb_response(transfer_resp)
            start_offset = int(transfer_data["start_offset"])
            end_offset = int(transfer_data["end_offset"])

    finish_resp = requests.post(
        endpoint,
        data={
            "upload_phase": "finish",
            "upload_session_id": upload_session_id,
            "title": title,
            "description": description,
            "access_token": config.fb_page_access_token,
        },
        timeout=HTTP_TIMEOUT_SECONDS,
    )
    finish_data = _raise_for_fb_response(finish_resp)
    if not finish_data.get("success", False):
        raise RuntimeError(f"Facebook finish upload did not succeed: {finish_data}")

    return video_id or upload_session_id


def update_sheet_statuses(
    sheets_service: Any,
    spreadsheet_id: str,
    sheet_name: str,
    row_number: int,
    header_index: dict[str, int],
    updates: dict[str, str],
) -> None:
    """Update one or more status cells on the target row in a single batch call."""
    quoted_sheet = _quote_sheet_name(sheet_name)
    value_ranges = []
    for col_name, new_value in updates.items():
        if col_name not in header_index:
            continue
        col_letter = col_index_to_a1(header_index[col_name])
        value_ranges.append(
            {
                "range": f"{quoted_sheet}!{col_letter}{row_number}",
                "values": [[new_value]],
            }
        )

    if not value_ranges:
        return

    (
        sheets_service.spreadsheets()
        .values()
        .batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"valueInputOption": "USER_ENTERED", "data": value_ranges},
        )
        .execute()
    )


def _facebook_enabled(config: UploadConfig) -> bool:
    return bool(config.fb_page_id and config.fb_page_access_token)


def run_pipeline(config: UploadConfig | None = None) -> int:
    """Execute one end-to-end auto-upload cycle."""
    cfg = config or load_config()
    print(f"Checking Google Sheet {cfg.spreadsheet_id} (tab: {cfg.sheet_name})...")

    creds = build_google_credentials(cfg)
    sheets_service, drive_service, youtube_service = build_google_services(creds)

    ready = find_first_ready_row(
        sheets_service,
        cfg.spreadsheet_id,
        cfg.sheet_name,
        respect_schedule=cfg.respect_schedule_iso,
        grace_minutes=cfg.schedule_grace_minutes,
    )
    if ready is None:
        print("No uploadable Ready rows found. Nothing to upload.")
        return 0

    row_number, header_index, row = ready
    video_label = row.get("Video_ID") or f"row {row_number}"
    drive_file_name = row["Drive_File_Name"]
    print(
        f"Found Ready row #{row_number} (Video_ID={video_label}): "
        f"{drive_file_name} | Title: {row.get('YouTube_Title', '')}"
    )

    drive_file = find_drive_file(drive_service, cfg.drive_folder_id, drive_file_name)
    file_id = drive_file["id"]
    size_mb = int(drive_file.get("size", 0)) / (1024 * 1024)
    print(f"Matched Drive file: {drive_file['name']} (id={file_id}, {size_mb:.1f} MB)")

    fb_active = _facebook_enabled(cfg) and row.get("Facebook_Status", "").lower() != "posted"
    yt_already_posted = row.get("YouTube_Status", "").lower() == "posted"

    if cfg.dry_run:
        print(
            f"[DRY_RUN] Would download id={file_id}, "
            f"{'skip YouTube (already Posted)' if yt_already_posted else f'upload to YouTube ({cfg.youtube_privacy_status})'}, "
            f"{'upload to Facebook Page' if fb_active else 'skip Facebook'}, "
            f"and update Status/YouTube_Status to Posted on row #{row_number}."
        )
        return 0

    if yt_already_posted and not fb_active:
        print("YouTube_Status is already Posted and no Facebook upload is needed.")
        update_sheet_statuses(
            sheets_service,
            cfg.spreadsheet_id,
            cfg.sheet_name,
            row_number,
            header_index,
            {"Status": "Posted"},
        )
        print(f"Updated row #{row_number}: Status=Posted")
        return 0

    with tempfile.TemporaryDirectory(prefix="scrollx_upload_") as tmp_dir:
        local_video_path = Path(tmp_dir) / Path(drive_file_name).name
        print(f"Downloading {drive_file_name} to temporary path...")
        download_drive_file(drive_service, file_id, local_video_path)

        if yt_already_posted:
            print("YouTube_Status is already Posted; skipping YouTube upload.")
        else:
            print(f"Uploading to YouTube (privacy={cfg.youtube_privacy_status})...")
            yt_video_id = upload_to_youtube(
                youtube_service, local_video_path, row, cfg
            )
            print(f"YouTube upload complete! URL: https://youtu.be/{yt_video_id}")
            update_sheet_statuses(
                sheets_service,
                cfg.spreadsheet_id,
                cfg.sheet_name,
                row_number,
                header_index,
                {"Status": "Posted", "YouTube_Status": "Posted"},
            )
            print(f"Updated row #{row_number}: Status=Posted, YouTube_Status=Posted")

        if fb_active:
            try:
                print(f"Uploading to Facebook Page {cfg.fb_page_id}...")
                fb_video_id = upload_to_facebook_page(
                    local_video_path,
                    truncate_text(row["YouTube_Title"], MAX_YOUTUBE_TITLE_LEN),
                    resolve_fb_caption(row),
                    cfg,
                )
                print(f"Facebook upload complete! Video ID: {fb_video_id}")
                update_sheet_statuses(
                    sheets_service,
                    cfg.spreadsheet_id,
                    cfg.sheet_name,
                    row_number,
                    header_index,
                    {"Status": "Posted", "Facebook_Status": "Posted"},
                )
                print(f"Updated row #{row_number}: Facebook_Status=Posted")
            except Exception as exc:
                print(f"Facebook upload failed: {exc}", file=sys.stderr)
                if cfg.fb_fail_workflow:
                    return 1
        elif _facebook_enabled(cfg):
            print("Facebook_Status is already Posted; skipping Facebook upload.")
        else:
            print("Facebook secrets not configured; skipped optional Facebook upload.")

    return 0


def main() -> int:
    configure_utf8_console()
    try:
        return run_pipeline()
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
