"""EyeLink calibration / validation / drift-check graphics drawn with pygame.

Written for this task against pylink's documented ``EyeLinkCustomDisplay``
callback interface (it is not derived from SR Research's example code). It
draws on the task's ONE SCALED vsync window (never a second window), fills
with the task background grey (pupil-ready display: the pupil is not
re-adapted by a bright calibration screen) and draws the targets in the task's
element grey. Keys are passed to the tracker so the operator can drive camera
setup from the participant keyboard: Enter (show camera image / accept), C
(calibrate), V (validate), A (auto-threshold), Esc (exit / abort), the arrow
keys (switch camera image / adjust) and +/- (threshold), as on the Host PC.

The camera image is shown when the Host PC streams it (draw_image_line); it is
optional, the Host PC monitor shows it too.

``make_pygame_display(pylink, screen, ...)`` returns an instance; pylink is
passed in (imported lazily by eyetracker.py) so this module imports without it.
"""

from typing import Any, Callable, Dict, List, Optional, Tuple

import pygame

TARGET_OUTER_DEG = 0.6          # calibration target outer diameter (deg)
TARGET_INNER_DEG = 0.15         # inner dot diameter (deg)
CAMERA_SCALE = 2                # camera image upscaling

# pygame key -> pylink key code (filled lazily from the pylink module).
_SPECIAL_KEYS = (
    (pygame.K_RETURN, "ENTER_KEY"), (pygame.K_KP_ENTER, "ENTER_KEY"), (pygame.K_ESCAPE, "ESC_KEY"),
    (pygame.K_UP, "CURS_UP"), (pygame.K_DOWN, "CURS_DOWN"), (pygame.K_LEFT, "CURS_LEFT"),
    (pygame.K_RIGHT, "CURS_RIGHT"), (pygame.K_PAGEUP, "PAGE_UP"), (pygame.K_PAGEDOWN, "PAGE_DOWN"),
    (pygame.K_F1, "F1_KEY"), (pygame.K_F2, "F2_KEY"), (pygame.K_F3, "F3_KEY"), (pygame.K_F4, "F4_KEY"),
    (pygame.K_F5, "F5_KEY"), (pygame.K_F6, "F6_KEY"), (pygame.K_F7, "F7_KEY"), (pygame.K_F8, "F8_KEY"),
    (pygame.K_F9, "F9_KEY"), (pygame.K_F10, "F10_KEY"),
)
# Printable keys forwarded as their character code (c, v, a, +, - etc.).
_CHAR_KEYS = {pygame.K_c: "c", pygame.K_v: "v", pygame.K_a: "a", pygame.K_SPACE: " ",
              pygame.K_PLUS: "+", pygame.K_EQUALS: "=", pygame.K_MINUS: "-", pygame.K_KP_PLUS: "+",
              pygame.K_KP_MINUS: "-", pygame.K_o: "o", pygame.K_s: "s", pygame.K_n: "n"}


def pylink_key_code(pylink, key: int, unicode_char: str = "") -> Optional[int]:
    """Translate a pygame key to the code pylink expects, or None to ignore it."""
    for pg_key, name in _SPECIAL_KEYS:
        if key == pg_key and hasattr(pylink, name):
            return int(getattr(pylink, name))
    if key in _CHAR_KEYS:
        return ord(_CHAR_KEYS[key])
    if unicode_char and len(unicode_char) == 1 and unicode_char.isprintable():
        return ord(unicode_char)
    return None


