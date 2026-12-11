# UNO Q temperature stage and AD3 acquisition

The laptop runs the Python GUI and controls the AD3 through Digilent's WaveForms
SDK. The UNO Q MCU reads the probe, controls heater power, generates the fan's
25 kHz open-drain signal, and runs the temperature cycle. A small Python service
on UNO Q Linux connects the laptop to the MCU using Arduino RouterBridge.
Both USB devices stay separately connected to the laptop.

## Pin assignment

| Connection | UNO Q MCU header |
|---|---|
| Thermocouple module DO / SO | D4 |
| Thermocouple module CS | D5 |
| Thermocouple module CLK / SCK | D6 |
| Thermocouple module VCC / GND | 3V3 / GND |
| Peltier MOSFET signal | D9 |
| MOSFET signal ground | GND |
| Intel fan blue PWM | D3 |

These probe pins match the supplied sample. If your existing probe wiring uses
different pins, change THERMO_DO, THERMO_CS, THERMO_CLK in sketch.ino accordingly.
The fan remains powered by 12 V, with its black wire on PSU negative. MOSFET VIN-
and UNO Q GND share that negative reference. The green fan tach wire is unused;
the program commands fan duty but cannot confirm RPM or detect a stopped fan.

Match STAGE_THERMOCOUPLE_IC in sketch.ino to the chip actually on your board.
The default is **31855**, matching your confirmed MAX31855 board and K-type probe.
Select **6675** only if you replace it with a MAX6675 module.
These chips are not interchangeable. The driver reads their documented frames
directly, so no MAX6675/MAX31855 library is needed. MAX6675 cannot report cold-end
shorts like MAX31855; neither can prove a probe remains mechanically attached.

## Install and launch

1. In **Arduino IDE**, open sketch/sketch.ino and select **Arduino UNO Q**.
   StageControl.h must remain beside the sketch in the same folder.
2. Install Arduino Zephyr Boards 0.56.0 in Boards Manager and
   Arduino_RouterBridge 0.4.2 with its dependencies in Library Manager (these are
   the versions tested here). Verify chip selection and probe pins in sketch.ino.
3. With Peltier power disconnected, upload the sketch using Arduino IDE. No App
   Lab application is needed. The launcher transfers the pure Python MessagePack
   dependency to UNO Q Linux automatically; no sudo access is needed.
   Readings should agree with an independent
   thermometer before heater operation. A disconnected probe latches a fault;
   reconnect it, wait for valid readings, then use Reset fault.
4. Install WaveForms including its SDK on the laptop. Close WaveForms before the
   GUI opens the AD3. Install GUI dependencies:

   ```powershell
   python -m pip install -r .\desktop\requirements.txt
   ```

