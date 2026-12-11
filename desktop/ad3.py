"""Digilent's AnalogImpedance instrument, with the relay-based analyzer adapter."""
import ctypes as ct
import ctypes.util
import math
import os
import time


class AD3:
    def __init__(self, library=None):
        self.handle = ct.c_int()
        candidates = [library, os.environ.get("DWF_LIBRARY"), ctypes.util.find_library("dwf")]
        for root in ("C:/Program Files (x86)", "C:/Program Files"):
            candidates += [f"{root}/Digilent/WaveFormsSDK/lib/x64/dwf.dll",
                           f"{root}/Digilent/WaveFormsSDK/lib/dwf.dll"]
        candidates += ["dwf.dll", "libdwf.so", "/Library/Frameworks/dwf.framework/dwf"]
        errors = []
        for path in filter(None, candidates):
            try:
                self.dwf = ct.CDLL(str(path))
                self.library_path = str(path)
                break
            except OSError as error:
                errors.append(str(error))
        else:
            raise RuntimeError("Install 64-bit WaveForms with its SDK, or set DWF_LIBRARY to dwf.dll. "
                               + errors[-1])
        signatures = {
            "FDwfDeviceOpen": [ct.c_int, ct.POINTER(ct.c_int)],
            "FDwfDeviceClose": [ct.c_int],
            "FDwfGetLastErrorMsg": [ct.c_char_p],
            "FDwfGetVersion": [ct.c_char_p],
            "FDwfEnum": [ct.c_int, ct.POINTER(ct.c_int)],
            "FDwfEnumDeviceName": [ct.c_int, ct.c_char_p],
            "FDwfEnumSN": [ct.c_int, ct.c_char_p],
            "FDwfAnalogImpedanceReset": [ct.c_int],
            "FDwfAnalogImpedanceModeSet": [ct.c_int, ct.c_int],
            "FDwfAnalogImpedanceReferenceSet": [ct.c_int, ct.c_double],
            "FDwfAnalogImpedanceReferenceGet": [ct.c_int, ct.POINTER(ct.c_double)],
            "FDwfAnalogImpedanceFrequencySet": [ct.c_int, ct.c_double],
            "FDwfAnalogImpedanceFrequencyGet": [ct.c_int, ct.POINTER(ct.c_double)],
            "FDwfAnalogImpedanceAmplitudeSet": [ct.c_int, ct.c_double],
            "FDwfAnalogImpedanceAmplitudeGet": [ct.c_int, ct.POINTER(ct.c_double)],
            "FDwfAnalogImpedanceOffsetSet": [ct.c_int, ct.c_double],
            "FDwfAnalogImpedancePeriodSet": [ct.c_int, ct.c_int],
            "FDwfAnalogImpedanceConfigure": [ct.c_int, ct.c_int],
            "FDwfAnalogImpedanceStatus": [ct.c_int, ct.POINTER(ct.c_ubyte)],
            "FDwfAnalogImpedanceStatusMeasure": [ct.c_int, ct.c_int, ct.POINTER(ct.c_double)],
        }
        for name, args in signatures.items():
            fn = getattr(self.dwf, name)
            fn.argtypes = args
            fn.restype = ct.c_int

    def call(self, name, *args):
        if not getattr(self.dwf, name)(*args):
            error = ct.create_string_buffer(512)
            self.dwf.FDwfGetLastErrorMsg(error)
            raise RuntimeError(f"{name}: {error.value.decode(errors='replace')}")

    def open(self):
        count = ct.c_int()
        self.call("FDwfEnum", 0, ct.byref(count))
        found = []
        for index in range(count.value):
            name, serial = ct.create_string_buffer(64), ct.create_string_buffer(64)
            self.call("FDwfEnumDeviceName", index, name)
            self.call("FDwfEnumSN", index, serial)
            if "Discovery3" in name.value.decode().replace(" ", ""):
                found.append((index, name.value.decode(), serial.value.decode()))
        if len(found) != 1:
            raise RuntimeError(f"Expected one AD3; found {len(found)}. Close WaveForms and check USB.")
        index, name, serial = found[0]
        self.call("FDwfDeviceOpen", index, ct.byref(self.handle))
        if not self.handle.value:
            raise RuntimeError("AD3 did not open")
        version = ct.create_string_buffer(64)
        self.call("FDwfGetVersion", version)
        return {"device": name, "serial": serial, "sdk": version.value.decode(),
                "library": self.library_path}

    def configure(self, reference, amplitude, periods):
        if reference not in (10, 100, 1000, 10000, 100000, 1000000):
            raise ValueError("Choose an adapter reference: 10, 100, 1k, 10k, 100k or 1M ohms")
        if not 0.01 <= amplitude <= 1 or not 1 <= periods <= 10000:
            raise ValueError("Invalid excitation amplitude or periods")
        self.call("FDwfAnalogImpedanceReset", self.handle)
        self.call("FDwfAnalogImpedanceModeSet", self.handle, 8)
        self.call("FDwfAnalogImpedanceReferenceSet", self.handle, reference)
        self.call("FDwfAnalogImpedanceAmplitudeSet", self.handle, amplitude)
        self.call("FDwfAnalogImpedanceOffsetSet", self.handle, 0)
        self.call("FDwfAnalogImpedancePeriodSet", self.handle, periods)

    def value(self, name):
        out = ct.c_double()
        self.call(name, self.handle, ct.byref(out))
        return out.value

    def point(self, frequency, averages, checkpoint, timeout=5):
        self.call("FDwfAnalogImpedanceFrequencySet", self.handle, frequency)
        values = []
        for _ in range(averages):
            checkpoint()
            self.call("FDwfAnalogImpedanceConfigure", self.handle, 1)
            deadline = time.monotonic() + timeout
            while True:
                checkpoint()
                state = ct.c_ubyte()
                self.call("FDwfAnalogImpedanceStatus", self.handle, ct.byref(state))
                if state.value == 2:  # DwfStateDone
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError("AD3 point acquisition timed out")
                time.sleep(0.005)
            r, x = ct.c_double(), ct.c_double()
            self.call("FDwfAnalogImpedanceStatusMeasure", self.handle, 2, ct.byref(r))
            self.call("FDwfAnalogImpedanceStatusMeasure", self.handle, 3, ct.byref(x))
            if not math.isfinite(r.value) or not math.isfinite(x.value):
                raise RuntimeError("AD3 returned a nonfinite impedance")
            values.append(complex(r.value, x.value))
        z = sum(values) / len(values)
        return {"frequency_hz": self.value("FDwfAnalogImpedanceFrequencyGet"),
                "z_real_ohm": z.real, "z_imag_ohm": z.imag, "z_magnitude_ohm": abs(z),
                "phase_deg": math.degrees(math.atan2(z.imag, z.real)),
                "reference_ohm": self.value("FDwfAnalogImpedanceReferenceGet"),
                "excitation_v_peak": self.value("FDwfAnalogImpedanceAmplitudeGet")}

    def stop(self):
        if self.handle.value:
            self.call("FDwfAnalogImpedanceConfigure", self.handle, 0)

    def close(self):
        if self.handle.value:
            try:
                self.stop()
            finally:
                self.dwf.FDwfDeviceClose(self.handle)
                self.handle = ct.c_int()
