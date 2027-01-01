"""Plain words for the panel: one row per message the engine and its libraries print, tracebacks, unknown lines, merging."""
import os
import threading
import unittest
from unittest.mock import patch

from server.plain import GPU_FRAME, GPU_FRAME_OOM, Notes, Translator, translate

OOM = ("warn", GPU_FRAME_OOM)


class StandaloneAdviceTest(unittest.TestCase):
    def test_setup_advice_and_exception_text_are_specific_to_the_launcher(self):
        with patch.dict(os.environ, RECAST_STANDALONE="1"):
            for line in ("ModuleNotFoundError: No module named 'insightface'", "Python version is not supported"):
                advice = translate(line, True)[1]
                self.assertNotIn("Pinokio", advice)
                self.assertIn("setup", advice.lower())
            self.assertIn("Error:", translate("WARNING failed: Error: bad")[1])


# (line, from stderr, what the panel gets). The first block is the engine's own prints (app/roop and server/),
# then the traceback-free text of ffmpeg, then what onnxruntime, insightface, uvicorn and Python warnings print.
MESSAGES = [
    # app/roop/fast_models.py, blend.py
    ("[fast_models] Preparing a faster xseg.onnx, this happens once...", False, ("info", "Making XSeg faster for your graphics card, only this once")),
    ("[fast_models] Preparing a faster inswapper_128.onnx, this happens once...", False, ("info", "Making inswapper_128 faster for your graphics card, only this once")),
    ("[fast_models] Using the original xseg.onnx: RuntimeError('bad graph')", False, ("warn", "A faster version of XSeg could not be used, so the normal one is used. It is slower")),
    ("[blend] Making HyperSwap Zero, this happens once...", False, ("info", "Making HyperSwap Zero for your graphics card, only this once")),
    # app/roop/utilities.py: TensorRT
    ("[TensorRT] Preparing 'inswapper_128' \u2014 if no cached engine exists yet, this can take several minutes to compile. Cached afterward in app/models/trt_cache/, please wait...", False,
     ("info", "Preparing inswapper_128 for the graphics card. The first time this can take several minutes")),
    ("several minutes to compile. Cached afterward in app/models/trt_cache/, please wait...", False, None),
    ("[TensorRT] 'inswapper_128' engine compiled in 212s \u2014 cached for future runs.", False,
     ("good", "inswapper_128 is ready for the graphics card (took 212 s). Next time it starts quicker")),
    ("[TensorRT] 'inswapper_128' loaded from cached engine (1.3s).", False, None),
    # app/roop/ProcessMgr.py
    ("[ProcessMgr] GPU error on frame_0012.png \u2014 writing original frame: CUDA out of memory", False, OOM),
    ("[ProcessMgr] GPU error on frame_0012.png \u2014 writing original frame: cuDNN failure 4", False,
     ("warn", GPU_FRAME)),
    ("[ProcessMgr] GPU error, keeping the original frame: CUDA out of memory", False, OOM),
    ("[ProcessMgr] Pose-aware source cache failed: boom", False, ("warn", "Preparing the face angles failed, so the swap goes on without them")),
    ("[ProcessMgr] Expression preset 'smile' not found \u2014 warp disabled.", False,
     ("warn", "The expression preset 'smile' was not found, so expression changes are off")),
    ("[ProcessMgr] Expression driving prep failed: bad landmarks", False, ("warn", "Preparing the expression changes failed, so they are off")),
    ("[SourceBank] FaceSet with 3 faces \u2014 poses: [('-4.0\u00b0', '2.1\u00b0')]", False, None),
    ("[ProcessMgr] Source bank pose precomputation failed: x", False,
     ("warn", "Checking the face angles of the source faces failed, so they are used as they are")),
    ("Processed resolution: (640, 360)", False, None),
    ("[3DRecon] pose correction: \u0394yaw=+3.1\u00b0 \u0394pitch=-1.0\u00b0", False, None),
    ("[ProcessMgr] Pose-aware embedding failed: x", False, ("warn", "The face-angle step failed for a face, so the swap goes on without it")),
    ("[Frontalize] \u0394yaw=+30.0\u00b0 \u0394pitch=+2.0\u00b0 \u2014 frontalization applied", False, None),
    ("[ProcessMgr] Frontalization failed: x", False, ("warn", "Turning the face to the front failed, so the swap goes on without it")),
    ("[ProcessMgr] Defrontalization failed: x", False, ("warn", "Turning the face back failed, so the swap goes on without it")),
    ("[ProcessMgr] Expression warp failed: x", False, ("warn", "The expression change failed on a picture, so it was left as it is")),
    ("Error in apply_mouth_area: x", False, ("warn", "Fixing the mouth failed on a picture, so it was left as it is")),
    ("Not using roop.processors.Enhance_GFPGAN", False, ("warn", "The Enhance_GFPGAN step is not used, so the swap goes on without it")),
    # app/roop/expression_reenact.py
    ("[ExpressionReenactor] Unknown preset 'wink'. Available: ['smile', 'neutral']", False, ("warn", "The expression preset 'wink' does not exist")),
    ("[ExpressionReenactor] apply failed: x", False, ("warn", "The expression change failed, so the expression was left as it is")),
    # app/roop/face_util.py
    ("Forcing CPU for Face Analysis", False, ("warn", "Finding faces runs on the processor, not the graphics card. It is slower")),
    ("[face_util] Face detection failed: ValueError('x')", False, ("warn", "Finding the face failed on a picture, so that picture was skipped")),
    # app/roop/core.py, utilities.py: providers and cards
    ("Available ONNX providers at startup: ['CUDAExecutionProvider', 'CPUExecutionProvider']", False, None),
    ("Available ONNX providers in get_device: ['CPUExecutionProvider']", False, None),
    ("Forcing CUDAExecutionProvider!", False, None),
    ("No GPU providers available\u2014defaulting to CPU.", False,
     ("warn", "No graphics card support was found, so the work runs on the processor. It is much slower")),
    ("Using GPU (cuda/rocm/tensorrt) for acceleration!", False, None),
    ("Falling back to CPU.", False, ("warn", "Falling back to the processor, which is much slower")),
    ("Class ProcessMgrX does not exist", False, ("warn", "A part of Recast called ProcessMgrX is missing")),
    ("Module roop.processors.Enhance_X does not exist", False, ("warn", "A step called roop.processors.Enhance_X is missing, so it is not used")),
    ("Number of CUDA devices: 1 Currently used Id: 0 Device Name: NVIDIA GeForce RTX 4070", False, None),
    ("No CUDA device found!", False, ("warn", "No NVIDIA graphics card was found, so the work runs on the processor. It is much slower")),
    # app/roop/utilities.py: animated pictures
    ("[detect_fps] WebP 'clip.webp': 40 frames, raw durations (ms) = [100, 100]", False, None),
    ("[detect_fps] avg_ms=41.7, fps=24.0", False, None),
    ("[detect_fps] WebP duration read failed: bad file", False,
     ("warn", "The speed of this animated picture could not be read, so 10 frames a second is used")),
    # app/roop/util_ffmpeg.py, server/editor.py: the video tool
    ("Running ffmpeg", False, None),
    ("Running ffmpeg failed! Commandline:", False, ("bad", "Putting a video together failed. The details are in the log")),
    ("ffmpeg -i in.mp4 -loglevel error out.mp4", False, None),
    ("FFmpeg output:", False, None),
    ("Error: [WinError 2] The system cannot find the file specified", True,
     ("bad", "The video tool (ffmpeg) could not be started. Is it installed?")),
    ("Error: [WinError 5] Access is denied", True, ("bad", "Something went wrong: [WinError 5] Access is denied")),
    ("ffmpeg failed:", True, ("bad", "The video tool could not make this file. The details are in the log")),
    ("['ffmpeg', '-y', '-i', 'in.mp4', 'out.mp4']", False, None),
    ("frame=  120 fps= 48 q=-0.0 size=    1024kB time=00:00:04.80 bitrate=1747.0kbits/s speed=2x", False, None),
    ("[h264 @ 0x55d1c] error while decoding MB 12 4, bytestream -5", False,
     ("warn", "Part of a video could not be read cleanly. The rest of it is used")),
    ("[h264 @ 0x55d1c] mb_type 3 in I slice too large", False, None),
    ("Conversion failed!", False, ("bad", "Putting the video together failed. The details are in the log")),
    ("Invalid data found when processing input", False, ("warn", "A video or picture could not be read. It may be damaged")),
    ("No such file or directory", False, ("warn", "A file could not be found")),
    ("Permission denied", False, ("warn", "Windows would not let Recast use a file. It may be open in another program")),
    ("ffmpeg is not installed.", False, ("bad", "The video tool (ffmpeg) is not installed. Videos cannot be read or saved until it is")),
    # server/app.py, __main__.py, jobs.py: the server's own prints
    ("Recast is running on http://127.0.0.1:8000", False, ("good", "Recast is running on this computer")),
    ("Recast is ready to use, running on CUDA", False, ("good", "Recast is ready and uses the graphics card")),
    ("Recast is ready to use, running on CPU", False, ("warn", "Recast is ready, but it uses the processor, which is much slower")),
    ("Error: port 8000 is in use", True, ("bad", "Port 8000 is already in use. Close the other program that uses it, or pick another port")),
    ("Error: no free port found", True, ("bad", "No free port was found for Recast")),
    ("Error: boom at start", True, ("bad", "Something went wrong: boom at start")),
    ("The sound could not be restored, saving the video without it.", False, ("warn", "The sound could not be put back, so the video was saved without it")),
    ("Python version is not supported - please upgrade to 3.9 or higher.", False, ("bad", "Recast needs Python 3.12. In Pinokio, click Install to rebuild the app environment")),
    ("Processing a.mp4 took 12.34 secs, 4.56 frames/s", False, None),
    ("Creating a_swap.mp4 with 24.0 FPS...", False, None),
    ("Failed processing a.mp4!", False, ("warn", "Failed processing a.mp4!")),
    # the progress bars that tqdm prints: the panel has its own progress
    ("Processing:  12%|\u2588\u2588\u2588\u2588\u258c      | 12/100 [00:03<00:21,  4.00frame/s]", True, None),
    ("Downloading inswapper_128.onnx: 100%|\u2588\u2588\u2588\u2588\u2588\u2588| 529M/529M [00:31<00:00, 17.0MB/s]", True, None),
    # uvicorn
    ("INFO:     Started server process [1234]", True, None),
    ("INFO:     127.0.0.1:50123 - \"GET /api/status HTTP/1.1\" 200 OK", True, None),
    ("INFO:     127.0.0.1:50123 - \"POST /api/jobs HTTP/1.1\" 500 Internal Server Error", True,
     ("warn", "A request failed because of a problem on the server. The details are in the log")),
    ("ERROR:    Exception in ASGI application", True, ("bad", "Something went wrong while handling a request. The details are in the log")),
    ("ERROR:    [Errno 10048] error while attempting to bind on address ('127.0.0.1', 8000)", True,
     ("bad", "The port is already in use. Close the other program that uses it, or pick another port")),
    ("WARNING:  Invalid HTTP request received.", True, None),
    # onnxruntime and insightface
    ("[E:onnxruntime:, sequential_executor.cc:514 ExecuteKernel] Non-zero status code returned while running Conv node", True,
     ("warn", "A model reported a problem. The details are in the log")),
    ("[W:onnxruntime:, graph.cc:3712 CleanUnusedInitializersAndNodeArgs] Removing initializer 'x'.", True, None),
    ("Applied providers: ['CPUExecutionProvider'], with options: {}", False, ("info", "Finding faces is using the processor")),
    ("Applied providers: ['CUDAExecutionProvider', 'CPUExecutionProvider'], with options: {}", False, None),
    ("find model: /models/buffalo_l/det_10g.onnx detection [1, 3, '?', '?'] 127.5 128.0", False, None),
    ("set det-size: (640, 640)", False, None),
    # Python warnings and the libraries' notices
    ("C:\\Python\\Lib\\site-packages\\insightface\\utils\\storage.py:24: FutureWarning: something", False, None),
    ("  warnings.warn(", False, None),
    ("A new version of Albumentations is available: 1.4.2 (you have 1.4.1). Upgrade using: pip install -U albumentations", False, None),
    ("RuntimeError: CUDA out of memory. Tried to allocate 2.00 GiB", False, ("warn", "The graphics card ran out of memory")),
    # lines with no known meaning
    ("Loading weights 45 of 90", False, None),
    ("No errors found in 12 files.", False, None),
    ("Something odd: could not open the lock file", False, ("warn", "Something odd: could not open the lock file")),
    ("Model cache is missing a file", False, ("warn", "Model cache is missing a file")),
]

