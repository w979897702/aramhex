"""自有发布仓库、镜像回退、静默下载和回大厅提示，所有下载均离线模拟。"""

import hashlib
import json
import sys
from types import SimpleNamespace

import pytest
import requests
from PySide6.QtWidgets import QApplication, QMessageBox

from lolhex import DATA_REPO, GITHUB_REPO, cloud, official, patch, update
from lolhex.config import DEFAULT_UPDATE_MIRRORS, Settings, normalize_update_mirror, resolve_update_mirrors
from lolhex.engine import Engine
from lolhex.ui import mainwindow

MIRROR = "https://proxy.example/"
RAW = f"https://raw.githubusercontent.com/{GITHUB_REPO}/updates"
VERSION = "9.9.9"
BODY = b"AramHex"
SHA = hashlib.sha256(BODY).hexdigest()
INFO = {"version": VERSION, "url": "https://github.com/setup", "file": "AramHex-Setup-9.9.9.exe", "sha256": SHA}
RELEASE = f"https://github.com/{GITHUB_REPO}/releases/download/v{VERSION}"


def response(content):
    r = requests.Response()
    r.status_code = 200
    r._content = content if isinstance(content, bytes) else json.dumps(content).encode()
    r._content_consumed = True
    return r


@pytest.mark.source
def test_only_frozen_build_opens_update_gate(monkeypatch):
    assert GITHUB_REPO == "w979897702/aramhex" and DATA_REPO == "czgreat/aramhex-data"
    assert not official.updatable()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert official.updatable()
    assert not (official.available() or official.expected() or official.broken())


def test_default_mirrors_and_existing_config(tmp_path):
    assert Settings().auto_update and Settings().update_mirror == "auto"
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    assert Settings.load(path).update_mirror == "auto"
    assert resolve_update_mirrors(" AuTo ") == list(DEFAULT_UPDATE_MIRRORS) == [
        "https://gh-proxy.org/", "https://hk.gh-proxy.com/", "https://ghproxy.net/"]
    assert resolve_update_mirrors(MIRROR.rstrip("/")) == [MIRROR]
    for empty in (None, "", "http://unsafe.example"):
        assert resolve_update_mirrors(empty) == []
    for sequence in (tuple, list):
        choices = sequence([MIRROR, "auto", "bad", MIRROR.rstrip("/"), "", "https://other.example"])
        assert resolve_update_mirrors(choices) == [MIRROR, "https://other.example/"]


@pytest.mark.parametrize("extra", [{}, {"user_set": []}, {"user_set": ["auto_update"]}])
def test_migrate_unmodified_direct_mirror_before_user_inference(tmp_path, extra):
    path = tmp_path / "config.json"
    data = dict(install_id="1234567890abcdef", auto_update=False, update_mirror="", **extra)
    path.write_text(json.dumps(data), encoding="utf-8")
    s = Settings.load(path)
    assert s.update_mirror == "auto" and "update_mirror" not in s.user_set
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["update_mirror"] == "auto" and saved["install_id"] == data["install_id"]
    assert "update_mirror" not in saved["user_set"]
    if "user_set" in extra:
        assert saved["user_set"] == extra["user_set"]
    else:
        assert "auto_update" in saved["user_set"]
    assert Settings.load(path).update_mirror == "auto"


@pytest.mark.parametrize("value", [None, "http://unsafe.example", "   "])
def test_invalid_mirror_stays_direct_after_save(tmp_path, value):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(dict(update_mirror=value, user_set=[])), encoding="utf-8")
    s = Settings.load(path)
    assert s.update_mirror == "" and s.save(path)
    assert Settings.load(path).update_mirror == ""


