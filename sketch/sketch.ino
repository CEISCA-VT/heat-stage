#include <Arduino.h>
#include <Arduino_RouterBridge.h>
#include <stm32u5xx_ll_gpio.h>
#include <cstdio>
#include <cstring>
#include "StageControl.h"

// Confirmed hardware: MAX31855K. The alternative MAX6675 driver remains available.
#ifndef STAGE_THERMOCOUPLE_IC
#define STAGE_THERMOCOUPLE_IC 31855
#endif
#if STAGE_THERMOCOUPLE_IC != 6675 && STAGE_THERMOCOUPLE_IC != 31855
#error "Select 6675 or 31855"
#endif

constexpr int THERMO_DO = 4, THERMO_CS = 5, THERMO_CLK = 6;
constexpr int HEATER_PIN = 9, FAN_PIN = 3;
constexpr uint32_t FAN_PERIOD_NS = 40000;  // 25 kHz, TIM3 channel 3 / PB0.
constexpr uint32_t HEATER_PERIOD_NS = 2000000;  // 500 Hz, TIM4 channel 3 / PB8.
const device* fanDevice = DEVICE_DT_GET(DT_NODELABEL(pwm3));
const device* heaterDevice = DEVICE_DT_GET(DT_NODELABEL(pwm4));
stage::Controller control;
bool pwmReady = false;
uint32_t nextSample = 0;
int previousFan = -1, previousHeat = -1;

uint32_t readFrame(int bits) {
  digitalWrite(THERMO_CS, LOW);
  delayMicroseconds(2);
  uint32_t frame = 0;
  for (int i = 0; i < bits; ++i) {
    digitalWrite(THERMO_CLK, HIGH); delayMicroseconds(2);
    frame = (frame << 1) | digitalRead(THERMO_DO);
    digitalWrite(THERMO_CLK, LOW); delayMicroseconds(2);
  }
  digitalWrite(THERMO_CS, HIGH);
  return frame;
}

void sampleProbe(uint32_t now) {
#if STAGE_THERMOCOUPLE_IC == 6675
  uint32_t frame = readFrame(16);
  bool ok = frame != 0 && frame != 0xffff && !(frame & 0x8006);
  float c = ((frame >> 3) & 0x0fff) * 0.25f;
#else
  uint32_t frame = readFrame(32);
  bool ok = frame != 0 && frame != 0xffffffff && !(frame & 0x0001000f);
  int32_t value = int32_t(frame >> 18);
  if (value & 0x2000) value -= 0x4000;
  float c = value * 0.25f;
#endif
  control.sample(c, ok, now);
}

void applyOutputs() {
  if (!pwmReady) { digitalWrite(HEATER_PIN, LOW); return; }
  int h = int(control.power * 100 + 0.5f);
  int f = control.fanDuty();
  if (h != previousHeat) {
    if (pwm_set(heaterDevice, 3, HEATER_PERIOD_NS,
                uint32_t(HEATER_PERIOD_NS * (h / 10000.0f)), 0) != 0) {
      control.trip("HEATER_PWM"); pinMode(HEATER_PIN, OUTPUT); digitalWrite(HEATER_PIN, LOW);
      pinMode(FAN_PIN, INPUT); pwmReady = false; return;
    }
    previousHeat = h;
  }
  if (f != previousFan) {
    if (pwm_set(fanDevice, 3, FAN_PERIOD_NS, FAN_PERIOD_NS * f / 100, 0) != 0) {
      control.trip("FAN_PWM"); pinMode(HEATER_PIN, OUTPUT); digitalWrite(HEATER_PIN, LOW);
      // Release the fan line so a compliant fan defaults to full speed.
      pinMode(FAN_PIN, INPUT); pwmReady = false; return;
    }
    previousFan = f;
  }
}

