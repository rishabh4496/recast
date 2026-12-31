import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from roop.image import open_image
from roop.capturer import get_video_frame, get_video_frame_total
from server.engine import EngineError, _within_limit, read_image
from server.media import MediaError, open_target


class ImageFormatTests(unittest.TestCase):
    def test_supported_png_opens(self):
        data = io.BytesIO()
        Image.new("RGB", (2, 2), "white").save(data, format="PNG")
        with open_image(io.BytesIO(data.getvalue())) as image:
            self.assertEqual(image.format, "PNG")

    def test_pillow_does_not_sniff_unaccepted_formats_from_the_bytes(self):
        ppm = b"P3\n1 1\n255\n255 0 0\n"
        with self.assertRaises(Image.UnidentifiedImageError):
            with open_image(io.BytesIO(ppm)):
                self.fail("Pillow opened a format outside Recast's allowlist")

    def test_engine_face_images_reject_unaccepted_content_and_oversized_dimensions(self):
        png = io.BytesIO()
        Image.new("RGB", (2, 2), "white").save(png, format="PNG")
        self.assertEqual(read_image(png.getvalue()).shape[:2], (2, 2))
        self.assertIsNone(read_image(b"P3\n1 1\n255\n255 0 0\n"))
        self.assertEqual(list(_within_limit([b"P3\n1 1\n255\n255 0 0\n"])), [])
        with mock.patch("roop.image.MAX_IMAGE_PIXELS", 3):
            with self.assertRaisesRegex(EngineError, "too large"):
                read_image(png.getvalue())

    def test_target_extension_must_match_the_image_content(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "image.webp"
            Image.new("RGB", (2, 2), "white").save(path, format="PNG")
            with self.assertRaisesRegex(MediaError, "not a readable picture"):
                open_target("target", path.name, path)

    def test_image_and_animated_preview_pixel_budgets_are_enforced(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "large.webp"
            Image.new("RGB", (2, 2), "white").save(path, format="WEBP")
            with mock.patch("roop.image.MAX_ANIMATED_IMAGE_PIXELS", 3):
                with self.assertRaisesRegex(MediaError, "too large"):
                    open_target("target", path.name, path)
                self.assertIsNone(get_video_frame(str(path), 1))

    def test_corrupt_webp_preview_returns_no_frame_without_reusing_old_frames(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "image.webp"
            Image.new("RGB", (2, 2), "white").save(path, format="PNG")
            self.assertEqual(get_video_frame_total(str(path)), 1)
            self.assertIsNone(get_video_frame(str(path), 1))