@pytest.mark.parametrize("value, expected", [
    ("auto", "auto"), (" AUTO ", "auto"),
    ("", ""), ("  https://proxy.example  ", MIRROR), (MIRROR + "gh///", MIRROR + "gh/"),
    ("https://proxy.example:8443", "https://proxy.example:8443/"), ("http://proxy.example", ""),
    ("https://", ""), ("https://a:b@host", ""), ("https://host:65536", ""), ("https://a b", ""),
    ("https://host?url=", ""), ("https://host/#", ""), ("https://[", ""), ("https://a\\b", ""), (None, ""),
])
def test_update_settings(tmp_path, value, expected):
    assert normalize_update_mirror(value) == expected
    path = tmp_path / "config.json"
    data = dict(auto_update=False, update_mirror=value, user_set=["update_mirror"])
    path.write_text(json.dumps(data), encoding="utf-8")
    s = Settings.load(path)
    assert not s.auto_update and s.update_mirror == expected
    assert s.save(path)
    assert json.loads(path.read_text(encoding="utf-8"))["update_mirror"] == expected


@pytest.mark.parametrize("direct_ok", [True, False])
def test_digest_preferred_and_sums_fallback(signed_metadata, monkeypatch, direct_ok):
    calls = []
    setup = dict(name=INFO["file"], digest="sha256:" + SHA, browser_download_url=INFO["url"])
    url = INFO["url"] + "/sums"

    def get(target, **kwargs):
        calls.append(target)
        if target == update.API:
            return response(dict(tag_name="v" + VERSION, assets=[setup, dict(name=update.SUMS, browser_download_url=url)]))
        if target == url and not direct_ok:
            raise requests.ConnectionError("直连失败")
        return response(f"{SHA} *{INFO['file']}".encode())

    monkeypatch.setattr(requests, "get", get)
    assert update.check("1.0.0", mirror=MIRROR)["sha256"] == SHA
    assert calls == [update.API]
    del setup["digest"]
    assert update.check("1.0.0", mirror=MIRROR)["sha256"] == SHA
    assert calls[1:] == [update.API, url] + ([] if direct_ok else [MIRROR + url])


def test_api_unreachable_only_offers_patch_without_sha(signed_metadata, monkeypatch, tmp_path):
    def get(url, **kwargs):
        if url == MIRROR + RAW + "/manifest.json":
            return response({"version": VERSION})
        if url.endswith(update.SUMS):
            return response(b"invalid")
        raise requests.ConnectionError("直连失败")

    monkeypatch.setattr(requests, "get", get)
    info = update.check("1.0.0", strict=True, mirror=MIRROR)
    assert info["version"] == VERSION and not info["url"] and not info["sha256"]
    with pytest.raises(ValueError, match="SHA-256"):
        update.download(info, folder=tmp_path, mirror=MIRROR)
    assert not update.VERSION_MIRRORS


def test_api_unreachable_auto_finds_full_installer(signed_metadata, monkeypatch):
    calls = []
    first, second, _ = DEFAULT_UPDATE_MIRRORS
    manifest = RAW + "/manifest.json"
    sums = RELEASE + "/" + update.SUMS

    def get(url, **kwargs):
        calls.append(url)
        if url == update.API:
            raise requests.Timeout("直连超时")
        if url == second + manifest:
            return response({"version": VERSION, "url": "https://untrusted.example/setup.exe"})
        if url == second + sums:
            return response(f"{SHA}  {INFO['file']}".encode())
        raise requests.ConnectionError("线路不通")

    monkeypatch.setattr(requests, "get", get)
    info = update.check("1.0.0", strict=True, mirror="auto")
    assert calls == [update.API, first + manifest, second + manifest, second + sums]
    assert info["version"] == VERSION and info["file"] == INFO["file"]
    assert info["url"] == RELEASE + "/" + INFO["file"] and info["sha256"] == SHA


def test_direct_manifest_and_sums_avoid_accelerators(signed_metadata, monkeypatch):
    def get(url, **kwargs):
        if url == update.API:
            raise requests.ConnectionError("接口离线")
        if url == RAW + "/manifest.json":
            return response({"version": VERSION})
        assert url == RELEASE + "/" + update.SUMS
        return response(f"{SHA} *{INFO['file']}".encode())

    monkeypatch.setattr(requests, "get", get)
    assert update.check("1.0.0", mirror="auto")["sha256"] == SHA


