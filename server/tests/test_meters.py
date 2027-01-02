"""Meters: the graphics card through a stand-in for NVIDIA's library, the processor and memory through psutil."""
import shutil
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path

from server.gpumem import adapter_of, pid_of
from server.meters import GB, NAMES, Meters


class FakeCard:
    """Stands in for NVIDIA's library with one card of fixed numbers. It counts its calls. `init` is the return code
    of the start-up call, `refuse` names readings the card turns down with a code, and `fail_after` makes the card
    raise from its utilisation call after that many calls, as a card that has gone away would."""

    def __init__(self, init=0, refuse=(), fail_after=None):
        self.calls, self.init, self.refuse, self.fail_after = Counter(), init, set(refuse), fail_after
        self.util = 42

    def nvmlInit(self):
        self.calls["init"] += 1
        return self.init

    def nvmlDeviceGetHandleByIndex(self, index, pointer):
        pointer.contents.value = 7
        return 0

    def nvmlDeviceGetName(self, handle, buffer, length):
        buffer.value = b"NVIDIA GeForce RTX 4070"
        return 0

    def nvmlDeviceGetUtilizationRates(self, handle, pointer):
        self.calls["util"] += 1
        if self.fail_after is not None and self.calls["util"] > self.fail_after:
            raise OSError("the card has gone")
        pointer.contents.gpu = self.util
        return 0

    def nvmlDeviceGetTemperature(self, handle, sensor, pointer):
        if "temp" in self.refuse:
            return 3    # NVML_ERROR_NOT_SUPPORTED
        pointer.contents.value = 61
        return 0

    def nvmlDeviceGetPowerUsage(self, handle, pointer):
        pointer.contents.value = 142500     # milliwatts
        return 0

    def nvmlDeviceGetMemoryInfo(self, handle, pointer):
        pointer.contents.total = 12 * GB
        pointer.contents.used = int(9.1 * GB)
        pointer.contents.free = 12 * GB - int(9.1 * GB)
        return 0


class Clock:
    """A clock the test moves by hand."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make(card=None, folder=None, clock=None):
    card = card or FakeCard()
    return Meters(folder, load=lambda: card, clock=clock or Clock())


def missing(calls):
    def load():
        calls.append(1)
        raise OSError("no NVIDIA library here")
    return load


class MetersTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_card_numbers(self):
        r = make(folder=self.folder).read()
        self.assertEqual(set(r), set(NAMES))
        self.assertEqual(r["gpu_name"], "NVIDIA GeForce RTX 4070")
        self.assertEqual((r["gpu"], r["gpu_temp"], r["gpu_watts"]), (42.0, 61.0, 142.5))
        self.assertEqual((r["vram_used"], r["vram_total"]), (9.1, 12.0))

    def test_processor_memory_and_free_space(self):
        r = make(folder=self.folder).read()
        self.assertIsInstance(r["cpu"], float)
        self.assertGreater(r["ram_total"], 0)
        self.assertLessEqual(r["ram_used"], r["ram_total"])
        self.assertGreater(r["disk_free"], 0)

    def test_reads_the_hardware_at_most_once_a_second(self):
        clock, card = Clock(), FakeCard()
        m = make(card, clock=clock)
        for now in (0.0, 0.5, 0.99):
            clock.now = now
            m.read()
        self.assertEqual(card.calls["util"], 1)
        clock.now = 1.0
        m.read()
        self.assertEqual(card.calls["util"], 2)

    def test_history_keeps_the_last_240_card_readings(self):
        clock, card = Clock(), FakeCard()
        m = make(card, clock=clock)
        for i in range(300):
            card.util, clock.now = i % 100, float(i)
            m.read()
        self.assertEqual(m.gpu_history, [float(i % 100) for i in range(60, 300)])

    def test_missing_library_gives_none_and_is_not_tried_again(self):
        calls, clock = [], Clock()
        m = Meters(self.folder, load=missing(calls), clock=clock)
        for now in range(5):
            clock.now = float(now)
            r = m.read()
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(r[key] is None for key in ("gpu", "gpu_temp", "gpu_watts", "vram_used", "vram_total", "gpu_name")))
        self.assertIsNotNone(r["cpu"])      # the processor and memory do not depend on the card

    def test_refused_start_gives_none_and_no_readings(self):
        card = FakeCard(init=9)
        r = make(card, folder=self.folder).read()
        self.assertIsNone(r["gpu"])
        self.assertEqual(card.calls["util"], 0)

    def test_a_refused_reading_leaves_only_that_number_out(self):
        r = make(FakeCard(refuse={"temp"}), folder=self.folder).read()
        self.assertIsNone(r["gpu_temp"])
        self.assertEqual(r["gpu"], 42.0)

    def test_a_card_that_goes_away_is_given_up_without_an_error(self):
        clock, card = Clock(), FakeCard(fail_after=1)
        m = make(card, clock=clock)
        for now in range(4):
            clock.now = float(now)
            r = m.read()
        self.assertEqual(card.calls["util"], 2)     # the failing call is the last one ever made
        self.assertIsNone(r["gpu"])
        self.assertIsNone(r["gpu_name"])

    def test_free_space_for_a_folder_that_does_not_exist_yet(self):
        r = make(folder=str(Path(self.folder) / "not made yet" / "deeper")).read()
        self.assertGreater(r["disk_free"], 0)
        self.assertIsNone(make(folder=None).read()["disk_free"])

    def test_real_library_never_raises(self):
        r = Meters(self.folder).read()
        self.assertEqual(set(r), set(NAMES))

    def test_read_is_cheap(self):
        m = make(folder=self.folder)
        m.read()
        start = time.perf_counter()
        for _ in range(2000):
            m.read()
        cached = (time.perf_counter() - start) / 2000
        self.assertLess(cached, 0.005, f"a cached read took {cached * 1000:.3f} ms")

        clock = Clock()
        m = make(folder=self.folder, clock=clock)
        start = time.perf_counter()
        for now in range(20):
            clock.now = float(now)
            m.read()
        sampled = (time.perf_counter() - start) / 20
        self.assertLess(sampled, 0.005, f"a real sample took {sampled * 1000:.2f} ms")


class CardMemoryTest(unittest.TestCase):
    def test_only_the_measured_cards_memory_is_counted(self):
        adapter = "luid_0x00000000_0x00016267"
        self.assertEqual(pid_of("pid_42_luid_0x00000000_0x00016267_phys_0", adapter), 42)
        self.assertIsNone(pid_of("pid_42_luid_0x00000000_0x00018FF0_phys_0", adapter))
        self.assertEqual(pid_of("pid_42_luid_0x00000000_0x00018FF0_phys_0"), 42)    # the card is not known
        self.assertIsNone(adapter_of(None))


if __name__ == "__main__":
    unittest.main()
