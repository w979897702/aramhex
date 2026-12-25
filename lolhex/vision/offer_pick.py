"""在引擎锁内跟踪本轮点选。只保留候选列、海克斯编号和时间，不保存光标坐标。"""
from threading import Event
from time import monotonic

from . import window as win


class OfferPicker:
    TIMEOUT = 3.5
    CLOSE_READS = 3

    def __init__(self):
        self.active = Event()
        self.reset()

    def reset(self):
        self.manual = False
        self.cancel()

    def cancel(self, *, manual=False):
        self.manual |= manual
        self.active.clear()
        self.context = None
        self.slots = ()
        self.down = None
        self.candidate = None
        self.misses = 0

    def show(self, offer):
        context = offer.get("_scan_context")
        slots = tuple(offer["slots"])
        if self.manual or not context or len(slots) not in (3, 4) or not any(slots):
            self.cancel()
            return
        if self.context != context or len(self.slots) != len(slots):
            self.cancel()
        elif self.candidate and slots[self.candidate[0]] != self.candidate[1]:
            self.candidate = None
        self.mask(offer.get("pending_columns", ()))
        self.context, self.slots = context, slots
        self.seen = monotonic()
        self.misses = 0
        self.active.set()

    def mask(self, pending):
        if self.candidate and self.candidate[0] < len(pending) and pending[self.candidate[0]]:
            self.candidate = None

    def miss(self):
        # 关闭宽限期间继续检查前台，但不能再把游戏中的普通点击算作选卡。
        self.down = None
        self.misses += 1
        if not self.candidate:
            self.cancel()

    def _valid(self, state, epoch):
        offer = state.get("offer")
        if (not self.context or state.get("phase") != "ingame" or not state.get("offer_visible")
                or not offer or offer.get("_scan_context") != self.context
                or state["vision"].get("status") == "paused" or state.get("shard_screen")
                or tuple(offer["slots"]) != self.slots):
            return False
        scan, hwnd, rect = self.context
        # is_foreground 允许助手浮窗获得焦点。自动记录要求前台确实是游戏。
        return (scan == epoch and hwnd and win.foreground_window() == hwnd
                and win.client_rect(hwnd) == rect)

    def poll(self, state, epoch, detector):
        now = monotonic()
        if not self._valid(state, epoch) or (not self.misses and now - self.seen > self.TIMEOUT):
            self.cancel()
            return
        if self.candidate and now - self.candidate[2] > self.TIMEOUT:
            self.candidate = None
        if self.misses:
            if not self.candidate:
                self.cancel()
            return
        previous, self.down = self.down, win.left_button_down()
        if previous is not False or not self.down:
            return
        # 选卡后常立即点地板或小地图，只有新的有效选卡才能替换候选。
        pos = win.read_cursor_pos()
        if not pos or not detector:
            return
        x, y = pos
        if any(r.left <= x < r.right and r.top <= y < r.bottom for r in win.drawn_rects("ControlPanel")):
            return
        _, hwnd, rect = self.context
        col = detector.column_of(x, y, rect, count=len(self.slots))
        pending = state["offer"].get("pending_columns", ())
        if (col is None or (col < len(pending) and pending[col])
                or win.foreground_window() != hwnd):
            return
        if not self.slots[col]:
            self.candidate = None
            return
        self.candidate = col, self.slots[col], now
        return True

    def finish(self, state, epoch):
        try:
            if self.misses != self.CLOSE_READS or not self.candidate or not self._valid(state, epoch):
                return None
            col, aid, at = self.candidate
            self.mask(state["offer"].get("pending_columns", ()))
            if self.candidate and monotonic() - at <= self.TIMEOUT and self.slots[col] == aid:
                return aid
        finally:
            self.reset()
