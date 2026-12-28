"""HDR uploads become colour-correct SDR copies for the 8-bit engine."""
import json
import builtins
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from server import hdr
from server.media import MediaError
from server.tests.test_api import ApiCase


def _run(*args):
    subprocess.run(args, check=True, capture_output=True, timeout=40)


def _to_hdr(source, destination, transfer, npl, *, full=False, rotation=False, audio=False, vfr=False):
    conversion = (f"zscale=primariesin=bt709:matrixin=bt709:transferin=bt709:primaries=bt2020:"
                  f"matrix=bt2020nc:transfer={transfer}:npl={npl}:range={'full' if full else 'limited'}")
    if vfr:
        conversion = ("setpts='(N/12+if(gte(N,5),0.2,0))/TB',setparams=range=limited:"
                      "color_primaries=bt709:color_trc=bt709:colorspace=bt709," + conversion)
    inputs = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if vfr:
        inputs += ["-f", "lavfi", "-i", "testsrc2=size=160x120:rate=12"]
        if audio:
            inputs += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                       "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000"]
    else:
        inputs += ["-i", str(source)]
    inputs += ["-vf", conversion + ",format=yuv420p10le", "-frames:v", "12" if vfr else "48",
               "-fps_mode", "passthrough", "-c:v", "libx265", "-preset", "ultrafast", "-crf", "20",
               "-pix_fmt", "yuv420p10le", "-color_primaries", "bt2020", "-color_trc", transfer,
               "-colorspace", "bt2020nc", "-color_range", "pc" if full else "tv"]
    x265 = "log-level=error:repeat-headers=1"
    if transfer == "smpte2084":
        x265 += (":master-display=G(13250,34500)B(7500,3000)R(34000,16000)"
                 "WP(15635,16450)L(10000000,1):max-cll=1000,400")
    inputs += ["-x265-params", x265]
    if audio:
        inputs += ["-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0", "-c:a", "aac", "-b:a", "96k"]
    else:
        inputs += ["-an"]
    inputs += ["-movflags", "+faststart", str(destination)]
    _run(*inputs)
    if rotation:
        rotated = destination.with_name(f".{destination.stem}-rotated.mp4")
        _run("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-display_rotation:v:0", "90",
             "-i", str(destination), "-map", "0", "-c", "copy", str(rotated))
        rotated.replace(destination)


def _packet_times(path):
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
                             "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path)],
                            check=True, capture_output=True, text=True, timeout=20)
    return sorted(float(line) for line in result.stdout.splitlines() if line.strip())


def _frame(path):
    capture = cv2.VideoCapture(str(path))
    try:
        ok, frame = capture.read()
        if not ok:
            raise AssertionError(f"could not read {path}")
        return frame
    finally:
        capture.release()


_COLORCHECKER = np.array([
    [115, 81, 67], [199, 147, 129], [91, 122, 156], [90, 108, 64], [130, 128, 176], [92, 190, 172],
    [224, 124, 47], [68, 91, 170], [198, 82, 97], [94, 58, 106], [159, 189, 63], [230, 162, 39],
    [40, 62, 145], [61, 147, 70], [178, 54, 57], [236, 199, 15], [191, 79, 146], [0, 133, 165],
    [241, 242, 235], [201, 202, 201], [161, 163, 163], [121, 121, 121], [83, 84, 85], [50, 50, 50],
], dtype=np.float64)


def _sdr_chart(path):
    width, height, tile = 720, 480, 120
    rgb = np.empty((height, width, 3), dtype=np.uint8)
    for index, patch in enumerate(_COLORCHECKER.astype(np.uint8)):
        row, column = divmod(index, 6)
        rgb[row * tile:(row + 1) * tile, column * tile:(column + 1) * tile] = patch
    raw = path.with_suffix(".rgb")
    raw.write_bytes(rgb.tobytes() * 12)
    try:
        _run("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pixel_format",
             "rgb24", "-video_size", f"{width}x{height}", "-framerate", "24", "-i", str(raw),
             "-frames:v", "12", "-vf", "scale=out_color_matrix=bt709:out_range=limited,format=yuv420p",
             "-c:v", "libx264", "-preset", "ultrafast", "-crf", "0", "-pix_fmt", "yuv420p",
             "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
             "-color_range", "tv", "-an", str(path))
    finally:
        raw.unlink(missing_ok=True)