TRACEBACK = [
    "Traceback (most recent call last):",
    '  File "app/roop/ProcessMgr.py", line 227, in _work',
    "    state, message = self._run(job, folder)",
    "           ^^^^^^^^^^",
    "ValueError: two painted masks start at the same frame",
]


class MessageTable(unittest.TestCase):
    def test_every_message(self):
        for line, is_error, expected in MESSAGES:
            with self.subTest(line=line):
                self.assertEqual(translate(line, is_error), expected)

    def test_the_text_error_colon_never_comes_out(self):
        lines = [line for line, *_ in MESSAGES] + ["Error: x", "ERROR:    boom", "KeyError: 'Error: nested'", "ValueError: error: x"]
        for line in lines:
            for is_error in (False, True):
                result = translate(line, is_error)
                if result:
                    self.assertNotIn("error:", result[1].lower(), line)

    def test_a_new_problem_is_shown_with_its_own_text(self):
        self.assertEqual(translate("Writing the report failed: disk full"), ("warn", "Writing the report failed: disk full"))

    def test_a_long_line_is_cut_short(self):
        result = translate("error " + "x" * 1000)
        self.assertLessEqual(len(result[1]), 300)


class Tracebacks(unittest.TestCase):
    def test_aborted_windows_connection_is_quiet_but_other_errors_are_visible(self):
        aborted = "ConnectionResetError: [WinError 10054] An existing connection was forcibly closed by the remote host"
        for line in (
            "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
            "ERROR:    Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
            aborted,
            "ERROR:    " + aborted,
        ):
            with self.subTest(line=line):
                self.assertIsNone(translate(line, is_error=True))

        traceback = Translator()
        traceback.line("Traceback (most recent call last):", is_error=True)
        traceback.line('  File "asyncio\\proactor_events.py", line 123, in _call_connection_lost', is_error=True)
        self.assertIsNone(traceback.line(aborted, is_error=True))

        self.assertEqual(translate("ConnectionResetError: [WinError 10061] Connection refused", is_error=True),
                         ("bad", "Something went wrong: [WinError 10061] Connection refused"))
        self.assertEqual(translate("ERROR:    ConnectionResetError: [WinError 10061] Connection refused", is_error=True),
                         ("bad", "ConnectionResetProblem: [WinError 10061] Connection refused"))
        self.assertEqual(translate("Exception in callback request_handler()", is_error=True),
                         ("warn", "Exception in callback request_handler()"))

    def test_only_the_last_line_is_shown(self):
        t = Translator()
        shown = [t.line(line, is_error=True) for line in TRACEBACK]
        self.assertEqual([s for s in shown if s is not None],
                         [("bad", "Something went wrong: two painted masks start at the same frame")])

    def test_out_of_memory_in_a_traceback(self):
        t = Translator()
        for line in ["Traceback (most recent call last):", '  File "a.py", line 3, in run', "    model(x)",
                     "torch.cuda.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 GiB"]:
            result = t.line(line, is_error=True)
        self.assertEqual(result, ("warn", "The graphics card ran out of memory"))

    def test_a_missing_part_is_named(self):
        t = Translator()
        t.line("Traceback (most recent call last):")
        self.assertEqual(t.line("ModuleNotFoundError: No module named 'insightface'", is_error=True),
                         ("bad", "A part of Recast is missing (insightface). In Pinokio, click Install or Install again to repair the app environment"))

    def test_a_chained_traceback_is_one_joint_and_one_last_line(self):
        t = Translator()
        lines = ["Traceback (most recent call last):", '  File "a.py", line 1, in f', "    x[0]",
                 "KeyError: 'frame'", "", "During handling of the above exception, another exception occurred:", "",
                 "Traceback (most recent call last):", '  File "b.py", line 2, in g', "    open(p)",
                 "OSError: [Errno 28] No space left on device"]
        shown = [t.line(line, is_error=True) for line in lines]
        self.assertIsNone(shown[5])
        self.assertEqual([s for s in shown if s is not None][-1],
                         ("bad", "Something went wrong: [Errno 28] No space left on device"))

    def test_a_line_after_a_traceback_is_read_normally(self):
        t = Translator()
        t.line("Traceback (most recent call last):")
        self.assertIsNone(t.line("  File \"a.py\", line 1, in f", is_error=True))
        self.assertEqual(t.line("Recast is running on http://127.0.0.1:8000"), ("good", "Recast is running on this computer"))

    def test_each_stream_keeps_its_own_traceback(self):
        out, err = Translator(), Translator()
        out.line("Traceback (most recent call last):")
        self.assertEqual(err.line("ValueError: x"), ("warn", "Something went wrong: x"))     # no traceback on this stream
        self.assertEqual(out.line("ValueError: x"), ("bad", "Something went wrong: x"))

    def test_a_bare_exception_on_stderr_is_a_crash_and_on_stdout_a_remark(self):
        self.assertEqual(translate("KeyError: 'frame'", is_error=True), ("bad", "Something went wrong: 'frame'"))
        self.assertEqual(translate("KeyError: 'frame'"), ("warn", "Something went wrong: 'frame'"))

    def test_keyboard_stop_is_not_shown(self):
        t = Translator()
        t.line("Traceback (most recent call last):")
        self.assertIsNone(t.line("KeyboardInterrupt"))


