"""Laptop coordination: UNO Q via USB forwarding, AD3 via WaveForms SDK."""
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time
from urllib.request import Request, urlopen

from ad3 import AD3


class Stage:
    def __init__(self, url="http://127.0.0.1:7000", token=None):
        self.url = url.rstrip("/")
        self.token = token if token is not None else json.loads(
            (Path(__file__).resolve().parents[1] / "connection.json").read_text())["token"]
        self.lock = threading.Lock()

    def request(self, endpoint, data=None):
        encoded = None if data is None else json.dumps(data).encode()
        req = Request(self.url + endpoint, data=encoded,
                      headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.token})
        with self.lock, urlopen(req, timeout=3) as response:
            return json.load(response)

    def status(self):
        return self.request("/status")

    def command(self, command):
        result = self.request("/command", {"command": command})
        if not result.get("ok"):
            raise RuntimeError(result.get("message", result.get("error", "Command rejected")))


class Experiment:
    def __init__(self, stage, output, publish):
        self.stage, self.output, self.publish = stage, Path(output), publish
        self.cancel = threading.Event()
        self.monitor_stop = threading.Event()
        self.latest = None
        self.latest_at = 0
        self.data_lock = threading.Lock()
        self.command_lock = threading.Lock()
        self.thread = None
        self.device_info = None
        self.session = self.output / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.session.mkdir(parents=True, exist_ok=False)
        self.monitor = threading.Thread(target=self._monitor, daemon=True)
        self.monitor.start()

    def _monitor(self):
        fields = ["utc", "ms", "sample_ms", "raw", "temp", "target", "heat", "fan", "state", "fault",
                  "cycles", "dwell_s", "ready", "ic", "stable", "quiet"]
        try:
            with (self.session / "temperature.csv").open("w", newline="") as file:
                writer = csv.DictWriter(file, fields)
                writer.writeheader()
                while not self.monitor_stop.is_set():
                    try:
                        status = self.stage.status()
                        with self.data_lock:
                            self.latest, self.latest_at = status, time.monotonic()
                        writer.writerow({**status, "utc": datetime.now(timezone.utc).isoformat()})
                        file.flush()
                        self.publish("status", status)
                    except Exception as error:
                        with self.data_lock:
                            self.latest = None
                        self.publish("connection", str(error))
                    self.monitor_stop.wait(0.4)
        except Exception as error:
            self.publish("error", f"Temperature logging failed: {error}")
            self.stop()

    def status(self):
        with self.data_lock:
            status, age = self.latest, time.monotonic() - self.latest_at
        if status is None or age > 1.5:
            raise RuntimeError("UNO Q temperature telemetry is stale")
        if status["state"] == "FAULT":
            raise RuntimeError("UNO Q fault: " + status["fault"])
        if not status.get("ready"):
            raise RuntimeError("Probe is not ready")
        return status

    def check(self):
        if self.cancel.is_set():
            raise InterruptedError("Stopped by user")
        return self.status()

    def command(self, text):
        with self.command_lock:
            if self.cancel.is_set() and text not in {"STOP", "MEASURE 0"}:
                raise InterruptedError("Stopped by user")
            self.stage.command(text)

    def start(self, settings, cycle):
        if self.thread and self.thread.is_alive():
            raise RuntimeError("A run is already active")
        self.cancel.clear()
        self.thread = threading.Thread(target=self._run, args=(dict(settings), cycle), daemon=True)
        self.thread.start()

    def _wait_stable(self, target, tolerance, states, timeout=2700):
        deadline = time.monotonic() + timeout
        since = None
        while time.monotonic() < deadline:
            status = self.check()
            temp = status["temp"]
            raw = status["raw"]
            # Both filtered and raw values must be in band for five seconds.
            if status["state"] in states and status["stable"] and temp is not None and raw is not None and \
                    abs(temp - target) <= tolerance and abs(raw - target) <= tolerance:
                if since is None:
                    since = time.monotonic()
                if time.monotonic() - since >= 5:
                    return
            else:
                since = None
            self.cancel.wait(0.2)
        raise TimeoutError("Temperature did not settle before the phase timeout")

    def _sweep(self, ad3, settings, target, label, number):
        name = f"{settings['sensor']}_{number:04d}_{label}_{target:g}C_{datetime.now():%H%M%S_%f}"
        path = self.session / (name + ".partial.csv")
        meta = self.session / (name + ".json")
        metadata = {"settings": settings, "target_c": target, "phase": label,
                    "cycle": number, "device": self.device_info, "complete": False,
                    "started_utc": datetime.now(timezone.utc).isoformat(),
                    "compensation": "none; verify fixture using a known load before research acquisition"}
        rows = 0
        try:
            ad3.configure(settings["reference"], settings["amplitude"], settings["periods"])
            with path.open("x", newline="") as file:
                fields = ["utc", "sensor", "cycle", "phase", "target_c", "temp_before_c", "temp_after_c",
                          "raw_before_c", "raw_after_c", "uno_before_ms", "uno_after_ms",
                          "sample_before_ms", "sample_after_ms",
                          "frequency_hz", "z_real_ohm", "z_imag_ohm", "z_magnitude_ohm", "phase_deg",
                          "reference_ohm", "excitation_v_peak"]
                writer = csv.DictWriter(file, fields)
                writer.writeheader()
                frequencies = [settings["start"] + i * (settings["stop"] - settings["start"]) /
                               (settings["points"] - 1) for i in range(settings["points"])]
                if settings["spacing"] == "Log":
                    frequencies = [settings["start"] * (settings["stop"] / settings["start"]) **
                                   (i / (settings["points"] - 1)) for i in range(settings["points"])]
                for index, frequency in enumerate(frequencies):
                    for attempt in range(4):
                        status = self.check()
                        if index % 25 == 0 or not status["quiet"] or abs(status["temp"] - target) > settings["tolerance"] * 0.6:
                            ad3.stop()
                            self.command("MEASURE 0")
                            self._wait_stable(target, settings["tolerance"] * 0.6,
                                              {"HOLD", "HIGH_READY", "LOW_READY"})
                            self.command("MEASURE 1")
                            self.cancel.wait(0.2)

                        before = self.stage.status()
                        def checkpoint():
                            s = self.check()
                            if not s["quiet"] or s["heat"] != 0:
                                # Monitor can lag the command; query once before rejecting.
                                s = self.stage.status()
                                if not s["quiet"] or s["heat"] != 0:
                                    raise RuntimeError("Peltier switching was not suspended")
                        checkpoint()
                        point = ad3.point(frequency, settings["averages"], checkpoint)
                        after = self.stage.status()
                        valid = all(s["quiet"] and s["heat"] == 0 and s["ready"] and s["fault"] == "NONE" and
                                    s["temp"] is not None and s["raw"] is not None and
                                    abs(s["temp"] - target) <= settings["tolerance"] and
                                    abs(s["raw"] - target) <= settings["tolerance"]
                                    for s in (before, after))
                        if valid:
                            break
                        self.command("MEASURE 0")
                        if attempt == 3:
                            raise RuntimeError("Temperature drifted outside tolerance during acquisition")
                    writer.writerow({**point, "utc": datetime.now(timezone.utc).isoformat(),
                                     "sensor": settings["sensor"], "cycle": number, "phase": label,
                                     "target_c": target, "temp_before_c": before["temp"],
                                     "temp_after_c": after["temp"], "raw_before_c": before["raw"],
                                     "raw_after_c": after["raw"], "uno_before_ms": before["ms"],
                                     "uno_after_ms": after["ms"], "sample_before_ms": before["sample_ms"],
                                     "sample_after_ms": after["sample_ms"]})
                    file.flush()
                    rows += 1
                    self.publish("point", {**point, "index": index + 1, "total": len(frequencies), "name": name})
            metadata["complete"] = True
            path.rename(self.session / (name + ".csv"))
            self.publish("message", "Saved " + name + ".csv")
        except Exception as error:
            metadata["error"] = str(error)
            raise
        finally:
            metadata["points_saved"] = rows
            metadata["finished_utc"] = datetime.now(timezone.utc).isoformat()
            meta.write_text(json.dumps(metadata, indent=2, allow_nan=False), encoding="utf-8")
            try:
                ad3.stop()
            finally:
                self.command("MEASURE 0")

    def _run(self, s, cycle):
        ad3 = None
        try:
            self.status()
            (self.session / "run_settings.json").write_text(
                json.dumps({"settings": s, "mode": "cycle" if cycle else "hold",
                            "started_utc": datetime.now(timezone.utc).isoformat()}, indent=2), encoding="utf-8")
            ad3 = AD3()
            self.device_info = ad3.open()
            self.command("STOP")
            # Reject invalid acquisition settings before heating starts.
            ad3.configure(s["reference"], s["amplitude"], s["periods"])
            self.command(f"TUNE {s['kp']} {s['ki']} {s['power']} {s['ramp']} {s['tolerance']}")
            self.command(f"FAN {s['fan']}")
            if cycle:
                self.command(f"CYCLE {s['low']} {s['high']} {s['low_dwell']} {s['high_dwell']} "
                                   f"{s['cycles']} {s['ramp']} {s['tolerance']}")
                seen = set()
                while True:
                    status = self.check()
                    if status["state"] == "DONE":
                        break
                    if status["state"] in {"HIGH_READY", "LOW_READY"}:
                        key = (status["cycles"], status["state"])
                        if key not in seen:
                            high = status["state"] == "HIGH_READY"
                            target = s["high"] if high else s["low"]
                            self._wait_stable(target, s["tolerance"], {status["state"]})
                            self._sweep(ad3, s, target, "high" if high else "low", status["cycles"] + 1)
                            self.command("ADVANCE")
                            seen.add(key)
                    self.cancel.wait(0.2)
            else:
                self.command(f"HOLD {s['high']}")
                self._wait_stable(s["high"], s["tolerance"], {"HOLD"})
                self._sweep(ad3, s, s["high"], "hold", 0)
            self.publish("message", "Run complete")
        except Exception as error:
            self.publish("error", str(error))
        finally:
            # Shut heat off first, even if AD3 cleanup subsequently fails.
            try:
                self.command("STOP")
            except Exception as error:
                self.publish("error", "Could not send STOP: " + str(error))
            if ad3 is not None:
                try:
                    ad3.close()
                except Exception as error:
                    self.publish("error", "AD3 cleanup: " + str(error))
            self.publish("finished", None)

    def stop(self):
        try:
            with self.command_lock:
                self.cancel.set()
                self.stage.command("STOP")
        except Exception as error:
            self.publish("error", str(error))

    def close(self):
        self.stop()
        self.monitor_stop.set()
