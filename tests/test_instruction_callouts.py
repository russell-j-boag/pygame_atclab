"""Instruction slides: the callouts on the aid and confidence example slides.

Draws each automation_example and confidence_example slide of python/instructions.py
(SDL dummy driver, no window) at 1920x1080 and 1280x720 and checks, from the drawn
geometry, that

  * the callout box lies on screen and covers no aircraft icon, info block, timer,
    trial counter or aid banner element (with a small clearance);
  * the arrow does not run through an aircraft icon or info block.

instructions.py sets the display up when imported, so each screen size is checked in a
fresh interpreter (this file run with --worker W H), which leaves this process untouched.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESOLUTIONS = ((1920, 1080), (1280, 720))
CLEARANCE_BASE = 4  # px at the 1280x720 base, scaled with ui()


def _worker(w, h):
    os.environ["SDL_VIDEODRIVER"] = "dummy"
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "python"))
    import pygame

    pygame.init()
    real_set_mode = pygame.display.set_mode
    pygame.display.set_mode = lambda *a, **k: real_set_mode((w, h))
    import atclab as task
    import instructions as ins

    surface = pygame.display.get_surface()
    pad = task.ui(CLEARANCE_BASE)
    out = []
    for idx, slide in enumerate(ins.SLIDES):
        kind = slide.get("kind")
        if kind == "automation_example":
            meta, box = ins.draw_automation_example_slide(surface, slide)
            target = meta["aid_meta"]["value_rect"].midbottom
        elif kind == "confidence_example":
            meta, box = ins.draw_confidence_example_slide(surface, slide)
            aid = meta["aid_meta"]
            target = (aid.get("confidence_rect") or aid["value_rect"]).midbottom
        else:
            continue
        r = task.CIRCLE_RADIUS
        aircraft = [pygame.Rect(x - r, y - r, 2 * r + 1, 2 * r + 1) for x, y in (meta["aircraft1"], meta["aircraft2"])]
        info = [meta["box1_rect"], meta["box2_rect"]]
        hud = [meta["timer_rect"], meta["header_rect"]]
        banner = [v for v in meta["aid_meta"].values() if isinstance(v, pygame.Rect)]
        grown = box.inflate(2 * pad, 2 * pad)
        start = ins._nearest_box_anchor(box, target)
        out.append({
            "slide": idx + 1,
            "kind": kind,
            "on_screen": surface.get_rect().contains(box),
            "box_covers": [name for name, rects in (("aircraft", aircraft), ("info block", info),
                                                    ("HUD text", hud), ("aid banner", banner))
                           if any(grown.colliderect(rc) for rc in rects)],
            "arrow_crosses": [name for name, rects in (("aircraft", aircraft), ("info block", info))
                              if any(rc.clipline(start, target) for rc in rects)],
        })
    print(json.dumps(out))


def _run_worker(w, h):
    proc = subprocess.run([sys.executable, __file__, "--worker", str(w), str(h)],
                          capture_output=True, text=True, cwd=ROOT, timeout=120)
    if proc.returncode != 0:
        raise AssertionError(f"worker {w}x{h} failed:\n{proc.stderr[-3000:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class ExampleSlideCalloutTests(unittest.TestCase):
    def test_callouts_clear_the_aircraft_info_blocks_hud_and_banner(self):
        for w, h in RESOLUTIONS:
            results = _run_worker(w, h)
            kinds = {r["kind"] for r in results}
            self.assertEqual(kinds, {"automation_example", "confidence_example"}, (w, h))
            for r in results:
                with self.subTest(size=f"{w}x{h}", slide=r["slide"], kind=r["kind"]):
                    self.assertTrue(r["on_screen"])
                    self.assertEqual(r["box_covers"], [])
                    self.assertEqual(r["arrow_crosses"], [])


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        _worker(int(sys.argv[2]), int(sys.argv[3]))
    else:
        unittest.main()
