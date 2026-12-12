"""Pupil-ready display: greyscale, near-constant luminance across the task's frames.

Renders (SDL dummy driver, no window) the fixation, trial (MANUAL with the masked
banner; CONFLICT and NON-CONF aid banners in the 95% and 65% blocks) and feedback
(correct / incorrect / too slow) frames at two resolutions, and checks that

  * every pixel is grey (R == G == B; no coloured flashes or banners);
  * the mean luminance of every frame (linearised sRGB, Rec.709 weights) is within
    +/-2% of the mean over the trial frames;
  * the EyeLink calibration / drift-check display uses the same background grey.

Run as a script to print the luminance table:
  python tests/test_eye_tracking_display.py --table
"""

import os
from pathlib import Path
import random
import statistics
import sys
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
import numpy as np
import pygame
import atclab as task
import eyelink_pygame_display as eld

FONT = str(ROOT / "python" / "fonts" / "Roboto-Light.ttf")
TOLERANCE = 0.02
RESOLUTIONS = ((1280, 720), (1920, 1080))


def mean_luminance(surface) -> float:
    a = pygame.surfarray.array3d(surface).astype(float) / 255.0
    lin = np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4)
    return float((0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]).mean())


def is_grey(surface) -> bool:
    a = pygame.surfarray.array3d(surface)
    return bool((a[..., 0] == a[..., 1]).all() and (a[..., 1] == a[..., 2]).all())


def render_frames(w, h, n_trials=12, seed=3):
    """{frame name: [(luminance, grey), ...]} for one resolution."""
    screen = pygame.display.set_mode((w, h))
    task.configure_scaling_from_surface(screen)
    font = pygame.font.Font(FONT, max(14, task.ui(24)))
    info = pygame.font.Font(FONT, max(10, task.ui(task.INFO_FONT_BASE)))
    label = pygame.font.Font(FONT, task.ui(task.AID_LABEL_FONT_BASE))
    big = pygame.font.Font(FONT, task.ui(task.AID_FONT_BASE))
    big.set_bold(True)
    fb = pygame.font.Font(FONT, max(18, task.ui(36)))
    task.configure_aoi_layout(info, label, big, font)
    random.seed(seed)
    frames = {}

    def add(name):
        frames.setdefault(name, []).append((mean_luminance(screen), is_grey(screen)))

    for block in ("MANUAL", "AUTOMATION1", "AUTOMATION2"):
        task.apply_block_settings(next(b for b in task.BLOCKS if b["name"] == block))
        for i in range(n_trials):
            aid_correct = None if block == "MANUAL" else (i % 4 != 3)
            tr = task.build_atc_trial(x_dim=w, aspect_ratio=h / w, speed_range=(400, 650), ttms_range=(140, 210),
                                      mu_low_start=3, mu_high_start=7, doms_sd=.6,
                                      is_conflict_target=(i % 2 == 0), aid_correct=aid_correct)
            task.draw_trial_frame_state(screen, font, info, tr, trial_idx=i, total_trials=200, elapsed=0.0,
                                        aid_label_font=label, aid_font=big,
                                        show_masked_banner=(block == "MANUAL"))
            name = "trial MANUAL" if block == "MANUAL" else \
                f"trial {block} ({task.AID_ACCURACY_BY_BLOCK[block]:.2f}) {tr.automation}"
            add(name)
    task.draw_fixation_frame(screen, font, task.hud_texts(4, 200, task.DEADLINE_SEC))
    add("fixation")
    for msg, label_ in (("CORRECT", "feedback CORRECT"), ("INCORRECT", "feedback INCORRECT"),
                        ("TOO SLOW", "feedback TOO SLOW")):
        task.draw_feedback_frame(screen, font, fb, msg, hud=task.hud_texts(4, 200, 6.4))
        add(label_)
    return frames