def make_pygame_display(pylink, screen: pygame.Surface, *, bg_color=(176, 176, 176),
                        fg_color=(30, 30, 30), px_per_deg: float = 30.0,
                        font: Optional[pygame.font.Font] = None,
                        event_source: Optional[Callable[[], List[Any]]] = None,
                        flip: Optional[Callable[[], None]] = None):
    """Build the custom display (a pylink.EyeLinkCustomDisplay subclass instance)."""

    class PygameEyeLinkDisplay(pylink.EyeLinkCustomDisplay):
        def __init__(self):
            super().__init__()
            self.screen = screen
            self.bg_color = tuple(bg_color)
            self.fg_color = tuple(fg_color)
            self.width, self.height = screen.get_size()
            self.outer_r = max(6, int(round(px_per_deg * TARGET_OUTER_DEG / 2)))
            self.inner_r = max(2, int(round(px_per_deg * TARGET_INNER_DEG / 2)))
            self.font = font or pygame.font.Font(None, max(18, self.height // 30))
            self.event_source = event_source or pygame.event.get
            self.flip = flip or pygame.display.flip
            self.palette: List[Tuple[int, int, int]] = []
            self.image_size = (0, 0)
            self.image_rows: List[bytes] = []
            self.image_title_text = ""
            self.image_surface: Optional[pygame.Surface] = None
            self.overlay: List[Tuple[str, tuple]] = []
            self.targets_drawn: List[Tuple[int, int]] = []
            self.beeps: List[int] = []
            self.alerts: List[str] = []

        # --- calibration / validation / drift check -------------------------
        def _clear(self):
            self.screen.fill(self.bg_color)

        def setup_cal_display(self):
            self._clear()
            self.flip()

        def exit_cal_display(self):
            self._clear()
            self.flip()

        def record_abort_hide(self):
            pass

        def clear_cal_display(self):
            self._clear()
            self.flip()

        def erase_cal_target(self):
            self._clear()
            self.flip()

        def draw_cal_target(self, x, y):
            self._clear()
            centre = (int(round(x)), int(round(y)))
            pygame.draw.circle(self.screen, self.fg_color, centre, self.outer_r, 0)
            pygame.draw.circle(self.screen, self.bg_color, centre, self.inner_r, 0)
            self.targets_drawn.append(centre)
            self.flip()

        def play_beep(self, beepid):
            # Silent: beeps would be audible to the participant between targets.
            self.beeps.append(int(beepid))

        def alert_printf(self, msg):
            self.alerts.append(str(msg))
            print(f"[EYELINK] {msg}", flush=True)

        # --- operator input -------------------------------------------------
        def get_input_key(self):
            keys = []
            for event in self.event_source():
                if event.type != pygame.KEYDOWN:
                    continue
                code = pylink_key_code(pylink, event.key, getattr(event, "unicode", ""))
                if code is not None:
                    keys.append(pylink.KeyInput(code, getattr(event, "mod", 0)))
            return keys or None

        def get_mouse_state(self):
            x, y = pygame.mouse.get_pos()
            return ((x, y), 1 if pygame.mouse.get_pressed()[0] else 0)

        # --- camera image (optional) ---------------------------------------
        def setup_image_display(self, width, height):
            self.image_size = (int(width), int(height))
            self.image_rows = []
            self._clear()
            self.flip()
            return 1

        def exit_image_display(self):
            self.image_surface = None
            self._clear()
            self.flip()

        def image_title(self, text):
            self.image_title_text = str(text)

        def set_image_palette(self, red, green, blue):
            self.palette = [(int(r), int(g), int(b)) for r, g, b in zip(red, green, blue)]

        def draw_image_line(self, width, line, totlines, buff):
            row = bytes(int(v) & 0xFF for v in list(buff)[: int(width)])
            if int(line) == 1:
                self.image_rows = []
            self.image_rows.append(row)
            if int(line) >= int(totlines):
                self._show_camera_image(int(width), int(totlines))

        def _palette_rgb(self, index: int) -> Tuple[int, int, int]:
            if 0 <= index < len(self.palette):
                return self.palette[index]
            return (index, index, index)

        def _show_camera_image(self, width: int, height: int):
            rgb = bytearray()
            for row in self.image_rows[:height]:
                for v in row:
                    rgb.extend(self._palette_rgb(v))
            if len(rgb) != width * height * 3:
                return
            img = pygame.image.frombuffer(bytes(rgb), (width, height), "RGB")
            self.overlay = []
            # Base class: asks pylink to call draw_line / draw_lozenge. Only possible once pylink
            # has set the image size (__updateimgsize__) during a live camera-image stream.
            if "__imgwidth__" in self.__dict__:
                try:
                    self.draw_cross_hair()
                except Exception:          # pragma: no cover - depends on the tracker
                    self.overlay = []
            img = img.copy()
            for kind, args in self.overlay:
                if kind == "line":
                    pygame.draw.line(img, args[0], args[1], args[2], 1)
                else:
                    pygame.draw.ellipse(img, args[0], args[1], 1)
            img = pygame.transform.scale(img, (width * CAMERA_SCALE, height * CAMERA_SCALE))
            self.image_surface = img
            self._clear()
            rect = img.get_rect(center=(self.width // 2, self.height // 2))
            self.screen.blit(img, rect)
            if self.image_title_text:
                title = self.font.render(self.image_title_text, True, self.fg_color)
                self.screen.blit(title, title.get_rect(midtop=(self.width // 2, rect.bottom + 8)))
            self.flip()

        def _overlay_color(self, colorindex) -> Tuple[int, int, int]:
            # Cross-hair / pupil box colours on the camera image.
            if colorindex in (getattr(pylink, "CR_HAIR_COLOR", -1), getattr(pylink, "PUPIL_HAIR_COLOR", -2)):
                return (255, 255, 255)
            if colorindex == getattr(pylink, "PUPIL_BOX_COLOR", -3):
                return (0, 255, 0)
            if colorindex in (getattr(pylink, "SEARCH_LIMIT_BOX_COLOR", -4),
                              getattr(pylink, "MOUSE_CURSOR_COLOR", -5)):
                return (255, 0, 0)
            return (200, 200, 200)

        def _image_xy(self, x, y):
            w, h = self.image_size
            iw = self.__dict__.get("__imgwidth__", w) or w or 1
            ih = self.__dict__.get("__imgheight__", h) or h or 1
            return (int(x * (w or iw) / iw), int(y * (h or ih) / ih))

        def draw_line(self, x1, y1, x2, y2, colorindex):
            self.overlay.append(("line", (self._overlay_color(colorindex), self._image_xy(x1, y1),
                                          self._image_xy(x2, y2))))

        def draw_lozenge(self, x, y, width, height, colorindex):
            x0, y0 = self._image_xy(x, y)
            x1, y1 = self._image_xy(x + width, y + height)
            self.overlay.append(("lozenge", (self._overlay_color(colorindex),
                                             pygame.Rect(x0, y0, max(1, x1 - x0), max(1, y1 - y0)))))

    return PygameEyeLinkDisplay()
