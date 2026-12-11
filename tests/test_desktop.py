import csv
import ctypes as ct
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))
from ad3 import AD3
from experiment import Experiment


class FakeFunction:
    def __init__(self, library, name):
        self.library, self.name = library, name

    def __call__(self, *args):
        lib, name = self.library, self.name
        lib.calls.append((name, args))
        if name == "FDwfEnum": args[1]._obj.value = 1
        elif name == "FDwfEnumDeviceName": args[1].value = b"Analog Discovery 3"
        elif name == "FDwfEnumSN": args[1].value = b"TEST-NOT-HARDWARE"
        elif name == "FDwfGetVersion": args[0].value = b"test"
        elif name == "FDwfDeviceOpen": args[1]._obj.value = 1
        elif name == "FDwfAnalogImpedanceStatus": args[1]._obj.value = lib.state
        elif name == "FDwfAnalogImpedanceStatusMeasure":
            args[2]._obj.value = 1000 if args[1] == 2 else -100
        elif name.endswith("FrequencyGet"): args[1]._obj.value = 10000
        elif name.endswith("ReferenceGet"): args[1]._obj.value = 1000
        elif name.endswith("AmplitudeGet"): args[1]._obj.value = 0.5
        return 1


class FakeLibrary:
    def __init__(self):
        self.calls, self.functions, self.state = [], {}, 2

    def __getattr__(self, name):
        if name not in self.functions:
            self.functions[name] = FakeFunction(self, name)
        return self.functions[name]


class FakeStage:
    def __init__(self):
        self.data = dict(ms=10000, sample_ms=9900, raw=50.0, temp=50.0, target=50.0,
                         heat=0.0, fan=100, state="HOLD", fault="NONE", cycles=0,
                         ready=True, stable=True, quiet=False, ic=6675, dwell_s=0)
        self.commands = []

    def status(self): return dict(self.data)

    def command(self, command):
        self.commands.append(command)
        if command.startswith("MEASURE"):
            self.data["quiet"] = command.endswith("1")


class FakeAD3:
    def __init__(self, stage, drift=False, fail=False):
        self.stage, self.drift, self.fail = stage, drift, fail
        self.stops = 0

    def configure(self, *_): pass

    def stop(self): self.stops += 1

    def point(self, frequency, averages, checkpoint):
        checkpoint()
        if self.fail: raise RuntimeError("Test SDK failure")
        if self.drift: self.stage.data["temp"] = self.stage.data["raw"] = 60
        return dict(frequency_hz=frequency, z_real_ohm=1000, z_imag_ohm=-100,
                    z_magnitude_ohm=1004.987562, phase_deg=-5.710593,
                    reference_ohm=1000, excitation_v_peak=0.5)


class Tests(unittest.TestCase):
    def test_adapter_mode_and_complex_impedance(self):
        lib = FakeLibrary()
        with patch("ad3.ct.CDLL", return_value=lib):
            ad3 = AD3("fake")
            info = ad3.open()
            ad3.configure(1000, 0.5, 32)
            z = ad3.point(10000, 3, lambda: None)
            ad3.close()
        self.assertEqual(info["serial"], "TEST-NOT-HARDWARE")
        self.assertIn(("FDwfAnalogImpedanceModeSet", (ct.c_int(1), 8))[0], [x[0] for x in lib.calls])
        mode_call = next(args for name, args in lib.calls if name == "FDwfAnalogImpedanceModeSet")
        self.assertEqual(mode_call[1], 8)
        self.assertAlmostEqual(z["z_magnitude_ohm"], (1000**2 + 100**2)**0.5)
        self.assertLess(z["phase_deg"], 0)
        self.assertEqual(sum(name == "FDwfAnalogImpedanceConfigure" and args[1] == 1
                             for name, args in lib.calls), 3)

    def test_point_timeout(self):
        lib = FakeLibrary(); lib.state = 1
        with patch("ad3.ct.CDLL", return_value=lib):
            ad3 = AD3("fake")
            with self.assertRaises(TimeoutError):
                ad3.point(10000, 1, lambda: None, timeout=0)

    def engine(self, folder):
        engine = Experiment.__new__(Experiment)
        engine.stage = FakeStage()
        engine.session = Path(folder)
        engine.command_lock = threading.Lock()
        engine.data_lock = threading.Lock()
        engine.cancel = threading.Event()
        engine.publish = lambda *_: None
        engine.device_info = {"device": "TEST ONLY"}
        engine.latest = engine.stage.data
        engine.latest_at = time.monotonic()
        engine._wait_stable = lambda *args, **kwargs: None
        return engine

    def settings(self):
        return dict(sensor="TEST", reference=1000, amplitude=0.5, periods=32,
                    start=10000, stop=20000, points=2, spacing="Linear", averages=1, tolerance=1)

    def test_completed_sweep_logs_temperature_and_has_no_partial(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.engine(folder)
            engine._sweep(FakeAD3(engine.stage), self.settings(), 50, "hold", 0)
            files = list(Path(folder).glob("*.csv"))
            self.assertEqual(len(files), 1)
            self.assertFalse(files[0].name.endswith(".partial.csv"))
            with files[0].open() as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(len(rows), 2)
            self.assertEqual(float(rows[0]["temp_before_c"]), 50)
            self.assertEqual(int(rows[0]["sample_before_ms"]), 9900)
            self.assertFalse(engine.stage.data["quiet"])
            self.assertTrue(json.loads(next(Path(folder).glob("*.json")).read_text())["complete"])

    def test_drift_keeps_partial_and_no_invalid_point(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.engine(folder)
            ad3 = FakeAD3(engine.stage, drift=True)
            with self.assertRaises(RuntimeError):
                engine._sweep(ad3, self.settings(), 50, "hold", 0)
            path = next(Path(folder).glob("*.partial.csv"))
            with path.open() as file:
                self.assertEqual(list(csv.DictReader(file)), [])
            self.assertFalse(engine.stage.data["quiet"])
            self.assertFalse(json.loads(next(Path(folder).glob("*.json")).read_text())["complete"])

    def test_sdk_failure_releases_measurement_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.engine(folder)
            with self.assertRaises(RuntimeError):
                engine._sweep(FakeAD3(engine.stage, fail=True), self.settings(), 50, "hold", 0)
            self.assertFalse(engine.stage.data["quiet"])
            self.assertEqual(len(list(Path(folder).glob("*.partial.csv"))), 1)

    def test_stop_cannot_be_followed_by_rearming_command(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.engine(folder)
            engine.stop()
            with self.assertRaises(InterruptedError): engine.command("HOLD 50")
            self.assertEqual(engine.stage.commands[-1], "STOP")

    def test_stale_telemetry_blocks_acquisition(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.engine(folder)
            engine.latest_at -= 2
            with self.assertRaises(RuntimeError): engine.status()


if __name__ == "__main__":
    unittest.main()