def luminance_table():
    pygame.init()
    out = []
    for w, h in RESOLUTIONS:
        frames = render_frames(w, h)
        trial = [v for k, vals in frames.items() if k.startswith("trial") for v, _ in vals]
        ref = statistics.mean(trial)
        for name, vals in sorted(frames.items()):
            lum = [v for v, _ in vals]
            out.append(dict(resolution=f"{w}x{h}", frame=name, n=len(vals), mean=statistics.mean(lum),
                            dev_pct=100 * (statistics.mean(lum) / ref - 1),
                            min_pct=100 * (min(lum) / ref - 1), max_pct=100 * (max(lum) / ref - 1),
                            grey=all(g for _, g in vals), ref=ref))
    return out


class LuminanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = luminance_table()

    def test_all_frames_are_grey(self):
        for row in self.table:
            self.assertTrue(row["grey"], row)

    def test_frames_within_two_percent_of_trial_mean(self):
        for row in self.table:
            self.assertLessEqual(abs(row["min_pct"]), 100 * TOLERANCE, row)
            self.assertLessEqual(abs(row["max_pct"]), 100 * TOLERANCE, row)

    def test_every_condition_rendered(self):
        names = {r["frame"] for r in self.table}
        for needed in ("fixation", "trial MANUAL", "feedback CORRECT", "feedback INCORRECT", "feedback TOO SLOW",
                       "trial AUTOMATION1 (0.95) CONFLICT", "trial AUTOMATION1 (0.95) NON-CONF",
                       "trial AUTOMATION2 (0.65) CONFLICT", "trial AUTOMATION2 (0.65) NON-CONF"):
            self.assertIn(needed, names)

    def test_palette_is_greyscale(self):
        for name in ("BG_COLOR", "RADAR_DISC_COLOR", "ROUTE_COLOR", "ELEMENT_COLOR", "TEXT_COLOR",
                     "AIRCRAFT_COLOR", "AID_TEXT_COLOR", "GUIDE_COLOR", "CORRECT_COLOR", "INCORRECT_COLOR",
                     "TOO_SLOW_COLOR", "FIX_COLOR"):
            if hasattr(task, name):
                c = getattr(task, name)
                self.assertEqual(len(set(c[:3])), 1, name)