5. Connect both devices by USB and run:

   ```powershell
   .\run_gui.ps1
   ```

   If PowerShell blocks local scripts, use a one-time process override:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\run_gui.ps1
   ```

   The launcher copies and starts the small Python helper on UNO Q Linux and
   forwards laptop localhost:7000 to its loopback port using ADB. It does not
   flash firmware, install packages, or start heating. If multiple Android/
   UNO devices are attached, add `-AdbSerial <UNO-Q-serial>`. Allow the board's USB
   debugging connection if requested. The launcher selects a laptop Python with
   `msgpack`, `matplotlib`, and `tkinter` installed, even when a Conda environment
   is active. Use `-PythonPath C:\path\to\python.exe` to select one explicitly.
   The helper uses the system's
   /var/run/arduino-router.sock; it does not take over Serial1 or /dev/ttyHS1.
   The launcher creates a private connection.json token on first run. Do not commit it.
   Every request requires the token, and the service listens on loopback only.
   Rerun the launcher after a board reboot. Helper logs are on UNO Q at
   /tmp/uno_q_stage/bridge.log. Stop any previous App Lab stage app first.
6. Click Connect. Check temperature and chip type. Apply a modest initial target
   and verify that the platform heats in the wired polarity. Start with the
   conservative 40% heater-power cap. The PI gains are starting values, not tuned
   or calibrated values for your thermal stack.

To inspect the Python GUI without accessing either instrument:

```powershell
.\run_gui.ps1 -Preview
```

If dwf.dll is not found, set DWF_LIBRARY to the full path of the matching 64-bit
SDK DLL. The program checks SDK calls and requires exactly one Analog Discovery 3.
It uses adapter mode 8 and records the selected reference resistance. No separate
wire connection between AD3 and UNO Q is needed.

## Experiment behavior

- Hold temperature runs the MCU regulator until Stop. Hold + sweep heats to the
  high/hold target, waits for stable readings, measures one spectrum, then stops.
- Cycle + sweeps performs heat -> high dwell -> high spectrum -> passive cooldown
  -> low dwell -> low spectrum. A cycle is counted only after both endpoints and
  their spectra finish. The GUI acknowledges each completed endpoint to the MCU.
- Dwell timing requires temperature within the configured band continuously;
  leaving that band restarts the dwell. The firmware first waits five seconds
  in band. Acquisition adds a further stability check of filtered and raw readings.
- Heating ramp is a commanded setpoint slope. The available heating power may
  limit the actual slope. Cooldown is passive and is not a programmed cooling ramp.
  A low target below the room's achievable temperature will time out.
- The MCU disables heater PWM during each measurement chunk. The AD3 measures
  complex impedance and the laptop records raw/filtered temperatures immediately
  before and after each point, including UNO Q sample-clock context. If drift
  occurs, the heater resumes between chunks, temperature settles, and acquisition
  continues. Repeated out-of-band points abort the sweep. No interpolation of
  temperature or fabricated impedance data is used.
- Defaults: 10 kHz-1 MHz, 2001 linearly spaced points, 0.5 V peak (1 Vpp), 32
  waveform periods and 3 independent complex readings averaged per point. Change
  these to match your measurement protocol. The initial reference is 1 kohm;
  select a suitable adapter resistance for the DUT and inspect signal quality.
- This version saves uncalibrated fixture measurements. It does not apply
  WaveForms GUI open/short compensation or import a previous GUI calibration.
  Check a known resistor and perform fixture characterization before treating
  results as calibrated research measurements. ADC resolution is not accuracy:
  thermocouple/module error and the plate-to-sensor gradient must be measured.

## Limits and recorded files

The current software caps targets at 60 C and trips at 65 C, using both raw and
offset-adjusted readings before filtering. Changing these constants is a hardware
qualification decision. Probe errors, stale readings, a GUI heartbeat gap over
6 seconds, unreachable setpoints, and a failed heat-rise check latch a fault and
turn the heater off. Fan duty is forced to 100% while cooling, measuring, stopped,
or faulted. Keep the laptop awake and the GUI open for the run. Faults require an
explicit reset; reconnection never automatically resumes heating.

Measurements go into measurements/<session>/ by default:

- temperature.csv: continuous temperature, target, heater duty, fan duty, state,
  cycle count, fault and measurement status.
- <sensor>_<cycle>_<phase>_<temperature>C.csv: completed impedance sweep, with
  frequency, real/imaginary/magnitude impedance, phase and point temperatures.
- Matching .json: settings, AD3 serial and SDK version, completion flag and errors.
- .partial.csv: an interrupted/failed spectrum, never silently labeled complete.
- run_settings.json: the current experiment configuration.

USB software cannot turn off a physically failed-short MOSFET, detect every
detached-probe condition, or guarantee shutdown if the MCU locks up. An independent
normally closed overtemperature cutoff in the Peltier power branch is needed for
unattended operation. Thermal paste is an interface material, not a mechanical
clamp. Temperature cycling is a stress exposure; it does not establish a direct
equivalence to a number of years of field aging.

## Verification

The control-state tests exercise actual C++ controller code on a host compiler.
Python tests exercise adapter SDK calls through a fake library, logging, and
acquisition abort paths. These are software tests, not electrical measurements.
The standalone helper tests additionally need `msgpack` on the laptop:

```powershell
python -m pip install msgpack
python -m unittest discover -s tests -p test_*.py -v
```

Both probe variants compile for UNO Q core 0.56.0; ten Python tests and the native
controller tests pass. USB deployment, fan waveforms, thermal response, and AD3
accuracy still require validation on the assembled hardware. Do not leave the
stage unattended on the basis of software tests.

Sources: [UNO Q pinout](https://docs.arduino.cc/resources/pinouts/ABX00162-full-pinout.pdf),
[Standalone Router RPC](https://docs.arduino.cc/tutorials/uno-q/routerbridge-multilanguage/),
[Arduino Bridge API](https://docs.arduino.cc/software/app-lab/bridge/bridge-api),
[Arduino core PWM implementation](https://github.com/arduino/ArduinoCore-zephyr/blob/main/cores/arduino/wiring_analog.cpp),
[Intel PWM fan specification](https://www.mikrocontroller.net/attachment/625147/intel-4wire-pwm-fans-specs.pdf),
[Digilent SDK reference](https://digilent.com/reference/_media/reference/software/waveforms/waveforms-sdk/waveformssdk_reference_manual.pdf).
