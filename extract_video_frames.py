"""Extract one JPEG frame per interval from staff videos."""

from __future__ import annotations

import argparse
import csv
import hashlib
import logging
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Sequence

import cv2


LOGGER = logging.getLogger("video_frame_extractor")
PROJECT_DIRECTORY = Path(__file__).resolve().parent

DEFAULT_INPUT_DIRECTORY = Path.home() / "Downloads" / "Downloaded_Videos"
DEFAULT_OUTPUT_DIRECTORY = Path.home() / "Downloads" / "Extracted_Frames"
DEFAULT_REPORT_PATH = PROJECT_DIRECTORY / "frame_extraction_report.csv"
DEFAULT_INTERVAL_SECONDS = 1.0
DEFAULT_JPEG_QUALITY = 92
SUPPORTED_VIDEO_EXTENSIONS = {
    ".3gp",
    ".avi",
    ".m4v",
    ".mkv",
    ".mov",
    ".mp4",
    ".mpeg",
    ".mpg",
    ".webm",
    ".wmv",
}
STAFF_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")
REPORT_FIELDS = (
    "video_file",
    "staff_id",
    "output_directory",
    "frames_written",
    "frames_skipped",
    "status",
    "message",
)


class FrameExtractionError(RuntimeError):
    """Raised when a video cannot be opened or decoded."""


@dataclass(frozen=True)
class AppConfig:
    input_directory: Path
    output_directory: Path
    report_path: Path
    interval_seconds: float
    jpeg_quality: int
    overwrite: bool


@dataclass
class ExtractionResult:
    video_file: str
    staff_id: str
    output_directory: str
    frames_written: int = 0
    frames_skipped: int = 0
    status: str = "completed"
    message: str = "OK"


@dataclass
class RunSummary:
    videos_completed: int = 0
    videos_failed: int = 0
    frames_written: int = 0
    frames_skipped: int = 0

    def record(self, result: ExtractionResult) -> None:
        if result.status == "completed":
            self.videos_completed += 1
        else:
            self.videos_failed += 1
        self.frames_written += result.frames_written
        self.frames_skipped += result.frames_skipped


def extract_staff_id(video_path: Path) -> str:
    """Read the Staff ID from the text before the first underscore."""
    staff_id, separator, _ = video_path.stem.partition("_")
    if not separator or not staff_id or not STAFF_ID_PATTERN.fullmatch(staff_id):
        raise ValueError(
            "Filename must start with a valid Staff ID followed by an underscore"
        )
    return staff_id


def video_key(video_path: Path) -> str:
    """Return a stable key so frames from different videos cannot collide."""
    identity = video_path.name.casefold().encode("utf-8")
    return hashlib.sha256(identity).hexdigest()[:8]


def frame_filename(staff_id: str, key: str, timestamp_ms: int) -> str:
    return f"{staff_id}_{key}_t{timestamp_ms:010d}ms.jpg"


def discover_videos(directory: Path) -> list[Path]:
    return sorted(
        (
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.casefold() in SUPPORTED_VIDEO_EXTENSIONS
        ),
        key=lambda path: path.name.casefold(),
    )


def sample_timestamps(
    frame_count: float,
    frames_per_second: float,
    interval_seconds: float,
) -> Iterable[int]:
    duration_ms = video_duration_ms(frame_count, frames_per_second)
    interval_ms = interval_seconds * 1000
    timestamp_ms = 0.0
    while timestamp_ms < duration_ms:
        yield round(timestamp_ms)
        timestamp_ms += interval_ms


def video_duration_ms(frame_count: float, frames_per_second: float) -> float:
    if not math.isfinite(frame_count) or frame_count <= 0:
        raise FrameExtractionError("Video reports an invalid frame count")
    if not math.isfinite(frames_per_second) or frames_per_second <= 0:
        raise FrameExtractionError("Video reports an invalid frame rate")
    return (frame_count / frames_per_second) * 1000


def is_terminal_rounding_failure(
    timestamp_ms: int,
    duration_ms: float,
    interval_seconds: float,
    frames_processed: int,
) -> bool:
    """Identify an undecodable final sample caused by rounded video duration."""
    remaining_ms = duration_ms - timestamp_ms
    return frames_processed > 0 and 0 <= remaining_ms < interval_seconds * 1000


def write_jpeg(frame: object, destination: Path, quality: int) -> None:
    """Encode and atomically save one JPEG image."""
    encoded, buffer = cv2.imencode(
        ".jpg",
        frame,
        [cv2.IMWRITE_JPEG_QUALITY, quality],
    )
    if not encoded:
        raise FrameExtractionError(f"Could not encode frame: {destination.name}")

    temporary_path = destination.with_suffix(destination.suffix + ".part")
    completed = False
    try:
        temporary_path.write_bytes(buffer.tobytes())
        temporary_path.replace(destination)
        completed = True
    finally:
        if not completed:
            temporary_path.unlink(missing_ok=True)


