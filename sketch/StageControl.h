#pragma once
#include <cmath>
#include <cstdint>

namespace stage {
constexpr float MAX_TARGET_C = 60.0f;
constexpr float TRIP_C = 65.0f;
constexpr uint32_t LINK_TIMEOUT_MS = 6000;
constexpr uint32_t SENSOR_TIMEOUT_MS = 1500;
constexpr uint32_t SETTLE_MS = 5000;
constexpr uint32_t PHASE_TIMEOUT_MS = 45UL * 60UL * 1000UL;

enum class State { Idle, Hold, Heat, HighDwell, HighReady, Cool, LowDwell, LowReady, Done, Fault };
inline const char* name(State s) {
  switch (s) {
    case State::Idle: return "IDLE";
    case State::Hold: return "HOLD";
    case State::Heat: return "HEAT";
    case State::HighDwell: return "HIGH_DWELL";
    case State::HighReady: return "HIGH_READY";
    case State::Cool: return "COOL";
    case State::LowDwell: return "LOW_DWELL";
    case State::LowReady: return "LOW_READY";
    case State::Done: return "DONE";
    default: return "FAULT";
  }
}
inline float clamp(float v, float lo, float hi) {
  return v < lo ? lo : v > hi ? hi : v;
}
inline bool finite(float v) { return std::isfinite(v); }

struct Settings {
  float low = 25, high = 50, ramp = 2, tolerance = 1;
  uint32_t lowSeconds = 60, highSeconds = 60;
  int cycles = 10;
  float kp = 4, ki = 0.08f, maxPower = 40;
  int fan = 100;
};

class Controller {
 public:
  Settings cfg;
  State state = State::Idle;
  const char* fault = "NONE";
  float raw = NAN, temperature = NAN, setpoint = NAN, power = 0, offset = 0;
  uint32_t sampleAt = 0, linkAt = 0, phaseAt = 0, tickAt = 0;
  uint32_t bandSince = 0;
  bool inBand = false, sensorOK = false, measuring = false;
  int goodSamples = 0, completed = 0;

