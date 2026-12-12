"""Instruction slides: callout layout, the eye-tracking slides and the muted (earlier-position) aircraft.

Renders the slides of python/instructions.py (SDL dummy driver, no window) at 1920x1080 and
1280x720 and checks that

  * every callout layout was found with the full clearances (no relaxed or fallback layout);
  * each arrow tip lies on, or within a few px of, the element it describes: by the drawn
    geometry, and by the pixels of the slide drawn without its callout (there is ink there,
    or for the airspace the disc's edge);
  * no other element is nearer an arrow tip than the one it describes;
  * no callout box covers an aircraft icon, info block, guide cross, HUD text, aid banner or
    button (by geometry, and no ink under the box in the slide drawn without its callout);
    route lines under a box are limited to the one slide where no clear space exists;
  * arrows are not stubs and do not run through elements they don't describe;
  * the text slides clear the BACK / NEXT buttons; all slides are greyscale;
  * the muted aircraft behind the conflict explanations are about 3:1 against the radar disc.

instructions.py sets the display up when imported, so each screen size is checked in a
fresh interpreter (this file run with --worker W H), which leaves this process untouched.
"""

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESOLUTIONS = ((1920, 1080), (1280, 720))
EYE_TRACKING_BODIES = (
    "From the second block onwards, we will record where you look on the screen with an eye tracker, "
    "a small camera below the display.\n\n"
    "In those blocks, please rest your chin on the chin rest and your forehead against the bar, and keep "
    "your head as still as you can while the trials are running.\n\n"
    "You can blink as usual. If you need to move or take a break, wait until the end of a trial.",
    "After the first block, you will move to the chin rest and see a series of dots. "
    "You may see them again between blocks. Look at the centre of each dot until it moves.\n\n"
    "A single dot will also appear at the start of every block from then on, and after the break "
    "in the middle of each block. Look at it until it disappears.\n\n"
    "The experimenter will check the camera between blocks.",
)
# Slides (1-based) where a callout box may cover a short piece of route line: the conflict
# summary's tall box has no arrows and no clear space between the two crossing routes.
ROUTE_COVER_ALLOWED = {23: 70}   # base px


