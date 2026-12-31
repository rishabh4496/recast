"""Unit tests for scripts/verify_pipeline.py and scripts/bench_soak.py (CPU-only)."""
import json
import tempfile
import unittest
from pathlib import Path

from scripts.bench_soak import (
    StageTimer,
    analyze_vram_trend,
    build_soak_report,
    format_soak_summary,
    parse_args as parse_soak_args,
)
from scripts.verify_pipeline import (
    CLIP_NAME,
    METRICS,
    MIB,
    ResourceMonitor,
    SetupError,
    TrackedSession,
    baseline_paths,
    expected_tensorrt_backend,
    format_telemetry_line,
    parse_args as parse_verify_args,
    projected_minutes,
    stage_report,
    summarize_series,
    summarize_telemetry,
)


class _MemInfo:
    def __init__(self, rss_bytes: int):
        self.rss = rss_bytes


class _CpuTimes:
    def __init__(self, user: float, system: float):
        self.user = user
        self.system = system


class _FakeProcess:
    def __init__(self, pid: int, rss_mib: float, user: float, system: float, created: float, children=None):
        self.pid = pid
        self.rss_mib = rss_mib
        self.user = user
        self.system = system
        self._created = created
        self._children = list(children or [])

    def memory_info(self):
        return _MemInfo(int(self.rss_mib * MIB))

    def cpu_times(self):
        return _CpuTimes(self.user, self.system)

    def create_time(self):
        return self._created

    def children(self, recursive=True):
        return list(self._children)


class BaselinePathsTests(unittest.TestCase):
    def test_cuda_run_uses_cuda_results_and_outputs(self):
        baseline = Path(tempfile.gettempdir()) / "recast-baseline"
        result, videos = baseline_paths(baseline, "cuda", 5, 6)

        self.assertEqual(result, baseline / "cuda_results.json")
        self.assertEqual(videos["cold"], baseline / "outputs" / "cuda" / "run-5" / CLIP_NAME)
        self.assertEqual(videos["warm"], baseline / "outputs" / "cuda" / "run-6" / CLIP_NAME)

    def test_tensorrt_run_uses_tensorrt_results_and_outputs(self):
        baseline = Path(tempfile.gettempdir()) / "recast-baseline"
        result, videos = baseline_paths(baseline, "tensorrt", 5, 6)

        self.assertEqual(result, baseline / "tensorrt_results.json")
        self.assertEqual(videos["cold"], baseline / "outputs" / "tensorrt" / "run-5" / CLIP_NAME)
        self.assertEqual(videos["warm"], baseline / "outputs" / "tensorrt" / "run-6" / CLIP_NAME)

    def test_unknown_engine_has_no_baseline(self):
        with self.assertRaisesRegex(SetupError, "Unsupported engine baseline"):
            baseline_paths(Path(tempfile.gettempdir()), "cpu", 5, 6)

    def test_expected_tensorrt_backend_allows_transnetv2_cuda_and_gates_face_models(self):
        base = {"det_10g.onnx": "TensorRT-RTX"}
        self.assertFalse(expected_tensorrt_backend("transnetv2.onnx", base))
        self.assertTrue(expected_tensorrt_backend("det_10g.onnx", base))
        self.assertTrue(expected_tensorrt_backend("hyperswap_zero_256.v4.onnx", base))

    def test_tracked_session_times_run_cuda_only_when_underlying_supports_it(self):
        class PlainSession:
            def get_providers(self):
                return ["CUDAExecutionProvider"]

            def run(self, *_args):
                return ["ok"]

        class FastSession(PlainSession):
            def get_providers(self):
                return ["TensorRTExecutionProvider"]

            def run_cuda(self, *_args, **_kwargs):
                return ["cuda-ok"]

        METRICS.reset()
        METRICS.enabled = True
        try:
            plain = TrackedSession(PlainSession(), "plain.onnx")
            self.assertFalse(hasattr(plain, "run_cuda"))
            fast = TrackedSession(FastSession(), "xseg_2.onnx")
            self.assertTrue(hasattr(fast, "run_cuda"))
            self.assertEqual(fast.run_cuda(None, {}), ["cuda-ok"])
            self.assertEqual(METRICS.per_model_calls["xseg_2.onnx"], 1)
        finally:
            METRICS.enabled = False
            METRICS.reset()


