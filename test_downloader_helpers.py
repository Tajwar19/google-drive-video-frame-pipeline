import unittest

from download_drive_videos_from_sheet import (
    ColumnLayout,
    ConfigurationError,
    VideoRow,
    build_filename,
    choose_extension,
    extract_drive_file_id,
    extract_spreadsheet_id,
    is_complete_download,
    non_negative_integer,
    safe_component,
    timestamp_component,
)
from argparse import ArgumentTypeError
from pathlib import Path
from tempfile import TemporaryDirectory


class HelperTests(unittest.TestCase):
    def test_spreadsheet_url(self):
        self.assertEqual(
            extract_spreadsheet_id("https://docs.google.com/spreadsheets/d/abcDEF_123456789/edit"),
            "abcDEF_123456789",
        )

    def test_drive_url_formats(self):
        file_id = "16bzA1LCAwS-0epjok4C8U7jLdr1PCAUu"
        urls = (
            f"https://drive.google.com/open?id={file_id}",
            f"https://drive.google.com/file/d/{file_id}/view?usp=sharing",
            f"https://drive.google.com/uc?export=download&id={file_id}",
            file_id,
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(extract_drive_file_id(url), file_id)

    def test_invalid_drive_url(self):
        self.assertIsNone(extract_drive_file_id("https://example.com/video"))

    def test_windows_filename_safety(self):
        self.assertEqual(safe_component('Md: A/B*? "Name"', "missing"), "Md__A_B____Name")

    def test_windows_reserved_filename(self):
        self.assertEqual(safe_component("CON", "missing"), "_CON")

    def test_timestamp_is_normalized(self):
        self.assertEqual(timestamp_component("07/13/2026 18:06:25"), "2026-07-13_18-06-25")

    def test_drive_extension_has_priority(self):
        self.assertEqual(choose_extension("recording.MOV", "video/mp4"), ".mov")

    def test_column_layout_accepts_expected_headers(self):
        layout = ColumnLayout.from_headers(["Timestamp", "Staff ID", "Name", "Video uploader"])
        self.assertEqual(layout, ColumnLayout(timestamp=0, staff_id=1, name=2, video=3))

    def test_column_layout_requires_video_column(self):
        with self.assertRaises(ConfigurationError):
            ColumnLayout.from_headers(["Timestamp", "Name"])

    def test_video_row_corrects_swapped_staff_id_and_name(self):
        layout = ColumnLayout(timestamp=0, staff_id=1, name=2, video=3)
        row = VideoRow.from_values(
            2,
            ["07/13/2026 18:06:25", "Md Sumon", "S241429", "drive-link"],
            layout,
        )
        self.assertEqual((row.staff_id, row.name), ("S241429", "Md Sumon"))

    def test_build_filename(self):
        row = VideoRow(2, "07/13/2026 18:06:25", "S241429", "Md Sumon", "link")
        filename = build_filename(
            row,
            "16bzA1LCAwS-0epjok4C8U7jLdr1PCAUu",
            {"name": "upload.mp4", "mimeType": "video/mp4"},
        )
        self.assertEqual(filename, "S241429_Md_Sumon_2026-07-13_18-06-25_dr1PCAUu.mp4")

    def test_complete_download_checks_remote_size(self):
        with TemporaryDirectory() as directory:
            file_path = Path(directory) / "video.mp4"
            file_path.write_bytes(b"1234")
            self.assertTrue(is_complete_download(file_path, 4))
            self.assertFalse(is_complete_download(file_path, 5))

    def test_limit_rejects_negative_values(self):
        with self.assertRaises(ArgumentTypeError):
            non_negative_integer("-1")


if __name__ == "__main__":
    unittest.main()
