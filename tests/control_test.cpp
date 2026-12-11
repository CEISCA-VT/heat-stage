#include "../sketch/StageControl.h"
#include <cassert>
#include <iostream>
#include <limits>

using namespace stage;
uint32_t now = 0;
void feed(Controller& c, float t, uint32_t duration, bool link = true) {
  for (uint32_t i = 0; i < duration; i += 100) {
    now += 100;
    if (link) c.linkAt = now;
    c.sample(t, true, now);
    c.tick(now);
  }
}
Controller ready(float t = 25) {
  Controller c;
  feed(c, t, 1000);
  return c;
}
int main() {
  {
    Controller c;
    assert(!c.hold(50, now));
    c = ready();
    assert(!c.hold(61, now));
    assert(!c.hold(NAN, now));
    assert(c.hold(50, now));
    feed(c, 25, 10000);
    assert(c.power > 0 && c.power <= c.cfg.maxPower);
    assert(c.setpoint > 25 && c.setpoint < 26);
    c.sample(65, true, now);
    assert(c.state == State::Fault && c.power == 0);
    assert(!c.clear(now));
    feed(c, 25, 5000);
    assert(c.clear(now));
  }
  {
    Controller c = ready();
    assert(c.hold(50, now));
    c.sample(NAN, false, now);
    assert(c.state == State::Fault && c.power == 0);
    assert(!c.clear(now));
    feed(c, 25, 1000);
    assert(c.clear(now));
  }
  {
    Controller c = ready();
    assert(c.hold(50, now));
    feed(c, 25, 6100, false);
    assert(c.state == State::Fault && c.power == 0);
  }
  {
    Controller c = ready();
    assert(c.hold(50, now));
    now += 1600; c.linkAt = now; c.tick(now);
    assert(c.state == State::Fault && c.power == 0);
  }
  {
    Controller c = ready(30);
    assert(c.hold(30, now));
    assert(!c.measure(true, now));
    feed(c, 30, 6000);
    assert(c.measure(true, now));
    feed(c, 29.5, 3000);
    assert(c.measuring && c.power == 0 && c.fanDuty() == 100);
    c.stop();
    assert(!c.measuring && c.power == 0);
  }
  {
    Controller c = ready(30);
    Settings s;
    s.low = 25; s.high = 30; s.ramp = 10; s.highSeconds = 1; s.lowSeconds = 1; s.cycles = 1;
    assert(c.cycle(s, now));
    feed(c, 30, 10000);
    assert(c.state == State::HighReady && c.completed == 0);
    feed(c, 30, 6000);
    assert(c.measure(true, now));
    assert(!c.advance(now));
    assert(c.measure(false, now));
    assert(c.advance(now));
    assert(c.state == State::Cool && c.power == 0);
    feed(c, 27, 2000);
    assert(c.state == State::Cool && c.power == 0);
    feed(c, 25, 14000);
    assert(c.state == State::LowReady && c.completed == 0);
    assert(c.advance(now));
    assert(c.state == State::Done && c.completed == 1 && c.power == 0);
  }
  {
    Controller c = ready(30);
    assert(c.hold(30, now));
    feed(c, 30, 6000);
    assert(c.stable(now));
    feed(c, 35, 2000);
    assert(!c.stable(now) && c.power == 0);
    feed(c, 30, 1000);
    assert(!c.stable(now));
  }
  {
    Controller c = ready();
    Settings s;
    s.high = std::numeric_limits<float>::infinity();
    assert(!c.cycle(s, now));
    s = Settings(); s.cycles = 0;
    assert(!c.cycle(s, now));
    s = Settings(); s.tolerance = 2; s.low = 49;
    assert(!c.cycle(s, now));
  }
  {
    now = 0xfffff000;
    Controller c = ready(30);
    assert(c.hold(30, now));
    feed(c, 30, 10000);
    assert(c.state == State::Hold && c.stable(now));
  }
  {
    Controller c = ready();
    c.cfg.ramp = 10;
    assert(c.hold(60, now));
    feed(c, 25, 180000);
    assert(c.state == State::Fault && c.power == 0);
  }
  std::cout << "Controller tests passed: limits, probe faults, link loss, stale readings, PI bounds, quiet mode, dwell/cycles, timer rollover, no-rise.\n";
}
