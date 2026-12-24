"""浮窗在选人、对局和购装期间的显示策略及物理像素定位。"""
from dataclasses import dataclass

from ..vision.window import Rect

FIRST_OFFER_HIDE_SECONDS = 25
PIN_MAX_SECONDS = 300
AUTO_HIDE_SECONDS = 5


@dataclass
class OverlayVisibilityController:
    started: float | None = None
    seen: bool = False
    finished: bool = False
    deadline: float | None = None
    away_since: float | None = None
    manual: bool = False
    shop_was_open: bool = False
    shop_hold: bool = False
    death_seq: int = 0
    death_hold: bool = False
    brief: str = ""
    quiet: bool = False

    @property
    def pinned(self):
        return self.started is not None and not self.finished

    def user_toggle(self, opened):
        self.manual = opened
        self.away_since = None
        self.shop_hold = self.death_hold = False
        if not opened and self.seen:
            self.finished = True
            self.deadline = None

    def observe(self, now, ingame, offer, *, purchased_after_first=False,
                missing=False, death_seq=0, shop_open=False, is_dead=None,
                death_auto_show=True, shop_auto_show=True, expanded=False,
                mode="smart", covered=False, suggestion=False):
        """仅对新事件发布一次操作，手动关闭会消费本次触发。"""
        self.brief = ""
        if not ingame:
            if self.started is not None:
                close = self.manual or self.deadline is not None or self.shop_hold or self.death_hold
                self.__init__()
                return False if close else None
            return None
        if self.started is None:
            self.started = now
            self.manual = False
        quiet = mode == "manual" or (mode == "smart" and covered)
        entered = quiet and not self.quiet
        self.quiet = quiet
        if quiet:
            self.deadline = None
            self.shop_hold = self.death_hold = self.shop_was_open = False
            if mode == "manual":
                self.finished = True
            elif offer:
                self.seen = True
            elif self.seen and not self.finished:
                self.finished = True
                self.brief = "first"
            elif now - self.started >= PIN_MAX_SECONDS:
                self.finished = True
            if death_seq > self.death_seq and death_auto_show and is_dead is not False:
                if mode == "smart" and suggestion and not offer:
                    self.brief = "death"
            if not offer or mode == "manual":
                self.death_seq = death_seq
            if self.manual:
                self.brief = ""
            elif expanded and (entered or shop_open or self.brief):
                return False
            return None
        if offer:
            if not self.finished:
                self.seen = True
            return None
        had_hold = self.shop_hold or self.death_hold or self.deadline is not None
        open_now = False
        opened = shop_open and shop_auto_show
        bought = self.deadline is not None and purchased_after_first
        if not self.finished:
            if self.seen and self.deadline is None:
                if missing:
                    self.finished = True
                else:
                    self.deadline = now + FIRST_OFFER_HIDE_SECONDS
                    open_now = True
            elif self.deadline is not None:
                if bought or (self.shop_was_open and not opened) or now >= self.deadline:
                    self.finished = True
                    self.deadline = None
            elif now - self.started >= PIN_MAX_SECONDS:
                self.finished = True
        if opened and not self.shop_was_open and not self.manual and not bought:
            self.shop_hold = not expanded or had_hold or open_now
            open_now |= self.shop_hold
        if not opened or bought:
            self.shop_hold = False
        self.shop_was_open = opened
        if is_dead is False or not death_auto_show:
            self.death_hold = False
        if death_seq > self.death_seq and death_auto_show and is_dead is not False and not self.manual:
            self.death_hold = True
            open_now = True
        self.death_seq = death_seq
        if self.manual:
            return None
        if open_now:
            self.away_since = None
            return True
        if had_hold and not (self.shop_hold or self.death_hold or self.deadline is not None):
            return False
        return None

    def should_hide(self, now, *, protected):
        if protected or self.manual or self.deadline is not None or self.shop_hold or self.death_hold:
            self.away_since = None
            return False
        if self.away_since is None:
            self.away_since = now
        return now - self.away_since >= AUTO_HIDE_SECONDS


def relative_position(rect, x, y, size):
    return [min(1., max(0., (x - rect.left) / max(1, rect.width - size))),
            min(1., max(0., (y - rect.top) / max(1, rect.height - size)))]


def absolute_position(rect, ratio, size):
    return (rect.left + round(max(0, rect.width - size) * min(1., max(0., ratio[0]))),
            rect.top + round(max(0, rect.height - size) * min(1., max(0., ratio[1]))))


def card_band(boxes):
    known = [b for b in boxes or () if b and len(b) == 4]
    if not known:
        return None
    pad = max(8, max(b[3] - b[1] for b in known) // 2)
    left = min(b[0] for b in known) - pad
    top = min(b[1] for b in known) - pad
    # 四选一卡片更密，标题下方还要留出说明、装备提示和点击区。
    below = pad * (10 if len(boxes) >= 4 else 6)
    return Rect(left, top, max(b[2] for b in known) + pad - left, max(b[3] for b in known) + below - top)


def safe_rect(bounds, desired, band=None):
    """优先原位，再选最近的左右空位；窄屏尝试上下，放不下时暂时隐藏详情。"""
    w, h = desired.width, desired.height
    x = max(bounds.left, min(desired.left, bounds.right - w))
    y = max(bounds.top, min(desired.top, bounds.bottom - h))
    if not band or (x+w <= band.left or x >= band.right or y+h <= band.top or y >= band.bottom):
        return Rect(x, y, w, h)
    for sx in sorted((band.left-w, band.right), key=lambda a: abs(a-x)):
        if bounds.left <= sx <= bounds.right-w:
            return Rect(sx, y, w, h)
    for sy in sorted((band.top-h, band.bottom), key=lambda a: abs(a-y)):
        if bounds.top <= sy <= bounds.bottom-h:
            return Rect(x, sy, w, h)
    return None