@pytest.mark.parametrize("success", [1, 2, 3])
def test_auto_download_switches_and_verifies(monkeypatch, tmp_path, success):
    calls = []
    urls = [p + INFO["url"] for p in (*DEFAULT_UPDATE_MIRRORS, "")]

    def get(url, **kwargs):
        calls.append(url)
        if url == urls[0]:
            raise requests.ConnectionError("首条线路离线")
        if url == urls[success]:
            return response(BODY)
        if url == urls[2]:
            raise update.SlowDownload()
        return response(b"bad")

    monkeypatch.setattr(cloud, "get_update", get)
    path = update.download(INFO, folder=tmp_path, mirror="auto")
    assert calls == urls[:success + 1] and path.read_bytes() == BODY
    calls.clear()
    with pytest.raises(ValueError, match="校验失败"):
        update.download(dict(INFO, sha256="0" * 64), folder=tmp_path, mirror="auto")
    assert calls == urls and list(tmp_path.iterdir()) == [path] and path.read_bytes() == BODY


@pytest.mark.source
def test_auto_patch_sources_and_manifest_order():
    direct = [RAW + "-v" + VERSION, RAW]
    proxies = [prefix + url for prefix in DEFAULT_UPDATE_MIRRORS for url in direct]
    assert patch.sources_for(VERSION, "auto") == proxies + direct
    assert patch.manifest_sources(VERSION, "auto") == direct + proxies
    assert patch.sources_for(VERSION, "") == patch.manifest_sources(VERSION, "") == direct


def test_auto_patch_recovers_at_second_node(signed_metadata, tmp_path, monkeypatch):
    calls = []
    second = DEFAULT_UPDATE_MIRRORS[1] + RAW + "-v" + VERSION
    manifest = dict(schema_version=1, version=VERSION, files={patch.EXE: dict(size=len(BODY), sha256=SHA)},
                    patchable=[patch.EXE])

    def get(url, **kwargs):
        calls.append(url)
        if url == second + "/manifest.json":
            return response(manifest)
        if url == second + "/files/" + patch.EXE:
            return response(BODY)
        raise requests.ConnectionError("线路不通")

    monkeypatch.setattr(cloud, "get_update", get)
    (tmp_path / patch.EXE).write_bytes(b"old")
    prepared = patch.prepare(VERSION, root=tmp_path, mirror="auto")
    assert calls[:-1] == [base + "/manifest.json" for base in patch.manifest_sources(VERSION, "auto")[:5:2]]
    assert calls[-1] == second + "/files/" + patch.EXE
    assert (prepared.staging / patch.EXE).read_bytes() == BODY
    patch.discard_prepared(prepared)


@pytest.mark.parametrize("failure", ["断线", "过慢", "校验失败"])
def test_installer_fallback_and_sha(monkeypatch, tmp_path, failure):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        if url.startswith(MIRROR):
            if failure == "断线":
                raise requests.ConnectionError("断线")
            if failure == "过慢":
                raise update.SlowDownload()
            return response(b"bad")
        return response(BODY)

    monkeypatch.setattr(cloud, "get_update", get)
    path = update.download(INFO, folder=tmp_path, mirror=MIRROR)
    assert path.read_bytes() == BODY and calls == [MIRROR + INFO["url"], INFO["url"]]
    with pytest.raises(ValueError, match="校验失败"):
        update.download(dict(INFO, sha256="0" * 64), folder=tmp_path, mirror=MIRROR)
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == BODY


@pytest.mark.source
@pytest.mark.parametrize("direct_manifest", [True, False])
def test_patch_manifest_direct_files_accelerated(signed_metadata, tmp_path, monkeypatch, direct_manifest):
    monkeypatch.setattr(official, "updatable", lambda: True)
    direct = [RAW + "-v" + VERSION, RAW]
    proxies = [MIRROR + url for url in direct]
    assert patch.sources_for(VERSION, MIRROR) == proxies + direct
    assert patch.manifest_sources(VERSION, MIRROR) == direct + proxies
    manifest = dict(schema_version=1, version=VERSION, files={patch.EXE: dict(size=len(BODY), sha256=SHA)},
                    patchable=[patch.EXE])
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        if url.endswith("manifest.json"):
            if direct_manifest or url.startswith(MIRROR):
                return response(manifest)
        elif not url.startswith(MIRROR) or not direct_manifest:
            return response(BODY)
        raise requests.ConnectionError("这条线路不可用")

    monkeypatch.setattr(cloud, "get_update", get)
    (tmp_path / patch.EXE).write_bytes(b"old")
    prepared = patch.prepare(VERSION, root=tmp_path, mirror=MIRROR)
    assert (prepared.staging / patch.EXE).read_bytes() == BODY and (tmp_path / patch.EXE).read_bytes() == b"old"
    assert calls[0] == direct[0] + "/manifest.json"
    files = [url for url in calls if "/files/" in url]
    assert files[0].startswith(MIRROR)
    assert files[-1].startswith(RAW if direct_manifest else MIRROR)
    patch.discard_prepared(prepared)


