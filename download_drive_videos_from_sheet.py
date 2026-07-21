"""Download Google Drive videos referenced by rows in a Google Sheet."""

from __future__ import annotations

import argparse
import csv
import logging
import mimetypes
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload


LOGGER = logging.getLogger("drive_video_downloader")
PROJECT_DIRECTORY = Path(__file__).resolve().parent

load_dotenv(PROJECT_DIRECTORY / ".env")

SCOPES = (
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
)
DEFAULT_SPREADSHEET = os.getenv("GOOGLE_SPREADSHEET_URL", "")
DEFAULT_RANGE = "'Form Responses 1'!A:ZZ"
DEFAULT_OUTPUT_DIRECTORY = Path.home() / "Downloads" / "Downloaded_Videos"


def project_path_from_env(variable: str, default: str) -> Path:
    configured_path = Path(os.getenv(variable, default)).expanduser()
    if configured_path.is_absolute():
        return configured_path
    return PROJECT_DIRECTORY / configured_path


DEFAULT_CREDENTIALS_PATH = project_path_from_env(
    "GOOGLE_CREDENTIALS_FILE",
    "credentials.json",
)
DEFAULT_TOKEN_PATH = project_path_from_env("GOOGLE_TOKEN_FILE", "token.json")
DEFAULT_REPORT_PATH = PROJECT_DIRECTORY / "download_report.csv"

DOWNLOAD_CHUNK_SIZE = 8 * 1024 * 1024
REPORT_FIELDS = (
    "sheet_row",
    "timestamp",
    "staff_id",
    "name",
    "drive_file_id",
    "output_file",
    "status",
    "message",
)
TIMESTAMP_FORMATS = (
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%Y-%m-%d %H:%M:%S",
)
VIDEO_COLUMN_NAMES = (
    "video uploader",
    "video upload",
    "video",
    "video link",
    "drive link",
)

DRIVE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{15,}$")
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


class ConfigurationError(RuntimeError):
    """Raised when local configuration or sheet structure is invalid."""


class DownloadStatus(str, Enum):
    DOWNLOADED = "downloaded"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True)
class AppConfig:
    spreadsheet: str
    sheet_range: str
    output_directory: Path
    credentials_path: Path
    token_path: Path
    report_path: Path
    limit: int = 0


@dataclass(frozen=True)
class ColumnLayout:
    timestamp: int | None
    staff_id: int | None
    name: int | None
    video: int

    @classmethod
    def from_headers(cls, headers: Sequence[str]) -> ColumnLayout:
        video = find_column(headers, VIDEO_COLUMN_NAMES)
        if video is None:
            found = ", ".join(headers) or "(none)"
            raise ConfigurationError(
                "Video column not found. Expected a header such as "
                f"'Video uploader' or 'Video link'. Found: {found}"
            )
        return cls(
            timestamp=find_column(headers, ("timestamp",)),
            staff_id=find_column(headers, ("staff id", "staff_id", "staffid")),
            name=find_column(headers, ("name", "staff name", "employee name")),
            video=video,
        )


@dataclass(frozen=True)
class VideoRow:
    sheet_row: int
    timestamp: str
    staff_id: str
    name: str
    drive_link: str

    @classmethod
    def from_values(
        cls,
        sheet_row: int,
        values: Sequence[str],
        columns: ColumnLayout,
    ) -> VideoRow:
        staff_id = get_cell(values, columns.staff_id)
        name = get_cell(values, columns.name)

        # Google Form responses occasionally contain these two values reversed.
        if not looks_like_staff_id(staff_id) and looks_like_staff_id(name):
            staff_id, name = name, staff_id

        return cls(
            sheet_row=sheet_row,
            timestamp=get_cell(values, columns.timestamp),
            staff_id=staff_id,
            name=name,
            drive_link=get_cell(values, columns.video),
        )


@dataclass
class ReportEntry:
    sheet_row: int
    timestamp: str
    staff_id: str
    name: str
    drive_file_id: str = ""
    output_file: str = ""
    status: str = ""
    message: str = ""

    @classmethod
    def from_video_row(cls, row: VideoRow, file_id: str = "") -> ReportEntry:
        return cls(
            sheet_row=row.sheet_row,
            timestamp=row.timestamp,
            staff_id=row.staff_id,
            name=row.name,
            drive_file_id=file_id,
        )

    def finish(self, status: DownloadStatus, message: str) -> ReportEntry:
        self.status = status.value
        self.message = message
        return self