class WaitScreenDisplayTests(unittest.TestCase):
    """The "wait for the experimenter" screen. Between-block screens have no radar disc, so they are
    about 6% darker than trial frames (outside the +/-2% rule for task frames): this one must match
    the existing pre-block screen instead."""

    def frame(self, fn, *args):
        class Shown(Exception):
            pass

        def flip():
            raise Shown
        with patch.object(pygame.display, "flip", flip), self.assertRaises(Shown):
            fn(self.screen, pygame.time.Clock(), self.font, *args)
        return mean_luminance(self.screen)

    def test_grey_matches_preblock_screen_and_fits(self):
        pygame.init()
        for w, h in RESOLUTIONS:
            self.screen = pygame.display.set_mode((w, h))
            task.configure_scaling_from_surface(self.screen)
            self.font = pygame.font.Font(FONT, max(14, task.ui(24)))
            ref = self.frame(task.run_preblock_screen, "MANUAL")
            lum = self.frame(task.run_et_wait_screen)
            self.assertTrue(is_grey(self.screen))
            self.assertEqual(tuple(self.screen.get_at((5, 5)))[:3], tuple(task.BG_COLOR))
            self.assertLess(abs(lum / ref - 1), .01, (w, h))
            ink = pygame.mask.from_threshold(self.screen, task.BG_COLOR, (1, 1, 1, 255))
            ink.invert()
            box = ink.get_bounding_rects()[0].unionall(ink.get_bounding_rects()[1:])
            margin = task.ui(120)
            self.assertTrue(self.screen.get_rect().inflate(-2 * margin, -2 * margin).contains(box), (w, h, box))
            self.assertLessEqual(abs(box.centerx - w // 2), 2)


class FakePylink(types.SimpleNamespace):
    """Just enough of pylink for the custom display (pylink itself is tested in test_eyetracker)."""


def fake_pylink():
    class KeyInput:
        def __init__(self, key, mod=0, state=0):
            self.key, self.mod, self.state = key, mod, state
    return FakePylink(
        EyeLinkCustomDisplay=object, KeyInput=KeyInput, ENTER_KEY=13, ESC_KEY=27, CURS_UP=18432,
        CURS_DOWN=20480, CURS_LEFT=19200, CURS_RIGHT=19712, PAGE_UP=18688, PAGE_DOWN=20736,
        F1_KEY=15104, F2_KEY=15360, F3_KEY=15616, F4_KEY=15872, F5_KEY=16128, F6_KEY=16384, F7_KEY=16640,
        F8_KEY=16896, F9_KEY=17152, F10_KEY=17408, CR_HAIR_COLOR=1, PUPIL_HAIR_COLOR=2, PUPIL_BOX_COLOR=3,
        SEARCH_LIMIT_BOX_COLOR=4, MOUSE_CURSOR_COLOR=5,
    )


class CalibrationDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()

    def test_calibration_background_matches_task_and_target_is_grey(self):
        screen = pygame.display.set_mode((1280, 720))
        disp = eld.make_pygame_display(fake_pylink(), screen, bg_color=task.BG_COLOR, fg_color=task.ELEMENT_COLOR,
                                       px_per_deg=30.0, flip=lambda: None, event_source=lambda: [])
        disp.setup_cal_display()
        self.assertEqual(tuple(screen.get_at((5, 5)))[:3], tuple(task.BG_COLOR))
        disp.draw_cal_target(640, 360)
        ring = (disp.inner_r + disp.outer_r) // 2
        self.assertEqual(tuple(screen.get_at((640 + ring, 360)))[:3], tuple(task.ELEMENT_COLOR))
        self.assertEqual(tuple(screen.get_at((640 + disp.outer_r + 3, 360)))[:3], tuple(task.BG_COLOR))
        self.assertEqual(tuple(screen.get_at((640, 360)))[:3], tuple(task.BG_COLOR))   # inner dot
        self.assertTrue(is_grey(screen))
        lum_cal = mean_luminance(screen)
        disp.clear_cal_display()
        self.assertEqual(tuple(screen.get_at((640, 360)))[:3], tuple(task.BG_COLOR))
        self.assertEqual(disp.targets_drawn[-1], (640, 360))
        self.assertGreater(lum_cal, 0)

    def test_key_translation(self):
        pl = fake_pylink()
        self.assertEqual(eld.pylink_key_code(pl, pygame.K_RETURN, "\r"), 13)
        self.assertEqual(eld.pylink_key_code(pl, pygame.K_ESCAPE, "\x1b"), 27)
        self.assertEqual(eld.pylink_key_code(pl, pygame.K_UP, ""), 18432)
        self.assertEqual(eld.pylink_key_code(pl, pygame.K_c, "c"), ord("c"))
        ev = [types.SimpleNamespace(type=pygame.KEYDOWN, key=pygame.K_RETURN, unicode="\r", mod=0)]
        screen = pygame.display.set_mode((640, 360))
        disp = eld.make_pygame_display(pl, screen, flip=lambda: None, event_source=lambda: ev)
        keys = disp.get_input_key()
        self.assertEqual([k.key for k in keys], [13])


if __name__ == "__main__":
    if "--table" in sys.argv:
        rows = luminance_table()
        for res in sorted({r["resolution"] for r in rows}):
            ref = next(r["ref"] for r in rows if r["resolution"] == res)
            print(f"\n{res}: trial-frame mean luminance {ref:.5f} (linear, Rec.709)")
            print(f"{'frame':<40}{'n':>4}{'mean':>10}{'dev %':>8}{'min %':>8}{'max %':>8}  grey")
            for r in rows:
                if r["resolution"] == res:
                    print(f"{r['frame']:<40}{r['n']:>4}{r['mean']:>10.5f}{r['dev_pct']:>+8.2f}"
                          f"{r['min_pct']:>+8.2f}{r['max_pct']:>+8.2f}  {r['grey']}")
    else:
        unittest.main()