def _worker(w, h):
    """Run every check at w x h; print {"failures": {check: [...]}, "info": {...}} as JSON."""
    os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
    os.environ["SDL_VIDEODRIVER"] = "dummy"
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    os.environ["ATC_EXPORT_INSTRUCTION_SLIDES"] = "0"
    sys.path.insert(0, str(ROOT / "python"))
    import numpy as np
    import pygame

    pygame.init()
    real_set_mode = pygame.display.set_mode
    pygame.display.set_mode = lambda *a, **k: real_set_mode((w, h))
    import instructions as ins
    task = ins.task
    assert (task.SCREEN_WIDTH, task.SCREEN_HEIGHT) == (w, h)
    ui = task.ui

    failures = {k: [] for k in ("layout", "tips", "boxes", "arrows", "nav", "grey", "text", "muted")}
    info = {"tip_ink_px": [], "route_cover_px": {}}
    bg, disc = task.BG_COLOR[0], task.BG_CIRCLE_COLOR[0]

    def grey(surface):
        a = pygame.surfarray.array3d(surface)
        return bool((a[..., 0] == a[..., 1]).all() and (a[..., 1] == a[..., 2]).all())

    def values(surface):
        return pygame.surfarray.array3d(surface)[..., 0].T.astype(int)   # [y, x]

    def seg_dist(px, py, a, b):
        ax, ay = a
        dx, dy = b[0] - ax, b[1] - ay
        L2 = dx * dx + dy * dy or 1.0
        t = np.clip(((px - ax) * dx + (py - ay) * dy) / L2, 0.0, 1.0)
        return np.hypot(px - (ax + t * dx), py - (ay + t * dy))

    # ---- slide text ----
    texts = [str(s.get("title", "")) + " " + str(s.get("body", "")) for s in ins.SLIDES]
    if any("calibration" in t.lower() for t in texts):
        failures["text"].append("a slide says 'calibration'")
    eye = [i for i, s in enumerate(ins.SLIDES) if s.get("title") == "EYE TRACKING"]
    if eye != [1, 2]:
        failures["text"].append(f"EYE TRACKING slides at {[i + 1 for i in eye]}, expected [2, 3]")
    else:
        for i, body in zip(eye, EYE_TRACKING_BODIES):
            if ins.SLIDES[i]["body"] != body:
                failures["text"].append(f"slide {i + 1} body differs")
    info["n_slides"] = len(ins.SLIDES)

    # ---- muted (earlier-position) aircraft ----
    for name in ("MUTED_AIRCRAFT", "MUTED_ROUTE", "MUTED_PROBE_DOT", "MUTED_TEXT", "MUTED_CONNECTOR"):
        c = getattr(ins, name)
        ratio = ins.contrast_ratio(c, task.BG_CIRCLE_COLOR)
        info[name] = [list(c), round(ratio, 2)]
        if not (c[0] == c[1] == c[2]):
            failures["muted"].append(f"{name} {c} is not grey")
        if not 3.0 <= ratio <= 3.3:
            failures["muted"].append(f"{name} {c}: contrast {ratio:.2f} against the disc, want 3.0-3.3")
        if c[0] >= disc:
            failures["muted"].append(f"{name} {c} is not darker than the disc")
        if ratio >= ins.contrast_ratio(task.ELEMENT_COLOR, task.BG_CIRCLE_COLOR):
            failures["muted"].append(f"{name} is not secondary to the task elements")

    back, nxt = ins.nav_rects()
    for idx, slide in enumerate(ins.SLIDES):
        n = idx + 1
        full = pygame.Surface((w, h))
        ins.draw_slide(full, idx)
        if not grey(full):
            failures["grey"].append(f"slide {n} has coloured pixels")
        if slide["kind"] in ("text", "black_text"):
            v = values(full)
            for name, r in (("BACK", back), ("NEXT", nxt)):
                zone = r.inflate(2 * ui(12), 2 * ui(12)).clip(full.get_rect())
                if (v[zone.top:zone.bottom, zone.left:zone.right] != bg).any():
                    failures["nav"].append(f"slide {n}: text within {ui(12)} px of the {name} button")
            continue

        c = ins.slide_callout(idx)
        if c is None:
            failures["layout"].append(f"slide {n}: no callout")
            continue
        if c["strict"] is not True:
            failures["layout"].append(f"slide {n}: layout strict={c['strict']}")
        scene = c["scene"]
        box = pygame.Rect(c["box"])
        bare = pygame.Surface((w, h))
        ins.draw_slide_picture(bare, idx)
        v = values(bare)
        ink = (v < bg) | (v > disc)
        routes = [s for name, s in scene.shapes.items() if scene.roles[name] == "route"]
        # an info block's speed is part of the block
        part_of = {f"info{k}": {f"speed{k}"} for k in (1, 2)}
        ignore_by_target = {t["name"]: {t["name"], *t["ignore"], *part_of.get(t["name"], ())}
                            for t in c["spec"]["targets"]}

        if not pygame.Rect(0, 0, w, h).contains(box):
            failures["boxes"].append(f"slide {n}: box {tuple(box)} leaves the screen")

        # box vs drawn elements (geometry)
        for name, shape in scene.shapes.items():
            if name == "airspace" or scene.roles[name] == "route":
                continue
            if shape.box_distance(box) < ui(4):
                failures["boxes"].append(f"slide {n}: box {tuple(box)} covers or touches {name}")
        # box vs ink of the slide drawn without the callout, route lines aside
        zone = box.inflate(4, 4).clip(bare.get_rect())
        ys, xs = np.mgrid[zone.top:zone.bottom, zone.left:zone.right]
        under = ink[zone.top:zone.bottom, zone.left:zone.right].copy()
        on_route = np.zeros_like(under)
        for r in routes:
            on_route |= seg_dist(xs + 0.5, ys + 0.5, r.a, r.b) <= 2.0
        if (under & ~on_route).any():
            failures["boxes"].append(f"slide {n}: box covers {int((under & ~on_route).sum())} drawn pixels")
        covered = 0.0
        for r in routes:
            seg = ins._clip(box, r.a, r.b)
            if seg:
                covered += math.dist(seg[0], seg[1])
        info["route_cover_px"][n] = round(covered, 1)
        if covered > ui(ROUTE_COVER_ALLOWED.get(n, 0)):
            failures["boxes"].append(f"slide {n}: box covers {covered:.0f} px of route line")

        expected = sorted(t["name"] for t in c["spec"]["targets"])
        pointed = sorted(name for _, _, name in c["arrows"])
        if pointed != expected:
            failures["arrows"].append(f"slide {n}: arrows point at {pointed}, expected {expected}")

        shafts = []
        for start, tip, name in c["arrows"]:
            target = scene.shapes[name]
            ignore = ignore_by_target.get(name, {name})
            gap = ui(ins.ARROW_TIP_GAP)
            # on its element (drawn geometry)
            d = target.distance(tip)
            if d > gap + 1.5:
                failures["tips"].append(f"slide {n}: {name} tip {tip} is {d:.1f} px from it")
            # nothing else nearer the tip
            for other, shape in scene.shapes.items():
                if other in ignore or scene.roles[other] == "route" or other == "airspace":
                    continue
                if shape.clearance(tip) <= d + ui(2):
                    failures["tips"].append(
                        f"slide {n}: tip for {name} is as near {other} ({shape.clearance(tip):.1f} px)")
            # pixels of the slide drawn without its callout
            tx, ty = tip
            r = int(math.ceil(gap + ui(2)))
            y0, y1 = max(0, int(ty) - r), min(h, int(ty) + r + 1)
            x0, x1 = max(0, int(tx) - r), min(w, int(tx) + r + 1)
            gy, gx = np.mgrid[y0:y1, x0:x1]
            near = np.hypot(gx + 0.5 - tx, gy + 0.5 - ty) <= r
            patch = v[y0:y1, x0:x1][near]
            if name == "airspace":
                if not ((patch == bg).any() and (patch == disc).any()):
                    failures["tips"].append(f"slide {n}: airspace tip {tip} is not at the disc's edge")
            else:
                hit = ink[y0:y1, x0:x1] & near
                if not hit.any():
                    failures["tips"].append(f"slide {n}: no ink within {r} px of the {name} tip {tip}")
                else:
                    dd = np.hypot(gx[hit] + 0.5 - tx, gy[hit] + 0.5 - ty).min()
                    info["tip_ink_px"].append([n, name, round(float(dd), 1)])
            # the arrow itself
            length = math.dist(start, tip)
            if length < ui(40):
                failures["arrows"].append(f"slide {n}: {name} arrow is a stub ({length:.0f} px)")
            ux, uy = (tip[0] - start[0]) / length, (tip[1] - start[1]) / length
            end = (tip[0] - ux * ui(6), tip[1] - uy * ui(6))
            for other, shape in scene.shapes.items():
                if other in ignore or scene.roles[other] == "route" or other == "airspace":
                    continue
                if shape.hits_segment(start, end, ui(3)):
                    failures["arrows"].append(f"slide {n}: {name} arrow runs through {other}")
            shafts.append((start, end, name))
        for i in range(len(shafts)):
            for j in range(i + 1, len(shafts)):
                if ins._segs_cross(shafts[i][0], shafts[i][1], shafts[j][0], shafts[j][1]):
                    failures["arrows"].append(f"slide {n}: arrows to {shafts[i][2]} and {shafts[j][2]} cross")

    print(json.dumps({"failures": failures, "info": info}))


