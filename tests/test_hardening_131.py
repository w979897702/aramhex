"""1.3.1 加固：设置文件怪值、云控链接只收 https、官网安装包地址只收 https。"""
import json
import logging

import pytest

from lolhex import cloud, update
from lolhex.config import Settings


def _load(tmp_path, data):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"install_id": "0123456789abcdef", **data}), encoding="utf-8")
    return Settings.load(p)


@pytest.mark.parametrize("key, raw, want, warn", [
    ("scan_interval_ms", -5, 50, True), ("scan_interval_ms", 10 ** 9, 5000, True), ("scan_interval_ms", "快", 300, True),
    ("scan_interval_ms", 300.0, 300, False), ("scan_interval_ms", 300.5, 300, True), ("scan_interval_ms", True, 300, True),
    ("recheck_seconds", 0, 0.5, True), ("recheck_seconds", 7, 7.0, False), ("match_threshold", 1000, 100.0, True),
    ("low_match_reads", 0, 1, True), ("vision_eco", "yes", False, True), ("riot_id", 123, "", True),
    ("color_check", None, "log", True),
])
def test_odd_values_go_back_to_default_or_range(tmp_path, caplog, key, raw, want, warn):
    with caplog.at_level(logging.WARNING):
        s = _load(tmp_path, {key: raw})
    got = getattr(s, key)
    assert got == want and type(got) is type(want)
    assert ("怪值" in caplog.text) is warn


def test_nan_from_hand_edit(tmp_path):
    p = tmp_path / "config.json"
    p.write_text('{"install_id": "0123456789abcdef", "pending_seconds": NaN, "fallback_scan_s": Infinity}',
                 encoding="utf-8")
    s = Settings.load(p)
    assert s.pending_seconds == Settings.pending_seconds and s.fallback_scan_s == Settings.fallback_scan_s


def test_normal_file_is_untouched(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        s = _load(tmp_path, {"scan_interval_ms": 500, "riot_id": "提莫#1", "send_usage": False})
    assert s.scan_interval_ms == 500 and s.riot_id == "提莫#1" and s.send_usage is False
    assert "怪值" not in caplog.text


def test_notice_and_download_links_must_be_https():
    out = cloud._merge({"notice": {"id": "n", "text": "公告", "url": "file:///C:/Windows/system32/calc.exe"},
                        "downloads": {"setup": "javascript:alert(1)", "portable": "https://pan.example/p"}})
    assert out["notice"] == {"id": "n", "text": "公告"}
    assert out["downloads"] == {"portable": "https://pan.example/p"}


@pytest.mark.site
@pytest.mark.parametrize("url, ok", [("https://dl.example/AramHex-Setup-1.3.1.exe", True),
                                     ("http://dl.example/AramHex-Setup-1.3.1.exe", False),
                                     ("file:///C:/x.exe", False)])
def test_site_installer_url_must_be_https(monkeypatch, url, ok):
    body = {"version": "1.3.1", "setup": {"name": "AramHex-Setup-1.3.1.exe", "sha256": "a" * 64, "url": url}}

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return body
    monkeypatch.setattr(cloud, "get_update", lambda *a, **k: R())
    info = update.check_site("1.3.0", 5, "https://site.example/u/latest.json")
    assert (info["url"] == url) is ok and info["mirror"] is (not ok)
