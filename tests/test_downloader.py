import time
import unittest
from pathlib import Path

from downloader import (
    build_cookie_browser_sequence,
    detect_site,
    find_changed_output,
    make_unique_path,
    normalize_url,
    parse_bilibili_video_ref,
    sanitize_filename,
)


TEST_TMP_ROOT = Path.cwd() / ".test_tmp"


def make_temp_dir() -> Path:
    TEST_TMP_ROOT.mkdir(exist_ok=True)
    temp_dir = TEST_TMP_ROOT / f"case_{time.time_ns()}"
    temp_dir.mkdir()
    return temp_dir


class DownloaderHelpersTest(unittest.TestCase):
    def test_detect_site(self) -> None:
        self.assertEqual(detect_site("https://youtu.be/example"), "YouTube")
        self.assertEqual(detect_site("https://www.bilibili.com/video/BV1xx411c7mD"), "Bilibili")
        self.assertEqual(detect_site("https://example.com/video"), "Unknown")

    def test_normalize_bilibili_url_keeps_only_supported_query(self) -> None:
        url = " https://www.bilibili.com/video/BV1xx411c7mD/?spm_id_from=333&p=2&t=30#reply "
        self.assertEqual(
            normalize_url(url, "Bilibili"),
            "https://www.bilibili.com/video/BV1xx411c7mD?p=2&t=30",
        )

    def test_parse_bilibili_video_ref(self) -> None:
        self.assertEqual(
            parse_bilibili_video_ref("https://www.bilibili.com/video/BV1xx411c7mD"),
            ("bvid", "BV1xx411c7mD"),
        )
        self.assertEqual(
            parse_bilibili_video_ref("https://www.bilibili.com/video/av12345"),
            ("aid", "12345"),
        )

    def test_sanitize_filename(self) -> None:
        self.assertEqual(sanitize_filename('a/b:c*d?"e<f>g|'), "abcdefg")
        self.assertEqual(sanitize_filename("   "), "bilibili_video")

    def test_make_unique_path(self) -> None:
        tmp = make_temp_dir()
        first = tmp / "song.mp3"
        first.write_text("old", encoding="utf-8")
        second = tmp / "song (1).mp3"
        second.write_text("old", encoding="utf-8")

        self.assertEqual(make_unique_path(first), tmp / "song (2).mp3")

    def test_find_changed_output_prefers_created_or_updated_file(self) -> None:
        output_dir = make_temp_dir()
        old_file = output_dir / "old.mp4"
        old_file.write_text("old", encoding="utf-8")
        before = {old_file: old_file.stat().st_mtime}

        time.sleep(0.01)
        new_file = output_dir / "new.mp4"
        new_file.write_text("new", encoding="utf-8")

        self.assertEqual(find_changed_output(output_dir, before, "mp4"), new_file)

    def test_cookie_browser_sequence(self) -> None:
        self.assertEqual(
            build_cookie_browser_sequence("Bilibili", "auto"),
            [None, "edge", "chrome", "firefox"],
        )
        self.assertEqual(build_cookie_browser_sequence("YouTube", "auto"), [None])
        self.assertEqual(build_cookie_browser_sequence("YouTube", "chrome"), ["chrome"])


if __name__ == "__main__":
    unittest.main()