class TelemetryAndResourceMonitorTests(unittest.TestCase):
    def test_projected_minutes(self):
        self.assertEqual(projected_minutes(50_000, 50.0), 16.67)
        self.assertEqual(projected_minutes(55_000, 50.0), 18.33)
        self.assertEqual(projected_minutes(50_000, 100.0), 8.33)
        self.assertIsNone(projected_minutes(50_000, 0.0))
        self.assertIsNone(projected_minutes(50_000, -5.0))
        self.assertIsNone(projected_minutes(50_000, None))

    def test_summarize_series_and_telemetry(self):
        stats = summarize_series([10.0, None, 20.0, 30.0, 40.0, 50.0], digits=1)
        self.assertEqual(stats, {"mean": 30.0, "p50": 30.0, "p95": 48.0, "max": 50.0})
        self.assertEqual(summarize_series([None]), {"mean": None, "p50": None, "p95": None, "max": None})

        summary = summarize_telemetry([
            {"gpu_util_pct": 80.0, "gpu_mem_util_pct": 35.0, "gpu_power_w": 210.0, "sys_cpu_pct": 15.0, "proc_cpu_pct": 180.0},
            {"gpu_util_pct": 100.0, "gpu_mem_util_pct": 45.0, "gpu_power_w": 270.0, "sys_cpu_pct": 25.0, "proc_cpu_pct": 320.0},
        ])
        self.assertEqual(summary["sample_count"], 2)
        self.assertEqual(summary["gpu_util_pct"]["mean"], 90.0)
        self.assertEqual(summary["gpu_mem_util_pct"]["max"], 45.0)
        self.assertEqual(summary["gpu_power_w"]["p50"], 240.0)
        self.assertEqual(summary["sys_cpu_pct"]["mean"], 20.0)
        self.assertEqual(summary["proc_cpu_pct"]["max"], 320.0)

        line = format_telemetry_line("warm", summary, 12.34, 13.57)
        self.assertIn("[warm] telemetry:", line)
        self.assertIn("GPU util 90.0%", line)
        self.assertIn("power 240.0W", line)
        self.assertIn("proc CPU 250.0%", line)
        self.assertIn("12.34/13.57 min", line)

    def test_resource_monitor_backwards_compatible_and_process_tree_cpu(self):
        clock_t = [10.0]
        epoch_t = [1_700_000_000.0]
        root = _FakeProcess(100, rss_mib=400.0, user=5.0, system=1.0, created=1_699_999_000.0)
        child = _FakeProcess(101, rss_mib=120.0, user=0.4, system=0.1, created=1_700_000_000.2)
        gpu_rows = iter([
            ["3800", "10", "5", "40.5"],      # begin_window prime
            ["4100", "88", "42", "230.0"],    # mid sample
            ["4250", "96", "50", "265.5"],    # end_window
        ])
        sys_cpus = iter([0.0, 22.0, 38.0])

        monitor = ResourceMonitor(
            gpu_query=lambda _fields: next(gpu_rows),
            process=root,
            sys_cpu_fn=lambda interval=None: next(sys_cpus),
            clock=lambda: clock_t[0],
            wall_clock=lambda: epoch_t[0],
        )
        start = monitor.begin_window()

        # +1.0s: root uses 1.5s CPU, newly spawned child uses 0.5s CPU -> 200.0%
        clock_t[0] += 1.0
        epoch_t[0] += 1.0
        root.user = 6.5
        root._children = [child]
        monitor.sample()

        # +1.0s: root uses 2.0s CPU, child uses 1.0s CPU -> 300.0%
        clock_t[0] += 1.0
        epoch_t[0] += 1.0
        root.user = 8.5
        child.user = 1.4
        resources = monitor.end_window(start)

        # Existing legacy fields remain exact
        self.assertEqual(resources["gpu_used_start_mib"], 3800)
        self.assertEqual(resources["gpu_used_peak_mib"], 4250)
        self.assertEqual(resources["gpu_used_delta_mib"], 450)
        self.assertEqual(resources["process_rss_peak_mib"], 400.0)
        self.assertEqual(resources["process_tree_rss_peak_mib"], 520.0)
        self.assertEqual(resources["process_tree_rss_delta_mib"], 120.0)
        # Extended fields
        self.assertEqual(resources["gpu_used_end_mib"], 4250)
        tel = resources["telemetry_summary"]
        self.assertEqual(tel["sample_count"], 2)
        self.assertEqual(tel["gpu_util_pct"]["mean"], 92.0)
        self.assertEqual(tel["gpu_mem_util_pct"]["max"], 50.0)
        self.assertEqual(tel["gpu_power_w"]["max"], 265.5)
        self.assertEqual(tel["sys_cpu_pct"]["mean"], 30.0)
        self.assertEqual(tel["proc_cpu_pct"]["mean"], 250.0)
        self.assertEqual(tel["proc_cpu_pct"]["max"], 300.0)
        self.assertEqual(len(monitor.last_window_samples()), 2)

    def test_resource_monitor_handles_unavailable_gpu_and_na_fields(self):
        clock_t = [0.0]
        root = _FakeProcess(100, rss_mib=256.0, user=1.0, system=0.0, created=100.0)
        rows = iter([None, ["4096", "[N/A]", "[Not Supported]", "N/A"]])
        sys_cpus = iter([0.0, 12.5])

        monitor = ResourceMonitor(
            gpu_query=lambda _fields: next(rows),
            process=root,
            sys_cpu_fn=lambda interval=None: next(sys_cpus),
            clock=lambda: clock_t[0],
            wall_clock=lambda: 1_700_000_000.0 + clock_t[0],
        )
        start = monitor.begin_window()
        clock_t[0] += 0.5
        root.user = 1.5
        resources = monitor.end_window(start)

        self.assertIsNone(resources["gpu_used_start_mib"])
        self.assertEqual(resources["gpu_used_peak_mib"], 4096)
        self.assertIsNone(resources["gpu_used_delta_mib"])
        self.assertIsNone(resources["telemetry_summary"]["gpu_util_pct"]["mean"])
        self.assertIsNone(resources["telemetry_summary"]["gpu_power_w"]["mean"])
        self.assertEqual(resources["telemetry_summary"]["sys_cpu_pct"]["mean"], 12.5)
        self.assertEqual(resources["telemetry_summary"]["proc_cpu_pct"]["mean"], 100.0)

    def test_verify_pipeline_cli_args_unchanged(self):
        args = parse_verify_args(["--engine", "cuda", "--threads", "4", "--self-check"])
        self.assertEqual(args.engine, "cuda")
        self.assertEqual(args.threads, 4)
        self.assertTrue(args.self_check)

    def test_stage_report_includes_per_model_timings(self):
        saved_models = list(METRICS.models)
        try:
            METRICS.reset()
            METRICS.models.clear()
            METRICS.enabled = True
            METRICS.add("decode", 0.2)
            METRICS.add("swap", 0.8)
            METRICS.model_add("det_10g.onnx", "detect", "TensorRT-RTX", 0.1, "TensorRT-RTX", "TensorRT-RTX")
            METRICS.model_add("hyperswap_zero_256.onnx", "swap", "TensorRT-RTX", 0.6, "TensorRT-RTX", "TensorRT-RTX")
            METRICS.enabled = False
            report = stage_report(frame_count=100)
        finally:
            METRICS.reset()
            METRICS.models[:] = saved_models

        self.assertEqual(report["stages"]["decode"]["ms_per_frame"], 2.0)
        self.assertEqual(report["stages"]["detect"]["ms_per_frame"], 1.0)
        self.assertEqual(report["stages"]["swap"]["ms_per_frame"], 8.0)
        self.assertEqual(report["summed_stage_ms_per_frame"], 11.0)
        self.assertEqual(report["models"]["det_10g.onnx"]["ms_per_frame"], 1.0)
        self.assertEqual(report["models"]["hyperswap_zero_256.onnx"]["ms_per_frame"], 6.0)
        self.assertEqual(report["summed_model_ms_per_frame"], 7.0)