@dataclass
class RunSummary:
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0

    def record(self, status: DownloadStatus) -> None:
        if status is DownloadStatus.DOWNLOADED:
            self.downloaded += 1
        elif status is DownloadStatus.SKIPPED:
            self.skipped += 1
        else:
            self.failed += 1


def extract_spreadsheet_id(value: str) -> str:
    """Return a spreadsheet ID from a Sheets URL or bare ID."""
    candidate = value.strip()
    if not candidate:
        raise ConfigurationError(
            "No spreadsheet configured. Set GOOGLE_SPREADSHEET_URL in .env or use --sheet."
        )
    match = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", candidate)
    if match:
        return match.group(1)
    if DRIVE_ID_PATTERN.fullmatch(candidate):
        return candidate
    raise ConfigurationError("Could not find a Google spreadsheet ID in --sheet.")


def extract_drive_file_id(value: str) -> str | None:
    """Return a file ID from a common Google Drive URL or bare ID."""
    candidate = (value or "").strip()
    if not candidate:
        return None
    if DRIVE_ID_PATTERN.fullmatch(candidate):
        return candidate

    parsed = urlparse(candidate)
    query_id = parse_qs(parsed.query).get("id", [None])[0]
    if query_id and DRIVE_ID_PATTERN.fullmatch(query_id):
        return query_id

    for pattern in (r"/file/d/([A-Za-z0-9_-]+)", r"/d/([A-Za-z0-9_-]+)"):
        match = re.search(pattern, parsed.path)
        if match:
            return match.group(1)
    return None


def normalize_header(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().casefold())


def find_column(headers: Sequence[str], aliases: Iterable[str]) -> int | None:
    indexed_headers = {normalize_header(header): index for index, header in enumerate(headers)}
    return next((indexed_headers[alias] for alias in aliases if alias in indexed_headers), None)