def extract_frames(video_path: Path, config: AppConfig) -> ExtractionResult:
    staff_id = extract_staff_id(video_path)
    staff_directory = config.output_directory / staff_id
    staff_directory.mkdir(parents=True, exist_ok=True)
    result = ExtractionResult(
        video_file=str(video_path.resolve()),
        staff_id=staff_id,
        output_directory=str(staff_directory.resolve()),
    )

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        raise FrameExtractionError("OpenCV could not open the video")

    try:
        frame_count = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        frames_per_second = capture.get(cv2.CAP_PROP_FPS)
        duration_ms = video_duration_ms(frame_count, frames_per_second)
        timestamps = sample_timestamps(
            frame_count,
            frames_per_second,
            config.interval_seconds,
        )
        key = video_key(video_path)

        for timestamp_ms in timestamps:
            destination = staff_directory / frame_filename(staff_id, key, timestamp_ms)
            if destination.exists() and not config.overwrite:
                result.frames_skipped += 1
                continue

            capture.set(cv2.CAP_PROP_POS_MSEC, timestamp_ms)
            decoded, frame = capture.read()
            if not decoded or frame is None:
                frames_processed = result.frames_written + result.frames_skipped
                if is_terminal_rounding_failure(
                    timestamp_ms,
                    duration_ms,
                    config.interval_seconds,
                    frames_processed,
                ):
                    result.message = (
                        "Completed; the final reported timestamp had no decodable frame"
                    )
                    LOGGER.warning(
                        "    No frame at final timestamp %gs; treating video as completed",
                        timestamp_ms / 1000,
                    )
                    break
                raise FrameExtractionError(
                    f"Could not decode the frame at {timestamp_ms / 1000:g}s"
                )
            write_jpeg(frame, destination, config.jpeg_quality)
            result.frames_written += 1
    finally:
        capture.release()

    return result


def failed_result(
    video_path: Path,
    output_directory: Path,
    message: str,
) -> ExtractionResult:
    try:
        staff_id = extract_staff_id(video_path)
    except ValueError:
        staff_id = ""
    staff_directory = str((output_directory / staff_id).resolve()) if staff_id else ""
    return ExtractionResult(
        video_file=str(video_path.resolve()),
        staff_id=staff_id,
        output_directory=staff_directory,
        status="failed",
        message=message,
    )


def write_report(results: Sequence[ExtractionResult], report_path: Path) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = report_path.with_suffix(report_path.suffix + ".tmp")
    completed = False
    try:
        with temporary_path.open("w", newline="", encoding="utf-8-sig") as report_file:
            writer = csv.DictWriter(report_file, fieldnames=REPORT_FIELDS)
            writer.writeheader()
            writer.writerows(asdict(result) for result in results)
        temporary_path.replace(report_path)
        completed = True
    finally:
        if not completed:
            temporary_path.unlink(missing_ok=True)


def run(config: AppConfig) -> RunSummary:
    if not config.input_directory.is_dir():
        raise FileNotFoundError(f"Video folder not found: {config.input_directory}")

    videos = discover_videos(config.input_directory)
    if not videos:
        LOGGER.warning("No supported video files found in %s", config.input_directory)

    config.output_directory.mkdir(parents=True, exist_ok=True)
    results: list[ExtractionResult] = []
    summary = RunSummary()

    for index, video_path in enumerate(videos, start=1):
        LOGGER.info("[%d/%d] %s", index, len(videos), video_path.name)
        try:
            result = extract_frames(video_path, config)
            LOGGER.info(
                "    Staff %s: %d written, %d skipped",
                result.staff_id,
                result.frames_written,
                result.frames_skipped,
            )
        except (FrameExtractionError, OSError, ValueError) as error:
            LOGGER.error("    FAILED: %s", error)
            result = failed_result(video_path, config.output_directory, str(error))
        results.append(result)
        summary.record(result)

    write_report(results, config.report_path)
    return summary


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a number") from error
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def jpeg_quality(value: str) -> int:
    try:
        quality = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer") from error
    if not 1 <= quality <= 100:
        raise argparse.ArgumentTypeError("must be between 1 and 100")
    return quality


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract frames from staff videos at a fixed time interval."
    )
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT_DIRECTORY)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_DIRECTORY)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument(
        "--interval",
        type=positive_float,
        default=DEFAULT_INTERVAL_SECONDS,
        help="Seconds between frames (default: 1)",
    )
    parser.add_argument(
        "--jpeg-quality",
        type=jpeg_quality,
        default=DEFAULT_JPEG_QUALITY,
        help="JPEG quality from 1 to 100 (default: 92)",
    )
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args(argv)


def config_from_args(args: argparse.Namespace) -> AppConfig:
    return AppConfig(
        input_directory=args.input.expanduser(),
        output_directory=args.output.expanduser(),
        report_path=args.report.expanduser(),
        interval_seconds=args.interval,
        jpeg_quality=args.jpeg_quality,
        overwrite=args.overwrite,
    )


def configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )


def print_summary(summary: RunSummary, config: AppConfig) -> None:
    print("\nFinished")
    print(f"  Videos completed : {summary.videos_completed}")
    print(f"  Videos failed    : {summary.videos_failed}")
    print(f"  Frames written   : {summary.frames_written}")
    print(f"  Frames skipped   : {summary.frames_skipped}")
    print(f"  Output folder    : {config.output_directory.resolve()}")
    print(f"  Report           : {config.report_path.resolve()}")


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    configure_logging(args.verbose)
    config = config_from_args(args)

    try:
        summary = run(config)
    except KeyboardInterrupt:
        LOGGER.error("Interrupted by user")
        return 130
    except (FileNotFoundError, OSError) as error:
        LOGGER.error("Setup failed: %s", error)
        return 2

    print_summary(summary, config)
    return 1 if summary.videos_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
