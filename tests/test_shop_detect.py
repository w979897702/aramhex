import cv2
import numpy as np

from lolhex.vision import shop_detect as shop


def frame(tabs=True, cross=True):
    image = np.full((128, 976, 3), (45, 22, 10), np.uint8)
    gold = (100, 180, 220)
    if tabs:
        for x in (150, 300):
            image[60:65, x:x+30] = gold
    if cross:
        cv2.line(image, (850, 56), (863, 69), gold, 2)
        cv2.line(image, (850, 69), (863, 56), gold, 2)
    return image


def test_two_anchors():
    assert shop.anchors(frame())
    assert not shop.anchors(frame(False)) and not shop.anchors(frame(cross=False))
    assert shop.anchors(None) is None


def test_two_consecutive_frames():
    detector = shop.ShopDetector()
    assert [detector.observe(x) for x in [True, None, True, True, False, None, False, False]] == [
        False, False, False, True, True, True, True, False]


def test_scan_throttle_mask_and_disable(monkeypatch):
    detector = shop.ShopDetector()
    game = shop.Rect(-1920, 50, 1920, 1080)
    roi = shop.shop_region(game)
    masks, calls = [], []
    monkeypatch.setattr(shop.window, "drawn_rects", lambda: masks)
    monkeypatch.setattr(shop.capture, "grab", lambda r: calls.append(r) or frame())
    detector.scan(game, 0, enabled=False)
    detector.scan(game, 1, enabled=True, offer=True)
    assert not calls
    assert not detector.scan(game, 2, enabled=True)
    assert not detector.scan(game, 2.1, enabled=True)
    assert detector.scan(game, 3, enabled=True)
    masks.append(roi)
    assert detector.scan(game, 4, enabled=True) and calls == [roi, roi]
    masks.clear()
    monkeypatch.setattr(shop.capture, "grab", lambda _: None)
    assert detector.scan(game, 5, enabled=True)
    assert not detector.scan(game, 6, enabled=False)


def test_occlusion_has_bounded_hold(monkeypatch):
    detector = shop.ShopDetector()
    detector.observe(True)
    detector.observe(True)
    game = shop.Rect(0, 0, 2560, 1440)
    monkeypatch.setattr(shop.window, "drawn_rects", lambda: [shop.shop_region(game)])
    assert detector.scan(game, 1, enabled=True)
    assert not detector.scan(game, 5.1, enabled=True)


def test_panel_hides_close_cross_but_tabs_remain():
    assert shop.anchors(frame(cross=False), close_masked=True) is None
    assert shop.anchors(frame(False, False), close_masked=True) is False


def test_visible_tabs_keep_open_while_detail_covers_cross(monkeypatch):
    detector = shop.ShopDetector()
    detector.open = True
    game = shop.Rect(0, 0, 1920, 1080)
    roi = shop.shop_region(game)
    masks = [shop.Rect(roi.right - 50, roi.top, 50, roi.height)]
    monkeypatch.setattr(shop.window, "drawn_rects", lambda: masks)
    monkeypatch.setattr(shop.capture, "grab", lambda _: frame(cross=False))
    assert detector.scan(game, 1, enabled=True, offer=True)
    for now in (2, 6, 11):
        assert detector.scan(game, now, enabled=True)
        assert detector._unknown_since is None
