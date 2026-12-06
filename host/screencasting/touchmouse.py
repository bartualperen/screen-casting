"""Touches on a device become mouse input on its monitor.

One finger moves the pointer; a tap clicks, a drag drags; two fingers scroll.

Safety interlock: a button is pressed only after KWin reports the cursor exactly where we
put it on this device's monitor. If the portal maps coordinates anywhere else, no click is
ever sent (the feature switches itself off instead of clicking on another screen).
"""
import logging
import time

from gi.repository import GLib

log = logging.getLogger(__name__)

BTN_LEFT = 0x110
DOWN, MOVE, UP, CANCEL = 0, 1, 2, 3
CONFIRM_TIMEOUT_MS = 400
TOLERANCE = 3.0  # logical pixels


class TouchMouse:
    def __init__(self, monitor, origin, on_failed=None):
        """monitor: VirtualMonitor (RemoteDesktop); origin(): (x, y) of the monitor in the layout."""
        self.monitor = monitor
        self.origin = origin
        self.on_failed = on_failed or (lambda: None)
        self.fingers: dict[int, tuple[float, float]] = {}
        self.primary: int | None = None
        self.target: tuple[float, float] | None = None  # where the pointer should be (local)
        self.want_press = False
        self.release_after_press = False
        self.pressed = False
        self.scroll_y: float | None = None
        self.disabled = False
        self.confirmed_once = False
        self.last: tuple[float, float] | None = None  # last cursor position KWin confirmed (global)
        self._timer = None

    def touch(self, action: int, slot: int, x: float, y: float):
        if self.disabled:
            return
        if action == DOWN:
            self.fingers[slot] = (x, y)
        elif action == MOVE and slot in self.fingers:
            self.fingers[slot] = (x, y)
        elif action in (UP, CANCEL):
            self.fingers.pop(slot, None)

        if len(self.fingers) >= 2 or (self.scroll_y is not None and self.fingers):
            self._scroll()
            return
        if not self.fingers:
            self.scroll_y = None

        if action == DOWN and self.primary is None:
            self.primary = slot
            self._move(x, y)
            self.want_press = True
            self.release_after_press = False
            if self.last is not None:  # same spot again: KWin won't report a move
                self._check(*self.last)
            if self.want_press:
                self._arm_timeout()
        elif slot == self.primary and action == MOVE:
            self._move(x, y)
        elif slot == self.primary and action in (UP, CANCEL):
            self.primary = None
            if self.pressed:
                self.monitor.pointer_button(BTN_LEFT, False)
                self.pressed = False
            elif self.want_press and action == UP:
                self.release_after_press = True  # a quick tap: click once confirmed
            if action == CANCEL:  # the gesture was taken over (e.g. a page swipe): no click at all
                self.want_press = False
                self.release_after_press = False

    def _move(self, x, y):
        self.target = (x, y)
        self.monitor.pointer_move(x, y)

    def _scroll(self):
        if self.pressed:  # a second finger turns a press into scrolling
            self.monitor.pointer_button(BTN_LEFT, False)
            self.pressed = False
        self.want_press = False
        self.primary = None
        y = sum(p[1] for p in self.fingers.values()) / len(self.fingers)
        if self.scroll_y is None:
            self.scroll_y = y
            return
        dy = y - self.scroll_y
        if abs(dy) >= 2:
            self.monitor.pointer_axis(0.0, -dy)
            self.scroll_y = y

    # -- interlock ----------------------------------------------------------------
    def cursor(self, gx: float | None, gy: float | None = None):
        """KWin reports the global cursor position while it is on a device monitor
        (None when it leaves them)."""
        self.last = None if gx is None else (gx, gy)
        if gx is not None:
            self._check(gx, gy)

    def _check(self, gx: float, gy: float):
        if not self.want_press or self.target is None:
            return
        ox, oy = self.origin() or (None, None)
        if ox is None:
            return
        tx, ty = self.target
        if abs(gx - (ox + tx)) <= TOLERANCE and abs(gy - (oy + ty)) <= TOLERANCE:
            self.want_press = False
            self.confirmed_once = True
            self.monitor.pointer_button(BTN_LEFT, True)
            self.pressed = True
            if self.release_after_press:
                self.monitor.pointer_button(BTN_LEFT, False)
                self.pressed = False
                self.release_after_press = False

    def _arm_timeout(self):
        if self._timer:
            GLib.source_remove(self._timer)
        started = time.monotonic()

        def check():
            self._timer = None
            if self.want_press:
                self.want_press = False
                self.release_after_press = False
                if not self.confirmed_once:
                    self.disabled = True
                    log.warning("pointer did not land on the device's monitor (after %.0f ms): touch input off",
                                (time.monotonic() - started) * 1000)
                    self.on_failed()
            return False
        self._timer = GLib.timeout_add(CONFIRM_TIMEOUT_MS, check)
