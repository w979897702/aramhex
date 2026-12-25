"""只使用临时目录、虚拟连接和内置快照。"""
import json
import os
import time
from unittest.mock import Mock

import pytest
import requests

from conftest import make_dataset
from lolhex import cloud, patch, update
from lolhex.data import icons, public, store
from lolhex.ui.data_status import data_status_html
from lolhex.ui.overlay import bench_grade
from scripts import check_release_data


def reply(payload, status=200):
    r = requests.Response()
    r._content = payload
    r._content_consumed = True
    r.status_code = status
    return r


def test_manifest_not_found_tries_branch_and_speed_probes_once(monkeypatch):
    urls = patch._github_sources("1.2.3")
    manifest = dict(schema_version=1, version="1.2.3", files={}, patchable=[])
    get = Mock(side_effect=[reply(b"", 404), reply(json.dumps(manifest).encode()), reply(b"", 404)])
    monkeypatch.setattr(cloud, "get_update", get)
    assert patch.fetch_manifest("1.2.3", urls)[1] == urls[1]
    get = Mock(return_value=reply(b"abc"))
    monkeypatch.setattr(cloud, "get_update", get)
    assert patch.rank_by_speed(urls, "test") == urls
    get.assert_called_once()


@pytest.mark.parametrize("status", [403, 404, 503])
def test_probe_http_failure_tries_next_path_not_failed_tag(monkeypatch, status):
    tag, branch = patch._github_sources("1.2.3")
    get = Mock(side_effect=[reply(b"", status), reply(b"ok", 206)])
    monkeypatch.setattr(cloud, "get_update", get)
    assert patch.rank_by_speed([tag, branch], "test", prefer=[tag]) == [branch, tag]
    assert [c.args[0] for c in get.call_args_list] == [f"{base}/files/test" for base in (tag, branch)]
    first, second = get.call_args_list
    assert 0 < second.kwargs["timeout"] <= first.kwargs["timeout"] <= 3


@pytest.mark.parametrize("error", [requests.ConnectionError, requests.Timeout])
def test_probe_connection_failure_stops_whole_host(monkeypatch, error):
    urls = patch._github_sources("1.2.3")
    get = Mock(side_effect=error("线路离线"))
    monkeypatch.setattr(cloud, "get_update", get)
    assert patch.rank_by_speed(urls, "test") == urls
    get.assert_called_once()


@pytest.mark.parametrize("prefix", ["", "https://mirror.example/"])
def test_raw_reuses_session_skips_pack_and_retries(tmp_path, monkeypatch, prefix):
    source = tmp_path / "source"
    manifest = make_dataset(source, bands=False)
    attempts = []

    def get(url, **kwargs):
        attempts.append(url)
        assert not url.endswith(".pack.xz")
        if len(attempts) == 1:
            raise requests.Timeout()
        return reply((source / url.split("/" + manifest["path"] + "/")[1]).read_bytes())

    session = Mock(get=get)
    factory = Mock(return_value=session)
    monkeypatch.setattr(cloud, "update_session", factory)
    public.download(prefix + public.RAW_BASE, manifest, tmp_path / "dest")
    factory.assert_called_once()
    session.close.assert_called_once()
    assert attempts[0] == attempts[1] and len(attempts) == 1 + len(manifest["files"])


def test_only_clean_known_objects(tmp_path, monkeypatch):
    monkeypatch.setattr(update.tempfile, "gettempdir", lambda: str(tmp_path))
    folder = tmp_path / "aramhex-update"
    folder.mkdir()
    for name in ("AramHex-Setup-1.2.2.exe", "AramHex-Setup-1.2.3.exe", "AramHex-Setup-1.2.4.exe",
                 "AramHex-Setup-1.2.exe", "other.exe"):
        (folder / name).touch()
    update.cleanup_installers("1.2.3")
    assert {p.name for p in folder.iterdir()} == {"AramHex-Setup-1.2.4.exe", "AramHex-Setup-1.2.exe", "other.exe"}
    stage = tmp_path / patch.STAGE_ROOT
    old = stage / "p-one"
    old.mkdir(parents=True)
    (stage / "p-file").touch()
    (stage / "other").mkdir()
    marker = tmp_path / patch.ROLLBACK_INCOMPLETE
    marker.touch()
    patch.cleanup_stages(tmp_path)
    assert old.is_dir()
    marker.unlink()
    patch.cleanup_stages(tmp_path)
    assert {p.name for p in stage.iterdir()} == {"p-file", "other"}


def test_reparse_points_skipped(tmp_path, monkeypatch):
    import stat
    from types import SimpleNamespace
    stage = tmp_path / patch.STAGE_ROOT / "p-linked"
    stage.mkdir(parents=True)
    installer = tmp_path / "aramhex-update" / "AramHex-Setup-1.2.3.exe"
    installer.parent.mkdir()
    installer.touch()
    monkeypatch.setattr(update.tempfile, "gettempdir", lambda: str(tmp_path))
    original = type(stage).lstat

    def lstat(path):
        result = original(path)
        if path in (stage, installer):
            return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return result

    monkeypatch.setattr(type(stage), "lstat", lstat)
    patch.cleanup_stages(tmp_path)
    update.cleanup_installers("1.2.3")
    assert stage.is_dir() and installer.is_file()


def test_managed_store_no_duplicate_and_loading(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "bundled_static", lambda: pytest.fail("重复读取"))
    st = public.PublicStore(tmp_path, managed_official=True, defer_dataset=True)
    assert st.static["heroes"] and "统计数据加载中…" in data_status_html(st.status())
    st.load_initial_dataset()
    assert "加载中" not in data_status_html(st.status())


def test_expired_external_icon_refreshes(tmp_path, monkeypatch):
    cache = icons.IconCache(tmp_path, allow_network=False)
    cache.external_enabled = True
    fetch = Mock()
    monkeypatch.setattr(cache, "_fetch", fetch)
    path = tmp_path / "ext" / "item-999999.abc.png"
    path.parent.mkdir()
    path.touch()
    icon = "assets/resources/items/999999.abc.webp"
    assert cache.external("item", 999999, icon) == path.as_posix()
    fetch.assert_not_called()
    os.utime(path, (0, time.time() - icons.MAX_AGE_S - 1))
    assert cache.external("item", 999999, icon) == path.as_posix()
    fetch.assert_called_once_with(path, icon)
    cache.close()


def test_release_gate_and_bench_grades(tmp_path):
    assert not check_release_data.combat_problems()
    (tmp_path / "static_bundled.json").write_text("{}")
    assert "缺少英雄列表" in check_release_data.combat_problems(tmp_path)[0]
    (tmp_path / "static_bundled.json").write_text('{"heroes":{"1":{},"2":{}}}')
    assert len(check_release_data.combat_problems(tmp_path)) == 2
    for name in ("spell_cooldowns", "aram_balance"):
        (tmp_path / (name + ".json")).write_text('{"heroes":{"1":{"Q":false}}}')
    problems = check_release_data.combat_problems(tmp_path)
    assert len(problems) == 4 and sum("覆盖不足" in x for x in problems) == 2
    for grade in "SABCD":
        assert bench_grade(dict(grade=grade, fills_gap=True)) == "补·" + grade
        assert bench_grade(dict(grade=grade)) == grade