class BenchSoakTests(unittest.TestCase):
    def test_soak_cli_args(self):
        args = parse_soak_args([
            "--video", "clip.mp4",
            "--face", "face.jpg",
            "--engine", "cuda",
            "--threads", "6",
            "--splice", "off",
            "--max-frames", "600",
            "--output", "out.json",
        ])
        self.assertEqual(args.video, Path("clip.mp4"))
        self.assertEqual(args.face, Path("face.jpg"))
        self.assertEqual(args.engine, "cuda")
        self.assertEqual(args.threads, 6)
        self.assertEqual(args.splice, "off")
        self.assertEqual(args.max_frames, 600)
        self.assertEqual(args.output, Path("out.json"))

    def test_stage_timer_handles_segments_and_finalize_alias(self):
        now = [0.0]
        timer = StageTimer(clock=lambda: now[0])
        timer.on_stage("scan", "running")
        now[0] = 3.5
        timer.on_stage("scan", "done")
        timer.on_stage("prepass", "running")
        timer.on_stage("swap", "running")
        now[0] = 5.0
        timer.on_stage("prepass", "done")
        now[0] = 9.0
        timer.on_stage("swap", "done")
        timer.on_stage("finalize", "running")
        now[0] = 11.25
        totals = timer.finish()

        self.assertEqual(totals, {"scan": 3.5, "prepass": 1.5, "swap": 5.5, "splice": 2.25})
        self.assertEqual(timer.states()["splice"], "done")

    def test_vram_trend_distinguishes_warmup_from_leak(self):
        warmup = [
            {"t_s": 0.0, "gpu_used_mib": 3000},
            {"t_s": 10.0, "gpu_used_mib": 4100},
            {"t_s": 20.0, "gpu_used_mib": 4120},
            {"t_s": 30.0, "gpu_used_mib": 4115},
            {"t_s": 40.0, "gpu_used_mib": 4125},
        ]
        wt = analyze_vram_trend(warmup)
        self.assertFalse(wt["leak_suspected"])
        self.assertEqual(wt["start_to_mid_delta_mib"], 1120.0)
        self.assertEqual(wt["mid_to_end_delta_mib"], 5.0)

        leaking = [{"t_s": float(i * 60), "gpu_used_mib": 4000 + i * 300} for i in range(5)]
        lt = analyze_vram_trend(leaking)
        self.assertTrue(lt["leak_suspected"])
        self.assertEqual(lt["start_mib"], 4000.0)
        self.assertEqual(lt["mid_mib"], 4600.0)
        self.assertEqual(lt["end_mib"], 5200.0)
        self.assertEqual(lt["mid_to_end_delta_mib"], 600.0)
        self.assertEqual(lt["slope_mib_per_minute"], 300.0)

    def test_build_soak_report_roundtrip(self):
        samples = [
            {"t_s": 0.0, "gpu_used_mib": 4000, "gpu_util_pct": 85.0, "gpu_mem_util_pct": 40.0,
             "gpu_power_w": 220.0, "sys_cpu_pct": 20.0, "proc_cpu_pct": 210.0},
            {"t_s": 60.0, "gpu_used_mib": 4020, "gpu_util_pct": 95.0, "gpu_mem_util_pct": 45.0,
             "gpu_power_w": 250.0, "sys_cpu_pct": 30.0, "proc_cpu_pct": 290.0},
        ]
        report = build_soak_report(
            wall_seconds=100.0,
            frames_processed=5000,
            video_total_frames=7819,
            video_fps=25.0,
            stage_wall_seconds={"scan": 10.0, "prepass": 12.0, "swap": 75.0, "splice": 3.0},
            stage_states={"scan": "done", "prepass": "done", "swap": "done", "splice": "done"},
            stage_measurements={"stages": {}, "models": {}, "summed_stage_ms_per_frame": 80.0,
                                "summed_model_ms_per_frame": 50.0},
            resources={"gpu_used_start_mib": 4000, "gpu_used_peak_mib": 4050, "gpu_used_end_mib": 4020,
                       "gpu_used_delta_mib": 50, "process_rss_peak_mib": 800.0,
                       "process_tree_rss_peak_mib": 950.0, "process_tree_rss_delta_mib": 150.0},
            time_series=samples,
            splice_info={"mode": "auto", "copied_frames": 500, "encoded_frames": 4500, "ai_frames": 4400},
            metadata={"engine": "tensorrt", "threads_requested": 5, "failed_frames": 0},
            safety={"trt_cache_unchanged": True, "models_unchanged": True, "models_junction_removed": True},
        )
        decoded = json.loads(json.dumps(report))
        self.assertEqual(decoded["end_to_end_fps"], 50.0)
        self.assertEqual(decoded["projected_50k_minutes"], 16.67)
        self.assertEqual(decoded["projected_55k_minutes"], 18.33)
        self.assertFalse(decoded["vram_trend"]["leak_suspected"])
        self.assertEqual(len(format_soak_summary(decoded)), 4)


if __name__ == "__main__":
    unittest.main()