def _hdr_chart(path, transfer):
    """Encode ColorChecker sRGB patches as 203-nit BT.2020 HLG or PQ samples."""
    patches = _COLORCHECKER / 255
    linear709 = np.where(patches <= 0.04045, patches / 12.92, ((patches + 0.055) / 1.055) ** 2.4)
    to709 = np.array([[1.660491, -0.587641, -0.072850],
                      [-0.124550, 1.132900, -0.008349],
                      [-0.018151, -0.100579, 1.118730]])
    light = (linear709 @ np.linalg.inv(to709).T) * 203
    if transfer == "arib-std-b67":
        luma = light @ np.array([0.2627, 0.6780, 0.0593])
        scene_luma = np.maximum(luma / 1000, 1e-12) ** (1 / 1.2)
        scene = light / (1000 * scene_luma ** 0.2)[:, None]
        encoded = np.empty_like(scene)
        low = scene <= 1 / 12
        encoded[low] = np.sqrt(3 * scene[low])
        encoded[~low] = 0.17883277 * np.log(12 * scene[~low] - 0.28466892) + 0.55991073
    else:
        encoded = np.power(np.clip(light / 10000, 0, 1), 2610 / 16384)
        encoded = ((3424 / 4096 + (2413 / 128) * encoded) /
                   (1 + (2392 / 128) * encoded)) ** (2523 / 32)
    y = encoded @ np.array([0.2627, 0.6780, 0.0593])
    cb = (encoded[:, 2] - y) / (2 * (1 - 0.0593))
    cr = (encoded[:, 0] - y) / (2 * (1 - 0.2627))
    width, height, tile = 720, 480, 120
    plane_y = np.empty((height, width), dtype=np.uint16)
    plane_u = np.empty((height // 2, width // 2), dtype=np.uint16)
    plane_v = np.empty_like(plane_u)
    for index in range(24):
        row, column = divmod(index, 6)
        y_slice = (slice(row * tile, (row + 1) * tile), slice(column * tile, (column + 1) * tile))
        c_slice = (slice(row * tile // 2, (row + 1) * tile // 2),
                   slice(column * tile // 2, (column + 1) * tile // 2))
        plane_y[y_slice] = np.clip(np.rint(64 + y[index] * 876), 64, 940)
        plane_u[c_slice] = np.clip(np.rint(512 + cb[index] * 896), 64, 960)
        plane_v[c_slice] = np.clip(np.rint(512 + cr[index] * 896), 64, 960)
    raw = path.with_suffix(".yuv")
    frame = plane_y.astype("<u2").tobytes() + plane_u.astype("<u2").tobytes() + plane_v.astype("<u2").tobytes()
    raw.write_bytes(frame * 12)
    params = f"log-level=error:repeat-headers=1:colorprim=bt2020:transfer={transfer}:colormatrix=bt2020nc"
    if transfer == "smpte2084":
        params += (":master-display=G(13250,34500)B(7500,3000)R(34000,16000)"
                   "WP(15635,16450)L(10000000,1):max-cll=1000,400")
    try:
        _run("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pixel_format",
             "yuv420p10le", "-video_size", f"{width}x{height}", "-framerate", "24", "-i", str(raw),
             "-frames:v", "12", "-c:v", "libx265", "-preset", "ultrafast", "-crf", "10",
             "-pix_fmt", "yuv420p10le", "-color_primaries", "bt2020", "-color_trc", transfer,
             "-colorspace", "bt2020nc", "-color_range", "tv", "-x265-params", params, "-an", str(path))
    finally:
        raw.unlink(missing_ok=True)


def _chart_patches(frame):
    height, width = frame.shape[:2]
    tile_w, tile_h = width // 6, height // 4
    return np.asarray([frame[(i // 6) * tile_h + tile_h // 2, (i % 6) * tile_w + tile_w // 2, ::-1]
                       for i in range(24)])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is not installed")
class HdrTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.dir.name) / "hdr-fixtures"
        self.root.mkdir()
        self.sdr = self.root / "chart-sdr.mp4"
        self.hlg = self.root / "chart-hlg.mp4"
        self.pq = self.root / "chart-pq.mp4"
        _sdr_chart(self.sdr)
        _hdr_chart(self.hlg, "arib-std-b67")
        _hdr_chart(self.pq, "smpte2084")

    def test_colours_keep_their_hue_and_strength_in_both_formats(self):
        """Known colours as light, white at 203 nits, coded by the published formulas and read back."""
        sdr = np.array([(194, 150, 130), (115, 82, 68), (70, 148, 73), (175, 54, 60), (56, 61, 150), (231, 199, 31),
                        (187, 86, 149), (243, 243, 242), (160, 160, 160), (52, 52, 52)]) / 255
        to709 = np.array([[1.660491, -0.587641, -0.072850], [-0.124550, 1.132900, -0.008349], [-0.018151, -0.100579, 1.118730]])
        light = (sdr ** 2.4 * 203) @ np.linalg.inv(to709).T
        power = (light / 10000) ** 0.1593017578125
        pq = ((0.8359375 + 18.8515625 * power) / (1 + 18.6875 * power)) ** 78.84375
        luma = light @ np.array([0.2627, 0.6780, 0.0593])
        scene = light / 1000 * ((luma / 1000) ** (-0.2 / 1.2))[:, None]
        hlg = np.where(scene <= 1 / 12, np.sqrt(3 * scene), 0.17883277 * np.log(np.maximum(12 * scene - 0.28466892, 1e-9)) + 0.55991073)
        lab = lambda rgb: cv2.cvtColor(rgb[None].astype(np.float32), cv2.COLOR_RGB2Lab)[0]
        for transfer, signal in (("smpte2084", pq), ("arib-std-b67", hlg)):
            got = hdr._lut_rgb(signal, transfer)
            difference = np.linalg.norm(lab(got) - lab(sdr), axis=1)
            self.assertLess(difference[:7].max(), 5, transfer)     # one brightness step is allowed, no other hue
            self.assertLess(difference.max(), 8, transfer)         # white is a little below full, for the highlights above it
            self.assertLess(np.ptp(got[8:], axis=1).max(), 0.004, transfer)

    def test_colour_chart_is_closer_to_sdr_after_conversion(self):
        from skimage.color import deltaE_ciede2000, rgb2lab

        expected = rgb2lab(_chart_patches(_frame(self.sdr)) / 255.0)
        for path in (self.hlg, self.pq):
            with self.subTest(transfer=path.stem):
                before = rgb2lab(_chart_patches(_frame(path)) / 255.0)
                added = self.upload("targets", path.name, path.read_bytes())
                self.assertEqual(added.status_code, 201, added.text)
                info = added.json()[0]
                self.assertTrue(info["hdr"])
                target = self.client.app.state.context.targets[info["id"]]
                after = rgb2lab(_chart_patches(target.frame(0)) / 255.0)
                old_delta = float(deltaE_ciede2000(expected, before).mean())
                new_delta = float(deltaE_ciede2000(expected, after).mean())
                self.assertGreater(old_delta, 5)
                self.assertLess(new_delta, 5)
                self.assertLess(new_delta, old_delta)
                self.assertEqual(target.path.suffix, ".mp4")
                self.assertEqual(target.path.read_bytes()[4:8], b"ftyp")
                key = str(target.path.resolve()).lower()
                self.assertNotIn(key, hdr._processes)
                self.assertNotIn(key, hdr._cancelled)
                self.assertNotIn(key, hdr._active)

    def test_vfr_rotation_full_range_and_two_audio_tracks_survive(self):
        source = self.root / "moving-vfr-rotated-full.mp4"
        _to_hdr(None, source, "arib-std-b67", 1000, full=True, rotation=True, audio=True, vfr=True)
        before_times = _packet_times(source)
        added = self.upload("targets", source.name, source.read_bytes())
        self.assertEqual(added.status_code, 201, added.text)
        info = added.json()[0]
        target = self.client.app.state.context.targets[info["id"]]
        after_times = _packet_times(target.path)
        self.assertEqual(len(after_times), 12)
        self.assertEqual(len(before_times), len(after_times))
        self.assertGreater(max(np.diff(before_times)), 0.15)
        np.testing.assert_allclose(np.diff(after_times), np.diff(before_times), atol=0.002)
        frame = target.frame(0)
        self.assertEqual((frame.shape[1], frame.shape[0]), (120, 160))
        result = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(target.path)],
                                check=True, capture_output=True, text=True, timeout=20)
        streams = json.loads(result.stdout)["streams"]
        video = next(item for item in streams if item["codec_type"] == "video")
        self.assertEqual((video["pix_fmt"], video["color_primaries"], video["color_transfer"], video["color_space"]),
                         ("yuv420p", "bt709", "bt709", "bt709"))
        self.assertEqual(video.get("color_range"), "tv")
        self.assertEqual(sum(item["codec_type"] == "audio" for item in streams), 2)
        self.assertFalse(any("display matrix" in side.get("side_data_type", "").lower()
                             for side in video.get("side_data_list", [])))

    def test_ordinary_ten_bit_sdr_files_are_not_rewritten(self):
        for label, transfer, primaries, matrix in (
            ("sdr709", "bt709", "bt709", "bt709"),
            ("sdr2020", "bt709", "bt2020", "bt2020nc"),
        ):
            path = self.root / f"{label}.mp4"
            _run("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                 "testsrc2=size=320x180:rate=12", "-t", "1", "-c:v", "libx265", "-preset", "ultrafast",
                 "-crf", "18", "-pix_fmt", "yuv420p10le", "-color_primaries", primaries,
                 "-color_trc", transfer, "-colorspace", matrix, "-x265-params", "log-level=error", "-an", str(path))
            original = path.read_bytes()
            added = self.upload("targets", path.name, original)
            self.assertEqual(added.status_code, 201, added.text)
            info = added.json()[0]
            self.assertFalse(info["hdr"])
            stored = Path(self.dir.name, "uploads", info["id"], f"{info['id']}.mp4")
            self.assertEqual(stored.read_bytes(), original)

    def test_missing_filters_and_low_space_are_safe(self):
        messages = []
        with patch.object(hdr, "_available_filters", return_value=set()):
            copied, converted = hdr.make_sdr_copy(self.hlg, "no-filters", self.hlg.name, messages.append)
        self.assertEqual((copied, converted), (self.hlg, False))
        self.assertEqual(messages[-1]["status"], "unavailable")
        messages.clear()
        with patch.object(hdr, "_probe", return_value=None):
            copied, converted = hdr.make_sdr_copy(self.hlg, "no-probe", self.hlg.name, messages.append)
        self.assertEqual((copied, converted), (self.hlg, False))
        self.assertIn("could not check whether", messages[-1]["message"])
        hdr.begin(self.hlg)
        try:
            with patch.object(hdr.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
                with self.assertRaisesRegex(MediaError, "not enough free space"):
                    hdr.make_sdr_copy(self.hlg, "no-space", self.hlg.name)
        finally:
            hdr.finish(self.hlg)
        key = str(self.hlg.resolve()).lower()
        self.assertNotIn(key, hdr._processes)
        self.assertNotIn(key, hdr._cancelled)
        self.assertNotIn(key, hdr._active)

    def test_profile_five_dolby_vision_is_refused(self):
        info = {"streams": [{"codec_type": "video", "color_transfer": "smpte2084",
                             "side_data_list": [{"side_data_type": "DOVI configuration record",
                                                  "dv_profile": 5, "dv_bl_signal_compatibility_id": 0}]}], "format": {}}
        with patch.object(hdr, "_probe", return_value=info):
            with self.assertRaisesRegex(MediaError, "Profile 5"):
                hdr.make_sdr_copy(self.hlg, "dv5", "dv5.mp4")

    def test_upload_storage_runs_off_the_event_loop(self):
        store_threads, route_threads = [], []
        real_open, real_begin = builtins.open, hdr.begin

        def record_open(path, *args, **kwargs):
            if "uploads" in str(path).lower() and args and args[0] == "wb":
                store_threads.append(threading.get_ident())
            return real_open(path, *args, **kwargs)

        def record_begin(path):
            route_threads.append(threading.get_ident())
            return real_begin(path)

        with patch("builtins.open", side_effect=record_open), patch.object(hdr, "begin", side_effect=record_begin):
            response = self.upload("targets", "ordinary.png")
        self.assertEqual(response.status_code, 201, response.text)
        self.assertTrue(store_threads and route_threads)
        self.assertNotEqual(store_threads[0], route_threads[0])

    def test_cancelling_conversion_removes_its_partial_file(self):
        started = threading.Event()
        processes = []

        class FakeProcess:
            def __init__(self, *args, **kwargs):
                self.stopped = threading.Event()
                self.stdout = self
                processes.append(self)

            def __iter__(self):
                started.set()
                self.stopped.wait(5)
                return
                yield b""

            def terminate(self):
                self.stopped.set()

            def poll(self):
                return -15 if self.stopped.is_set() else None

            def wait(self):
                return -15

        original = self.root / "cancel-input.mp4"
        shutil.copyfile(self.hlg, original)
        failure = []
        info = {"streams": [{"codec_type": "video", "width": 640, "height": 360,
                             "color_transfer": "arib-std-b67", "duration": "2"}],
                "format": {"duration": "2"}}
        with patch.object(hdr, "_probe", return_value=info), \
                patch.object(hdr, "_available_filters", return_value={"lut3d"}), \
                patch("server.hdr.subprocess.Popen", FakeProcess):
            hdr.begin(original)
            worker = threading.Thread(target=lambda: self._convert_cancel(original, failure))
            worker.start()
            self.assertTrue(started.wait(3))
            hdr.cancel(original)
            worker.join(3)
            hdr.finish(original)
        self.assertFalse(worker.is_alive())
        self.assertTrue(failure and isinstance(failure[0], hdr.ConversionCancelled))
        self.assertTrue(original.is_file())
        self.assertEqual(list(self.root.glob(".*.partial.mp4")), [])
        key = str(original.resolve()).lower()
        self.assertFalse(any(str(Path(one).resolve()).lower() == key for one in hdr._processes))
        self.assertNotIn(key, hdr._cancelled)
        self.assertNotIn(key, hdr._active)

    def test_stopping_server_terminates_conversion(self):
        started = threading.Event()
        processes = []

        class FakeProcess:
            def __init__(self, *args, **kwargs):
                self.stopped = threading.Event()
                self.stdout = self
                processes.append(self)

            def __iter__(self):
                started.set()
                self.stopped.wait(5)
                return
                yield b""

            def terminate(self):
                self.stopped.set()

            def poll(self):
                return -15 if self.stopped.is_set() else None

            def wait(self, timeout=None):
                return -15

        original = self.root / "shutdown-input.mp4"
        shutil.copyfile(self.hlg, original)
        failure = []
        info = {"streams": [{"codec_type": "video", "width": 640, "height": 360,
                             "color_transfer": "arib-std-b67", "duration": "2"}],
                "format": {"duration": "2"}}
        hdr.start()
        hdr.begin(original)
        try:
            with patch.object(hdr, "_probe", return_value=info), \
                    patch.object(hdr, "_available_filters", return_value={"lut3d"}), \
                    patch("server.hdr.subprocess.Popen", FakeProcess):
                worker = threading.Thread(target=lambda: self._convert_cancel(original, failure))
                worker.start()
                self.assertTrue(started.wait(3))
                hdr.stop_all()
                worker.join(3)
        finally:
            hdr.finish(original)
            hdr.start()
        key = str(original.resolve()).lower()
        self.assertFalse(worker.is_alive())
        self.assertTrue(failure and isinstance(failure[0], hdr.ConversionCancelled))
        self.assertTrue(processes[0].stopped.is_set())
        self.assertNotIn(key, hdr._processes)
        self.assertNotIn(key, hdr._cancelled)
        self.assertNotIn(key, hdr._active)

    @staticmethod
    def _convert_cancel(path, failure):
        try:
            hdr.make_sdr_copy(path, "cancel", "cancel.mp4")
        except Exception as error:
            failure.append(error)


if __name__ == "__main__":
    unittest.main()
