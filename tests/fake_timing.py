"""Deterministic stand-in for the PTB keyboard queue + clock (no native input).

``SimTiming`` keeps a *physical* key timeline (presses and releases on the fake
GetSecs clock). Each trial window behaves like ``PsychtoolboxKeyboard.trial``:
the initial held-key snapshot comes from the physical state at queue start,
only events stamped after queue start are queued, and ``drain`` returns the
events stamped at or before the current clock with ``readout_s = now`` (so a
readout stall shows up in ``response_readout_delay_s`` but never in RT).

Frame time is advanced only by ``draw`` (draw_delay), ``flip`` (flip_delay)
and ``tick`` (1/fps + stall), so every onset is an exact, predictable float.
"""

from contextlib import contextmanager
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "python") not in sys.path:
    sys.path.insert(0, str(ROOT / "python"))
import response_timing as rt


class SimTiming:
    backend_version = rt.PTB_VERSION

    def __init__(self, t0=259200.125, draw_delay=.004, flip_delay=.003,
                 real_draw=None, real_flip=None):
        self.t = float(t0)
        self.draw_delay = float(draw_delay)
        self.flip_delay = float(flip_delay)
        self.real_draw = real_draw
        self.real_flip = real_flip
        self.stall = 0.0
        self.physical = []      # (timestamp_s, key, pressed), any order
        self.pending = []       # queued KeyEvents for the active window
        self.active = False
        self.window_start_s = None

    # --- context manager protocol (mirrors PsychtoolboxKeyboard) ---
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    # --- clock ---
    def now(self):
        return self.t

    def wait(self, seconds):
        self.t += float(seconds)

    def tick(self, fps):
        dt = 1.0 / fps + self.stall
        self.t += dt
        return dt * 1000.0

    # --- physical keyboard ---
    def key_event(self, key, pressed, timestamp_s):
        self.physical.append((float(timestamp_s), key, bool(pressed)))
        if self.active and timestamp_s > self.window_start_s:
            self.pending.append(rt.KeyEvent(key, bool(pressed), float(timestamp_s), float("nan")))

    def press(self, key, timestamp_s, hold_s=.1):
        self.key_event(key, True, timestamp_s)
        self.key_event(key, False, timestamp_s + hold_s)

    def held_at(self, timestamp_s):
        state = {}
        for ts, key, pressed in sorted(self.physical, key=lambda e: e[0]):
            if ts <= timestamp_s:
                state[key] = pressed
        return {k for k, down in state.items() if down}

    # --- hooks for subclasses ---
    def on_trial_start(self, start_s):
        pass

    def on_trial_end(self):
        pass

    def on_draw(self, trial, trial_idx, elapsed):
        pass

    # --- queue ---
    @contextmanager
    def trial(self, keymap):
        start = self.t
        self.window_start_s = start
        self.on_trial_start(start)
        held = self.held_at(start)
        self.pending = [rt.KeyEvent(k, p, ts, float("nan")) for ts, k, p in self.physical if ts > start]
        self.active = True
        try:
            yield rt.ResponseWindow(start, held, keymap, self.backend_version)
        finally:
            self.active = False
            self.pending = []
            self.on_trial_end()

    def drain(self):
        assert self.active, "drain() outside an active queue"
        ready = sorted((e for e in self.pending if e.timestamp_s <= self.t), key=lambda e: e.timestamp_s)
        self.pending = [e for e in self.pending if e.timestamp_s > self.t]
        return [rt.KeyEvent(e.key, e.pressed, e.timestamp_s, self.t) for e in ready]

    # --- display stand-ins (patched over draw_response_frame / pygame.display.flip) ---
    def draw(self, screen, font, info_font, trial, trial_idx, total_trials,
             elapsed, auto_delay, flash_on, aid_label_font, aid_font):
        assert self.active, "response frame drawn outside the queue window"
        self.on_draw(trial, trial_idx, elapsed)
        if self.real_draw is not None:
            self.real_draw(screen, font, info_font, trial, trial_idx, total_trials,
                           elapsed, auto_delay, flash_on, aid_label_font, aid_font)
        self.t += self.draw_delay

    def flip(self):
        if self.real_flip is not None:
            self.real_flip()
        self.t += self.flip_delay