  bool running() const {
    return state != State::Idle && state != State::Done && state != State::Fault;
  }
  bool temperatureReady(uint32_t now) const {
    return sensorOK && goodSamples >= 5 && uint32_t(now - sampleAt) <= SENSOR_TIMEOUT_MS;
  }
  void trip(const char* reason) {
    state = State::Fault; fault = reason; power = 0; integral = 0;
    inBand = false; measuring = false;
  }
  void sample(float c, bool ok, uint32_t now) {
    if (!ok || !finite(c) || c < 0 || c > 150) {
      sensorOK = false; goodSamples = 0; temperature = NAN;
      trip("PROBE"); return;
    }
    raw = c; sampleAt = now; sensorOK = true; ++goodSamples;
    float corrected = c + offset;
    // Raw and corrected readings both enforce the limit, before filtering.
    if (c >= TRIP_C || corrected >= TRIP_C) { trip("OVERTEMP"); return; }
    temperature = finite(temperature) ? temperature + 0.35f * (corrected - temperature) : corrected;
  }
  bool clear(uint32_t now) {
    if (state != State::Fault || !temperatureReady(now) || raw >= TRIP_C - 3 ||
        temperature >= TRIP_C - 3) return false;
    state = State::Idle; fault = "NONE"; power = 0; return true;
  }
  void stop() {
    power = 0; integral = 0; inBand = false; measuring = false;
    if (state != State::Fault) state = State::Idle;
  }
  bool hold(float target, uint32_t now) {
    if (running() || state == State::Fault || !temperatureReady(now) ||
        !finite(target) || target < 5 || target > MAX_TARGET_C) return false;
    goal = target; start(State::Hold, now); return true;
  }
  bool cycle(const Settings& s, uint32_t now) {
    if (running() || state == State::Fault || !temperatureReady(now) ||
        !finite(s.low) || !finite(s.high) || !finite(s.ramp) || !finite(s.tolerance) ||
        s.low < 5 || s.high > MAX_TARGET_C || s.high - s.low < 2 ||
        s.ramp < 0.1f || s.ramp > 10 || s.tolerance < 0.25f || s.tolerance > 2 ||
        s.high - s.low <= 2 * s.tolerance || s.cycles < 1 || s.cycles > 10000 ||
        s.lowSeconds > 86400 || s.highSeconds > 86400) return false;
    cfg = s; completed = 0; goal = cfg.high; start(State::Heat, now); return true;
  }
  int fanDuty() const {
    return !running() || measuring || state == State::Cool || state == State::LowDwell ||
           state == State::LowReady ? 100 : cfg.fan;
  }
  bool stable(uint32_t now) const {
    return temperatureReady(now) && inBand && uint32_t(now - bandSince) >= SETTLE_MS;
  }
  bool measure(bool enable, uint32_t now) {
    if (!enable) { measuring = false; return true; }
    if (!stable(now) || !(state == State::Hold || state == State::HighReady || state == State::LowReady))
      return false;
    measuring = true; power = 0; return true;
  }
  bool advance(uint32_t now) {
    if (measuring) return false;
    if (state == State::HighReady) { transition(State::Cool, now); power = 0; integral = 0; return true; }
    if (state != State::LowReady) return false;
    ++completed;
    if (completed >= cfg.cycles) { state = State::Done; power = 0; }
    else { goal = cfg.high; setpoint = temperature; transition(State::Heat, now); }
    return true;
  }
  uint32_t dwellElapsed(uint32_t now) const {
    if (!inBand || uint32_t(now - bandSince) < SETTLE_MS) return 0;
    return (now - bandSince - SETTLE_MS) / 1000;
  }
  void tick(uint32_t now) {
    float dt = clamp((now - tickAt) / 1000.0f, 0, 0.5f); tickAt = now;
    if (!running()) { power = 0; return; }
    if (uint32_t(now - linkAt) > LINK_TIMEOUT_MS) { trip("GUI_TIMEOUT"); return; }
    if (!temperatureReady(now)) { trip("STALE_PROBE"); return; }
    bool dwell = state == State::HighDwell || state == State::LowDwell;
    if (!dwell && state != State::Hold && uint32_t(now - phaseAt) > PHASE_TIMEOUT_MS) {
      trip("SETPOINT_TIMEOUT"); return;
    }
    // Includes time spent trying to finish a dwell after excursions.
    if (dwell) {
      uint32_t requested = state == State::HighDwell ? cfg.highSeconds : cfg.lowSeconds;
      if (uint32_t(now - phaseAt) > requested * 1000UL + PHASE_TIMEOUT_MS) {
        trip("DWELL_TIMEOUT"); return;
      }
    }
    bool ready = state == State::HighReady || state == State::LowReady;
    if (measuring) {
      float target = state == State::LowReady ? cfg.low : goal;
      if (std::fabs(temperature - target) > cfg.tolerance) inBand = false;
      power = 0; return;
    }
    if (state == State::Cool) {
      power = 0; integral = 0; setpoint = cfg.low;
      if (std::fabs(temperature - cfg.low) <= cfg.tolerance) transition(State::LowDwell, now);
      return;
    }
    float target = state == State::LowDwell || state == State::LowReady ? cfg.low : goal;
    setpoint += clamp(target - setpoint, -cfg.ramp * dt / 60, cfg.ramp * dt / 60);
    if (state == State::Heat && std::fabs(setpoint - cfg.high) < 0.01f &&
        std::fabs(temperature - cfg.high) <= cfg.tolerance) transition(State::HighDwell, now);
    float err = setpoint - temperature;
    float nextIntegral = clamp(integral + cfg.ki * err * dt, 0, cfg.maxPower);
    float candidate = cfg.kp * err + nextIntegral;
    if ((candidate >= 0 && candidate <= cfg.maxPower) ||
        (candidate > cfg.maxPower && err < 0) || (candidate < 0 && err > 0)) integral = nextIntegral;
    power = clamp(cfg.kp * err + integral, 0, cfg.maxPower);
    if (temperature >= target + cfg.tolerance) { power = 0; integral = 0; }
    if ((state == State::LowDwell || state == State::LowReady) && temperature > cfg.low) { power = 0; integral = 0; }
    // A reversed TEC or detached plate/probe must not heat indefinitely.
    if (power >= 10 && target - temperature > 3) {
      if (!checkingRise) { checkingRise = true; riseAt = now; riseStart = temperature; }
      if (uint32_t(now - riseAt) > 120000) {
        if (temperature - riseStart < 1) { trip("NO_HEAT_RISE"); return; }
        riseAt = now; riseStart = temperature;
      }
    } else checkingRise = false;
    if (state == State::HighDwell || state == State::LowDwell || state == State::Hold || ready) {
      if (std::fabs(temperature - target) <= cfg.tolerance) {
        if (!inBand) { inBand = true; bandSince = now; }
      } else inBand = false;
      if (state != State::Hold && !ready && inBand) {
        uint32_t duration = state == State::HighDwell ? cfg.highSeconds : cfg.lowSeconds;
        if (uint32_t(now - bandSince) >= SETTLE_MS + duration * 1000UL) {
          if (state == State::HighDwell) {
            transition(State::HighReady, now);
          } else {
            transition(State::LowReady, now);
          }
        }
      }
    }
  }
 private:
  float integral = 0, goal = 0, riseStart = 0;
  bool checkingRise = false;
  uint32_t riseAt = 0;
  void transition(State s, uint32_t now) {
    state = s; phaseAt = now; inBand = false; checkingRise = false;
  }
  void start(State s, uint32_t now) {
    power = 0; integral = 0; setpoint = temperature; linkAt = now; tickAt = now;
    transition(s, now);
  }
};
}  // namespace stage