@pytest.fixture
def window(store, tmp_path, monkeypatch, registry):
    app = QApplication.instance() or QApplication([])
    engine = Engine(Settings(seen_welcome=True), home=tmp_path, store=store)
    win = mainwindow.MainWindow(engine, SimpleNamespace(set_visible=lambda *_: None))
    win.timer.stop()
    win._notify_timer.stop()
    win._update_timer.stop()
    monkeypatch.setattr(patch, "install_root", lambda: tmp_path)
    monkeypatch.setattr(mainwindow, "is_portable", lambda: False)
    monkeypatch.setattr(QMessageBox, "information", lambda *a: pytest.fail("后台不应弹提示"))
    monkeypatch.setattr(QMessageBox, "exec", lambda *a: pytest.fail("后台不应抢焦点"))
    monkeypatch.setattr(win, "_offer_manual", lambda *a: pytest.fail("不应弹手动下载框"))
    yield win
    win._discard_staged_update()
    win.deleteLater()
    engine.stop()
    app.processEvents()


def finish_download(win):
    assert win._worker.wait(5000)
    for _ in range(3):
        QApplication.processEvents()
    assert win._worker is None


@pytest.mark.parametrize("kind", ["patch", "installer"])
def test_silent_lifecycle(window, monkeypatch, tmp_path, kind):
    win = window
    win.engine._set(phase="ingame")
    staging = tmp_path / "staging"
    staging.mkdir()
    prepared = patch.PreparedPatch(tmp_path, VERSION, [], [], staging, {}, {})
    payload = prepared if kind == "patch" else str(tmp_path / INFO["file"])
    calls = []

    def prepare(version, *args, **kwargs):
        calls.append(kwargs["mirror"])
        if kind == "installer":
            raise patch.NeedFullInstall()
        return prepared

    def download(info, *args, **kwargs):
        calls.append((kwargs["mirror"], kwargs["slow_bps"]))
        return payload

    monkeypatch.setattr(patch, "prepare", prepare)
    monkeypatch.setattr(update, "download", download)
    win._update_found(INFO)
    assert win._worker.silent
    finish_download(win)
    assert calls == (["auto"] if kind == "patch" else ["auto", ("auto", 50000)])
    assert win._staged_update == dict(kind=kind, version=VERSION, payload=payload, prompted=False)
    win._notify_tick()
    win.engine._set(phase="client", champ_select={"bench": []})
    win._notify_tick()
    win.engine._set(champ_select=None)
    win._popup_open = True
    win._notify_tick()
    win._popup_open = False
    prompts, applied = [], []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: prompts.append(box.text()))
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box.defaultButton())
    monkeypatch.setattr(win, "_apply_patch" if kind == "patch" else "_install", applied.append)
    win._notify_tick()
    win._update_found(INFO)
    win._notify_tick()
    assert len(prompts) == 1 and VERSION in prompts[0] and not applied
    assert win.btn_update.text() == "立即重启更新"
    win.btn_update.click()
    win._discard_staged_update()
    assert applied == [payload] and staging.exists()


@pytest.mark.parametrize("error", [patch.PathTooLong, patch.NotWritable, patch.NeedFullInstall,
                                   requests.ConnectionError, update.SlowDownload])
def test_silent_failure_once(window, monkeypatch, error):
    def fail(*a, **kw):
        raise error("下载失败")

    monkeypatch.setattr(patch, "prepare", fail)
    monkeypatch.setattr(mainwindow, "is_portable", lambda: True)
    monkeypatch.setattr(update, "pan_links", lambda: pytest.fail("静默失败不获取网盘信息"))
    window._update_found(INFO)
    finish_download(window)
    assert window._silent_failed_version == VERSION and window.btn_update.isEnabled()
    window._update_found(INFO)
    assert window._worker is None and not window._staged_update


