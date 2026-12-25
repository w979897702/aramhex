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
        if (self.manual or not context or len(slots) not in (3, 4) or not any(slots)
                or any(offer.get("pending_columns", ()))):
            self.cancel()
            return
        if self.context != context or self.slots != slots:
            self.cancel()
        self.context, self.slots = context, slots
        self.seen = monotonic()
        self.misses = 0
        self.active.set()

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
                or any(offer.get("pending_columns", ())) or tuple(offer["slots"]) != self.slots):
            return False
        scan, hwnd, rect = self.context
        # is_foreground 允许助手浮窗获得焦点。自动记录要求前台确实是游戏。
        return (scan == epoch and hwnd and win.foreground_window() == hwnd
                and win.client_rect(hwnd) == rect)

    def poll(self, state, epoch, detector):
        now = monotonic()
        if not self._valid(state, epoch) or now - self.seen > self.TIMEOUT:
            self.cancel()
            return
        if self.candidate and now - self.candidate[2] > self.TIMEOUT:
            self.candidate = None
        if self.misses:
            return
        previous, self.down = self.down, win.left_button_down()
        if previous is not False or not self.down:
            return
        # 最后一次按下优先。点到刷新区、浮窗或未知列也要作废旧候选。
        self.candidate = None
        pos = win.read_cursor_pos()
        if not pos or not detector:
            return
        x, y = pos
        if any(r.left <= x < r.right and r.top <= y < r.bottom for r in win.drawn_rects("ControlPanel")):
            return
        _, hwnd, rect = self.context
        col = detector.column_of(x, y, rect, count=len(self.slots))
        if col is None or not self.slots[col] or win.foreground_window() != hwnd:
            return
        self.candidate = col, self.slots[col], now

    def finish(self, state, epoch):
        try:
            if self.misses != self.CLOSE_READS or not self.candidate or not self._valid(state, epoch):
                return None
            col, aid, at = self.candidate
            if monotonic() - at <= self.TIMEOUT and self.slots[col] == aid:
                return aid
        finally:
            self.reset()