String command(String line) {
  uint32_t now = millis();
  line.trim();
  if (line.length() > 160) return "Command too long";
  const char* text = line.c_str();
  char extra;
  float a, b, c, d, e;
  int count, lowSec, highSec;
  if (line == "STOP") {
    control.stop(); applyOutputs(); return "OK";
  }
  if (line == "MEASURE 0") { control.measure(false, now); applyOutputs(); return "OK"; }
  if (line == "MEASURE 1") {
    bool ok = control.measure(true, now); applyOutputs();
    return ok ? "OK" : "Wait for stable HOLD/HIGH_READY/LOW_READY";
  }
  if (line == "ADVANCE") return control.advance(now) ? "OK" : "Not ready to advance";
  if (line == "RESET") return pwmReady && control.clear(now) ? "OK" : "Fault still active; check probe/hardware";
  if (!pwmReady) return "PWM hardware fault; restart only after checking wiring";
  if (sscanf(text, "HOLD %f %c", &a, &extra) == 1) {
    return control.hold(a, now) ? "OK" : "Cannot start: stop first, check probe and target (5-60 C)";
  }
  if (sscanf(text, "CYCLE %f %f %d %d %d %f %f %c", &a, &b, &lowSec, &highSec,
             &count, &c, &d, &extra) == 7) {
    if (lowSec < 0 || highSec < 0) return "Negative dwell";
    stage::Settings s = control.cfg;
    s.low = a; s.high = b; s.lowSeconds = lowSec; s.highSeconds = highSec;
    s.cycles = count; s.ramp = c; s.tolerance = d;
    return control.cycle(s, now) ? "OK" : "Invalid cycle settings, active run, or probe not ready";
  }
  if (sscanf(text, "FAN %f %c", &a, &extra) == 1) {
    if (!stage::finite(a) || a < 30 || a > 100) return "Fan duty must be 30-100 percent";
    control.cfg.fan = int(a); applyOutputs(); return "OK";
  }
  if (sscanf(text, "TUNE %f %f %f %f %f %c", &a, &b, &c, &d, &e, &extra) == 5) {
    if (control.running() || !stage::finite(a) || !stage::finite(b) || !stage::finite(c) ||
        !stage::finite(d) || !stage::finite(e) || a < 0 || a > 30 || b < 0 || b > 2 ||
        c < 5 || c > 100 || d < 0.1f || d > 10 || e < 0.25f || e > 2) return "Invalid tuning or active run";
    control.cfg.kp = a; control.cfg.ki = b; control.cfg.maxPower = c;
    control.cfg.ramp = d; control.cfg.tolerance = e; return "OK";
  }
  if (sscanf(text, "OFFSET %f %c", &a, &extra) == 1) {
    if (control.running() || !stage::finite(a) || std::fabs(a) > 10) return "Offset must be -10 to +10 C; stop first";
    control.offset = a; control.temperature = NAN; control.goodSamples = 0; return "OK";
  }
  return "Unknown or malformed command";
}

// This GUI poll renews the control lease. Closing the GUI stops heat within 6 s.
String status() {
  uint32_t now = millis(); control.linkAt = now;
  char out[250], raw[20], temp[20], set[20];
  if (stage::finite(control.raw)) snprintf(raw, sizeof(raw), "%.2f", double(control.raw));
  else strcpy(raw, "null");
  if (stage::finite(control.temperature)) snprintf(temp, sizeof(temp), "%.2f", double(control.temperature));
  else strcpy(temp, "null");
  if (stage::finite(control.setpoint)) snprintf(set, sizeof(set), "%.2f", double(control.setpoint));
  else strcpy(set, "null");
  snprintf(out, sizeof(out),
    "{\"ms\":%lu,\"sample_ms\":%lu,\"raw\":%s,\"temp\":%s,\"target\":%s,\"heat\":%.1f,\"fan\":%d,"
    "\"state\":\"%s\",\"fault\":\"%s\",\"cycles\":%d,\"dwell_s\":%lu,\"ready\":%s,\"ic\":%d,\"stable\":%s,\"quiet\":%s}",
    (unsigned long)now, (unsigned long)control.sampleAt, raw, temp, set, double(control.power), control.fanDuty(),
    stage::name(control.state), control.fault, control.completed,
    (unsigned long)control.dwellElapsed(now), control.temperatureReady(now) ? "true" : "false",
    STAGE_THERMOCOUPLE_IC, control.stable(now) ? "true" : "false", control.measuring ? "true" : "false");
  return String(out);
}

void setup() {
  digitalWrite(HEATER_PIN, LOW); pinMode(HEATER_PIN, OUTPUT);
  pinMode(FAN_PIN, INPUT);
  pinMode(THERMO_DO, INPUT_PULLUP);
  digitalWrite(THERMO_CS, HIGH); pinMode(THERMO_CS, OUTPUT);
  digitalWrite(THERMO_CLK, LOW); pinMode(THERMO_CLK, OUTPUT);
  analogWriteResolution(8);
  analogWrite(FAN_PIN, 0);  // Apply the core's TIM3/PB0 alternate-function mapping.
  // Keep the timer alternate function but release the fan's internal pull-up on HIGH.
  LL_GPIO_SetPinOutputType(GPIOB, LL_GPIO_PIN_0, LL_GPIO_OUTPUT_OPENDRAIN);
  analogWrite(HEATER_PIN, 0);
  pwmReady = device_is_ready(fanDevice) && device_is_ready(heaterDevice);
  if (pwmReady) {
    pwmReady = pwm_set(fanDevice, 3, FAN_PERIOD_NS, FAN_PERIOD_NS, 0) == 0 &&
               pwm_set(heaterDevice, 3, HEATER_PERIOD_NS, 0, 0) == 0;
  }
  if (!pwmReady) {
    control.trip("PWM_INIT"); pinMode(HEATER_PIN, OUTPUT); digitalWrite(HEATER_PIN, LOW);
    pinMode(FAN_PIN, INPUT);
  }
  nextSample = millis() + 500;
  if (!Bridge.begin()) { control.trip("BRIDGE_INIT"); return; }
  // All state mutations run in loop context, avoiding RPC/control data races.
  if (!Bridge.provide_safe("stage_command", command) || !Bridge.provide_safe("stage_status", status))
    control.trip("BRIDGE_REGISTER");
}

void loop() {
  uint32_t now = millis();
  if (int32_t(now - nextSample) >= 0) {
    nextSample = now + 300;  // MAX6675 conversion max 220 ms; no blocking averaging.
    sampleProbe(now);
  }
  control.tick(now);
  applyOutputs();
  delay(5);
}