def test_replace_and_quit_cleanup(window, tmp_path):
    window.engine._set(phase="ingame")
    for name in ("first", "second"):
        staging = tmp_path / name
        staging.mkdir()
        window._on_staged_patch(patch.PreparedPatch(tmp_path, VERSION, [], [], staging, {}, {}))
    assert not (tmp_path / "first").exists() and staging.exists()
    window._discard_staged_update()
    assert not staging.exists()


def test_manual_choices_without_pan(window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "exec", lambda box: None)
    choices = []

    def copy(box):
        choices.append([b.text() for b in box.buttons()])
        return next(b for b in box.buttons() if b.text() == "复制链接")

    monkeypatch.setattr(QMessageBox, "clickedButton", copy)
    window._update_info = dict(INFO, url=RELEASE + "/" + INFO["file"])
    mainwindow.MainWindow._offer_manual(window, "失败", {})
    assert "网盘下载" not in choices[-1] and "直链下载" in choices[-1] and "GitHub 发布页" in choices[-1]
    assert QApplication.clipboard().text() == DEFAULT_UPDATE_MIRRORS[0] + window._update_info["url"]
    window._update_info = {}
    mainwindow.MainWindow._offer_manual(window, "失败", {})
    assert "直链下载" not in choices[-1] and QApplication.clipboard().text() == update.RELEASES_PAGE


@pytest.mark.parametrize("full", [False, True])
def test_bad_signature_only_links_to_release(window, monkeypatch, full):
    def reject(*a, **kw):
        raise mainwindow.update_signatures.SignatureError("签名不匹配")

    def need_full(*a, **kw):
        raise patch.NeedFullInstall()

    monkeypatch.setattr(patch, "prepare", need_full if full else reject)
    monkeypatch.setattr(update, "download", reject if full else lambda *a, **kw: pytest.fail("禁止降级"))
    monkeypatch.setattr(update, "pan_links", lambda: pytest.fail("不应请求网盘"))
    window._update_info = dict(INFO, url=RELEASE + "/" + INFO["file"])
    worker = mainwindow.UpdateWorker("download", window._update_info, mirror="auto")
    errors = []
    worker.manual.connect(lambda reason, links: errors.append((reason, links)))
    worker.run()
    (reason, links), = errors
    assert "签名校验失败" in reason
    monkeypatch.setattr(QMessageBox, "exec", lambda box: None)
    def copy(box):
        assert {b.text() for b in box.buttons()} == {"GitHub 发布页", "复制链接", "取消"}
        return next(b for b in box.buttons() if b.text() == "复制链接")
    monkeypatch.setattr(QMessageBox, "clickedButton", copy)
    mainwindow.MainWindow._offer_manual(window, reason, links)
    assert QApplication.clipboard().text() == update.RELEASES_PAGE


def test_data_failure_clears_only_after_new_success(window, monkeypatch):
    window.show()
    store = window.engine.store
    store.data_updated_at = 100
    monkeypatch.setattr(window, "_busy", lambda: True)
    window._manual_data_result(mainwindow.DATA_SYNC_FAILED)
    for stamp, error in [(100, None), (101, "超时")]:
        store.data_updated_at, store.sync_error = stamp, error
        window.refresh()
        assert "同步失败" in window.about_data.text() and window._deferred_toast
    store.sync_error = None
    window.refresh()
    assert not window._data_msg and "同步失败" not in window.about_data.text()
    assert not window._deferred_toast


def test_incomplete_rollback_banner_and_delayed_sync_error(window, monkeypatch):
    window.show()

    def broken(*a, **k):
        raise patch.IncompleteRollback("上次更新未完整还原")

    monkeypatch.setattr(patch, "prepare", broken)
    monkeypatch.setattr(window, "_busy", lambda: False)
    messages = []
    monkeypatch.setattr(window, "_toast", messages.append)
    window._update_found(dict(INFO, url=None))
    if not window._worker:
        window._start_update(silent=True)
    finish_download(window)
    window.refresh()
    assert not window.repair_notice.isHidden()
    worker = mainwindow.UpdateWorker("check", parent=window, data_sync=lambda: mainwindow.DATA_SYNC_FAILED)
    worker._check_data()
    window.refresh()
    assert "同步失败" in window.about_data.text()
    assert "没连上" in messages[-1]


