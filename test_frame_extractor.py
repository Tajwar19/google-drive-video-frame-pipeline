import unittest
from argparse import ArgumentTypeError
from pathlib import Path

from extract_video_frames import (
    extract_staff_id,
    frame_filename,
    is_terminal_rounding_failure,
    jpeg_quality,
    positive_float,
    sample_timestamps,
    video_key,
)


class FrameExtractorTests(unittest.TestCase):
    def test_extracts_staff_id_before_first_underscore(self):
        video = Path("539550_Ripon_Kumar_Paul_2026-07-15_20-32-33_1qQe2n44.mp4")
        self.assertEqual(extract_staff_id(video), "539550")

    def test_rejects_filename_without_staff_separator(self):
        with self.assertRaises(ValueError):
            extract_staff_id(Path("video.mp4"))

    def test_video_key_is_stable(self):
        video = Path("539550_Ripon_Kumar_Paul.mp4")
        self.assertEqual(video_key(video), video_key(video))
        self.assertEqual(len(video_key(video)), 8)

    def test_frame_filename_contains_staff_id_and_time(self):
        self.assertEqual(
            frame_filename("539550", "a1b2c3d4", 3000),
            "539550_a1b2c3d4_t0000003000ms.jpg",
        )

    def test_one_second_timestamps(self):
        timestamps = list(sample_timestamps(frame_count=75, frames_per_second=25, interval_seconds=1))
        self.assertEqual(timestamps, [0, 1000, 2000])

    def test_final_rounding_decode_failure_is_ignored(self):
        self.assertTrue(
            is_terminal_rounding_failure(
                timestamp_ms=23000,
                duration_ms=23012.4,
                interval_seconds=1,
                frames_processed=23,
            )
        )

    def test_mid_video_decode_failure_is_not_ignored(self):
        self.assertFalse(
            is_terminal_rounding_failure(
                timestamp_ms=10000,
                duration_ms=23012.4,
                interval_seconds=1,
                frames_processed=10,
            )
        )

    def test_interval_must_be_positive(self):
        with self.assertRaises(ArgumentTypeError):
            positive_float("0")

    def test_jpeg_quality_range(self):
        self.assertEqual(jpeg_quality("92"), 92)
        with self.assertRaises(ArgumentTypeError):
            jpeg_quality("101")


if __name__ == "__main__":
    unittest.main()