class Merging(unittest.TestCase):
    def test_numbers_are_ignored_and_repeats_are_counted(self):
        notes = Notes()
        notes.add("info", "Processed 12 of 100", 1.0)
        notes.add("info", "Processed 13 of 100", 2.0)
        notes.add("info", "Processed 14 of 100", 3.0)
        self.assertEqual(notes.latest(5), [{"time": 3.0, "level": "info", "text": "Processed 14 of 100", "count": 3}])

    def test_other_levels_are_not_merged(self):
        notes = Notes()
        notes.add("info", "Same words")
        notes.add("warn", "Same words")
        self.assertEqual([n["level"] for n in notes.latest(5)], ["warn", "info"])

    def test_latest_is_newest_first_and_keeps_only_fifty(self):
        notes = Notes()
        for i in range(60):
            notes.add("warn", f"Problem {'x' * i} happened", float(i))
        latest = notes.latest(100)
        self.assertEqual(len(latest), 50)
        self.assertEqual(latest[0]["time"], 59.0)
        self.assertEqual(notes.latest(2)[1]["time"], 58.0)

    def test_an_unknown_level_is_refused(self):
        with self.assertRaises(ValueError):
            Notes().add("loud", "x")

    def test_threads_do_not_lose_counts(self):
        notes = Notes()

        def many():
            for _ in range(200):
                notes.add("warn", "Same thing again")

        threads = [threading.Thread(target=many) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(notes.latest(1)[0]["count"], 1600)


if __name__ == "__main__":
    unittest.main()