def test_settings_controls(window):
    combo, editor = window.set_update_mirror, window.set_update_mirror_custom
    assert combo.currentData() == "auto" and editor.isHidden()
    assert [combo.itemData(i) for i in range(combo.count())] == ["auto", *DEFAULT_UPDATE_MIRRORS, "", "custom"]
    assert "签名验证" in combo.toolTip() and "缺签" in combo.toolTip() and "自动拒绝" in combo.toolTip()
    assert "第三方" in combo.toolTip() and "仅填写可信 HTTPS 加速前缀" in editor.toolTip()
    window.set_auto_update.click()
    assert "update_mirror" not in Settings.load().user_set
    for value in (*DEFAULT_UPDATE_MIRRORS, ""):
        combo.setCurrentIndex(combo.findData(value))
        assert editor.isHidden() and Settings.load().update_mirror == value
    combo.setCurrentIndex(combo.findData("custom"))
    assert not editor.isHidden()
    editor.setText("http://invalid.example")
    editor.editingFinished.emit()
    assert editor.text() == "http://invalid.example" and Settings.load().update_mirror == ""
    assert not window.mirror_error.isHidden() and not window.save_hint.text()
    editor.setText("https://another.example")
    editor.editingFinished.emit()
    saved = Settings.load()
    assert not saved.auto_update and saved.update_mirror == editor.text() == "https://another.example/"
    assert window.mirror_error.isHidden()
    combo.setCurrentIndex(0)
    assert editor.isHidden() and Settings.load().update_mirror == "auto"


def test_select_direct_mirror_persists_across_restart(window):
    combo = window.set_update_mirror
    combo.setCurrentIndex(combo.findData(""))
    saved = Settings.load()
    assert saved.update_mirror == "" and "update_mirror" in saved.user_set
    window.set_auto_update.click()
    assert Settings.load().update_mirror == ""


def test_check_to_download_then_confirm_in_lobby(window, tmp_path, monkeypatch):
    prepared = patch.PreparedPatch(tmp_path, VERSION, [], [], tmp_path / "ready", {}, {})
    calls = []

    def check(current, *, strict, mirror):
        calls.append((strict, mirror))
        return INFO

    monkeypatch.setattr(cloud, "refresh", lambda: {})
    monkeypatch.setattr(update, "check", check)
    monkeypatch.setattr(patch, "prepare", lambda *a, **k: prepared)
    monkeypatch.setattr(QMessageBox, "exec", lambda box: calls.append(box.text()))
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: next(
        b for b in box.buttons() if b.text() == "立即重启更新"))
    monkeypatch.setattr(window, "_apply_patch", calls.append)
    window.check_update()
    assert window._worker.wait(5000)
    QApplication.processEvents()
    if window._worker:
        finish_download(window)
    assert calls[0] == (False, "auto") and VERSION in calls[1] and calls[2] == prepared
    assert window._staged_update is None


def test_restart_rechecks_game_and_installer_hash(window, tmp_path, monkeypatch):
    window._update_info = INFO
    path = tmp_path / INFO["file"]
    path.write_bytes(BODY)
    errors = []
    monkeypatch.setattr(window, "_update_failed", errors.append)
    monkeypatch.setattr(update, "launch_installer", lambda *_: pytest.fail("不应启动安装程序"))
    monkeypatch.setattr(QMessageBox, "exec", lambda box: window.engine._set(phase="ingame"))
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: next(
        b for b in box.buttons() if b.text() == "立即重启更新"))
    window._on_staged_installer(str(path))
    assert window._staged_update and not window._staged_update["prompted"]
    window.engine._set(phase="client")
    path.write_bytes(b"changed")
    window.btn_update.click()
    assert errors and "校验失败" in errors[0]