def get_cell(row: Sequence[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return str(row[index]).strip()


def looks_like_staff_id(value: str) -> bool:
    compact = re.sub(r"[\s_-]", "", (value or "").strip())
    return bool(re.fullmatch(r"[A-Za-z]{0,4}\d{3,}", compact))


def safe_component(value: str, fallback: str, limit: int = 60) -> str:
    """Make one filename component safe on Windows and POSIX systems."""
    component = INVALID_FILENAME_CHARS.sub("_", (value or "").strip())
    component = re.sub(r"\s+", "_", component).strip(" ._")
    component = (component or fallback)[:limit].rstrip(" .")
    if component.upper() in WINDOWS_RESERVED_NAMES:
        component = f"_{component}"
    return component


def timestamp_component(value: str) -> str:
    raw_value = (value or "").strip()
    for date_format in TIMESTAMP_FORMATS:
        try:
            parsed = datetime.strptime(raw_value, date_format)
        except ValueError:
            continue
        return parsed.strftime("%Y-%m-%d_%H-%M-%S")
    return safe_component(raw_value, "no_timestamp", limit=30)


def choose_extension(drive_name: str, mime_type: str) -> str:
    suffix = Path(drive_name).suffix
    if suffix and len(suffix) <= 12 and re.fullmatch(r"\.[A-Za-z0-9]+", suffix):
        return suffix.lower()
    return mimetypes.guess_extension(mime_type or "") or ".mp4"


def build_filename(row: VideoRow, file_id: str, metadata: Mapping[str, Any]) -> str:
    stem = "_".join(
        (
            safe_component(row.staff_id, "no_staff_id", limit=40),
            safe_component(row.name, "no_name", limit=60),
            timestamp_component(row.timestamp),
            file_id[-8:],
        )
    )
    extension = choose_extension(
        str(metadata.get("name", "")),
        str(metadata.get("mimeType", "")),
    )
    return f"{stem}{extension}"


def save_credentials(credentials: Credentials, token_path: Path) -> None:
    token_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = token_path.with_suffix(token_path.suffix + ".tmp")
    temporary_path.write_text(credentials.to_json(), encoding="utf-8")
    temporary_path.replace(token_path)


def load_credentials(credentials_path: Path, token_path: Path) -> Credentials:
    credentials: Credentials | None = None
    if token_path.exists():
        try:
            credentials = Credentials.from_authorized_user_file(str(token_path), SCOPES)
        except ValueError as error:
            raise ConfigurationError(
                f"Invalid OAuth token file: {token_path}. Delete it and sign in again."
            ) from error

    if credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
    elif not credentials or not credentials.valid:
        if not credentials_path.is_file():
            raise ConfigurationError(
                f"OAuth credentials not found: {credentials_path}. Download a Desktop app "
                "OAuth client and save it as credentials.json."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
        credentials = flow.run_local_server(port=0)

    save_credentials(credentials, token_path)
    return credentials


def remote_size(metadata: Mapping[str, Any]) -> int | None:
    value = metadata.get("size")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def is_complete_download(destination: Path, expected_size: int | None) -> bool:
    if not destination.is_file():
        return False
    local_size = destination.stat().st_size
    if expected_size is None:
        return local_size > 0
    return local_size == expected_size


def download_file(
    drive: Any,
    file_id: str,
    destination: Path,
    expected_size: int | None,
) -> None:
    """Download to a temporary file, validate it, then atomically rename it."""
    temporary_path = destination.with_suffix(destination.suffix + ".part")
    temporary_path.unlink(missing_ok=True)
    completed = False

    try:
        request = drive.files().get_media(fileId=file_id)
        with temporary_path.open("wb") as output:
            downloader = MediaIoBaseDownload(
                output,
                request,
                chunksize=DOWNLOAD_CHUNK_SIZE,
            )
            done = False
            previous_percent = -1
            while not done:
                progress, done = downloader.next_chunk()
                if progress is None:
                    continue
                percent = int(progress.progress() * 100)
                if percent != previous_percent:
                    print(f"    {percent:3d}%", end="\r", flush=True)
                    previous_percent = percent

        downloaded_size = temporary_path.stat().st_size
        if expected_size is not None and downloaded_size != expected_size:
            raise OSError(
                f"Incomplete download: expected {expected_size} bytes, got {downloaded_size}"
            )
        temporary_path.replace(destination)
        completed = True
        print("    100%")
    finally:
        if not completed:
            temporary_path.unlink(missing_ok=True)


class VideoDownloader:
    """Processes sheet rows using an authenticated Drive client."""

    METADATA_FIELDS = "id,name,mimeType,size,capabilities(canDownload)"

    def __init__(self, drive: Any, output_directory: Path) -> None:
        self.drive = drive
        self.output_directory = output_directory

    def process(self, row: VideoRow) -> tuple[ReportEntry, DownloadStatus]:
        file_id = extract_drive_file_id(row.drive_link)
        entry = ReportEntry.from_video_row(row, file_id or "")
        if not file_id:
            LOGGER.error("[%d] Invalid or empty Drive link", row.sheet_row)
            return (
                entry.finish(DownloadStatus.FAILED, "No valid Google Drive file ID found"),
                DownloadStatus.FAILED,
            )

        try:
            metadata = (
                self.drive.files()
                .get(fileId=file_id, fields=self.METADATA_FIELDS)
                .execute()
            )
            if not metadata.get("capabilities", {}).get("canDownload", True):
                raise PermissionError("The file owner has disabled downloading")

            filename = build_filename(row, file_id, metadata)
            destination = self.output_directory / filename
            entry.output_file = str(destination.resolve())
            expected_size = remote_size(metadata)

            if is_complete_download(destination, expected_size):
                LOGGER.info("[%d] SKIP: %s", row.sheet_row, filename)
                return (
                    entry.finish(DownloadStatus.SKIPPED, "Already downloaded"),
                    DownloadStatus.SKIPPED,
                )

            source_name = metadata.get("name", file_id)
            LOGGER.info("[%d] DOWNLOAD: %s -> %s", row.sheet_row, source_name, filename)
            download_file(self.drive, file_id, destination, expected_size)
            return entry.finish(DownloadStatus.DOWNLOADED, "OK"), DownloadStatus.DOWNLOADED
        except (HttpError, OSError, PermissionError) as error:
            LOGGER.error("[%d] FAILED: %s", row.sheet_row, error)
            return entry.finish(DownloadStatus.FAILED, str(error)), DownloadStatus.FAILED


def read_sheet(sheets: Any, spreadsheet_id: str, sheet_range: str) -> list[list[str]]:
    response = (
        sheets.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=sheet_range)
        .execute()
    )
    return response.get("values", [])


def write_report(entries: Sequence[ReportEntry], report_path: Path) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = report_path.with_suffix(report_path.suffix + ".tmp")
    completed = False
    try:
        with temporary_path.open("w", newline="", encoding="utf-8-sig") as report_file:
            writer = csv.DictWriter(report_file, fieldnames=REPORT_FIELDS)
            writer.writeheader()
            writer.writerows(asdict(entry) for entry in entries)
        temporary_path.replace(report_path)
        completed = True
    finally:
        if not completed:
            temporary_path.unlink(missing_ok=True)


def process_rows(
    values: Sequence[Sequence[str]],
    downloader: VideoDownloader,
    limit: int,
) -> tuple[list[ReportEntry], RunSummary]:
    if not values:
        return [], RunSummary()

    columns = ColumnLayout.from_headers(values[0])
    data_rows = values[1 : limit + 1 if limit else None]
    entries: list[ReportEntry] = []
    summary = RunSummary()

    for sheet_row, values_row in enumerate(data_rows, start=2):
        row = VideoRow.from_values(sheet_row, values_row, columns)
        entry, status = downloader.process(row)
        entries.append(entry)
        summary.record(status)

    return entries, summary


def run(config: AppConfig) -> RunSummary:
    spreadsheet_id = extract_spreadsheet_id(config.spreadsheet)
    credentials = load_credentials(config.credentials_path, config.token_path)
    sheets = build("sheets", "v4", credentials=credentials, cache_discovery=False)
    drive = build("drive", "v3", credentials=credentials, cache_discovery=False)

    values = read_sheet(sheets, spreadsheet_id, config.sheet_range)
    config.output_directory.mkdir(parents=True, exist_ok=True)

    downloader = VideoDownloader(drive, config.output_directory)
    entries, summary = process_rows(values, downloader, config.limit)
    write_report(entries, config.report_path)
    return summary


def non_negative_integer(value: str) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer") from error
    if number < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return number


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download Drive videos whose links are stored in a Google Sheet."
    )
    parser.add_argument(
        "--sheet",
        default=DEFAULT_SPREADSHEET,
        help="Google Sheet URL or ID (defaults to GOOGLE_SPREADSHEET_URL from .env)",
    )
    parser.add_argument(
        "--range",
        dest="sheet_range",
        default=DEFAULT_RANGE,
        help=f"Sheet range (default: {DEFAULT_RANGE})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_DIRECTORY,
        help="Download directory",
    )
    parser.add_argument("--credentials", type=Path, default=DEFAULT_CREDENTIALS_PATH)
    parser.add_argument("--token", type=Path, default=DEFAULT_TOKEN_PATH)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument(
        "--limit",
        type=non_negative_integer,
        default=0,
        help="Process at most N data rows; 0 means all",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable diagnostic logging")
    return parser.parse_args(argv)


def configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )
    if not verbose:
        logging.getLogger("googleapiclient.discovery_cache").setLevel(logging.ERROR)


def config_from_args(args: argparse.Namespace) -> AppConfig:
    return AppConfig(
        spreadsheet=args.sheet,
        sheet_range=args.sheet_range,
        output_directory=args.output.expanduser(),
        credentials_path=args.credentials.expanduser(),
        token_path=args.token.expanduser(),
        report_path=args.report.expanduser(),
        limit=args.limit,
    )


def print_summary(summary: RunSummary, config: AppConfig) -> None:
    print("\nFinished")
    print(f"  Downloaded : {summary.downloaded}")
    print(f"  Skipped    : {summary.skipped}")
    print(f"  Failed     : {summary.failed}")
    print(f"  Videos     : {config.output_directory.resolve()}")
    print(f"  Report     : {config.report_path.resolve()}")


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    configure_logging(args.verbose)
    config = config_from_args(args)

    try:
        summary = run(config)
    except KeyboardInterrupt:
        LOGGER.error("Interrupted by user")
        return 130
    except (ConfigurationError, FileNotFoundError, HttpError, RefreshError, OSError) as error:
        LOGGER.error("Setup failed: %s", error)
        return 2

    print_summary(summary, config)
    return 1 if summary.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