class InstructionSlideTests(unittest.TestCase):
    results = {}

    @classmethod
    def setUpClass(cls):
        for w, h in RESOLUTIONS:
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--worker", str(w), str(h)],
                capture_output=True, text=True, cwd=str(ROOT), timeout=600)
            if proc.returncode != 0:
                raise RuntimeError(f"worker {w}x{h} failed:\n{proc.stdout}\n{proc.stderr}")
            cls.results[(w, h)] = json.loads(proc.stdout.strip().splitlines()[-1])

    def _check(self, key):
        for (w, h), res in self.results.items():
            with self.subTest(resolution=f"{w}x{h}"):
                self.assertEqual(res["failures"][key], [])

    def test_slide_count(self):
        for res in self.results.values():
            self.assertEqual(res["info"]["n_slides"], 30)

    def test_callout_layouts_keep_full_clearances(self):
        self._check("layout")

    def test_arrow_tips_land_on_their_elements(self):
        self._check("tips")

    def test_boxes_cover_no_task_elements(self):
        self._check("boxes")

    def test_arrows_are_clear_and_not_stubs(self):
        self._check("arrows")

    def test_text_slides_clear_the_buttons(self):
        self._check("nav")

    def test_slides_are_greyscale(self):
        self._check("grey")

    def test_slide_text(self):
        self._check("text")

    def test_muted_aircraft_contrast(self):
        self._check("muted")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        _worker(int(sys.argv[2]), int(sys.argv[3]))
    else:
        unittest.main()
