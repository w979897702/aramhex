"""更新信任边界、发布签名和加速线路的离线回归。"""
import hashlib
import json
from pathlib import Path
import runpy
import secrets
from threading import Event
import time

import pytest
import requests

from lolhex import cloud, patch, update, update_signatures as sig
from lolhex.config import DEFAULT_UPDATE_MIRRORS
from lolhex.data import public
from lolhex.ui import mainwindow

ROOT = Path(__file__).resolve().parents[1]
TOOL = runpy.run_path(str(ROOT / "packaging/sign_release.py"))


@pytest.mark.parametrize("key,message,signature", [
    ("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
     "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
     "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00")
])
def test_rfc8032_section_7_1(key, message, signature):
    public_key, body, proof = map(bytes.fromhex, (key, message, signature))
    assert sig.verify_ed25519(public_key, body, proof)
    assert not sig.verify_ed25519(public_key, body + b"!", proof)
    assert not sig.verify_ed25519(public_key, body, proof[:32] + b"\xff"*32)
    assert not sig.verify_ed25519(public_key, body, proof[:-1])
    assert not sig.verify_ed25519(b"\x01" + bytes(31), body, proof)


def test_release_roundtrip_rotation_and_preflight(tmp_path, monkeypatch):
    old, new = secrets.token_bytes(32), secrets.token_bytes(32)
    keys, next_keys = TOOL["keyring"](old), TOOL["keyring"](new)
    monkeypatch.setenv("ARAMHEX_SIGNING_KEY", old.hex())
    monkeypatch.setattr("sys.argv", ["sign_release.py", "--check"])
    monkeypatch.setattr(sig, "PUBLIC_KEYS", {})
    with pytest.raises(SystemExit, match="不匹配"):
        TOOL["main"]()
    monkeypatch.setattr(sig, "PUBLIC_KEYS", keys | next_keys)
    TOOL["main"]()
    doc = tmp_path / "manifest.json"
    doc.write_bytes(b"{}\r\n")
    for seed, table in ((old, keys), (new, next_keys)):
        sidecar = TOOL["make_sidecar"](doc.read_bytes(), seed, table, "manifest")
        sig.verify(doc.read_bytes(), sidecar, purpose="manifest")
        with pytest.raises(sig.SignatureError):
            sig.verify(b"{}\n", sidecar, purpose="manifest")
    with pytest.raises(sig.SignatureError):
        sig.verify(doc.read_bytes(), sidecar, purpose="manifest", keys=keys)


@pytest.mark.parametrize("mode", ["有效", "坏签名", "缺签", "旧版", "校验和缺签", "直连无签"])
def test_offline_metadata_chain(mode, monkeypatch):
    version = "1.0.0" if mode == "旧版" else "9.1.0"
    name = f"AramHex-Setup-{version}.exe"
    checksum = hashlib.sha256(b"setup").hexdigest()
    seed = secrets.token_bytes(32)
    keys = TOOL["keyring"](seed)
    monkeypatch.setattr(sig, "PUBLIC_KEYS", keys)
    direct = mode == "直连无签"
    mirror = DEFAULT_UPDATE_MIRRORS[1]
    body = json.dumps({"schema_version": 1, "version": version, "files": {}, "patchable": []}).encode()
    sums = f"{checksum}  {name}\n".encode()

    def get(url, timeout, **kwargs):
        if not url.startswith(DEFAULT_UPDATE_MIRRORS):
            assert timeout <= 3
        if url == update.API or (not direct and not url.startswith(mirror)):
            raise requests.ConnectionError("离线")
        response = requests.Response()
        response.status_code = 200
        data = sums if update.SUMS in url else body
        if url.endswith(".sig"):
            if direct or mode == "缺签" or (mode == "校验和缺签" and data == sums):
                response.status_code = 404
            purpose = "sha256sums" if update.SUMS in url else "manifest"
            data = TOOL["make_sidecar"](data if mode != "坏签名" else b"wrong", seed, keys, purpose)
        response._content = data
        return response

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(cloud, "get_update", get)
    sources = patch.manifest_sources(version, "auto")
    if mode == "坏签名":
        with pytest.raises(sig.SignatureError):
            update.check("1.2.0", mirror="auto")
        with pytest.raises(sig.SignatureError):
            patch.fetch_manifest(version, sources)
    elif mode == "缺签":
        assert not update.check("1.2.0", mirror="auto")
        with pytest.raises(patch.NeedFullInstall):
            patch.fetch_manifest(version, sources)
    elif mode == "旧版":
        assert not update.check("1.2.0", mirror="auto")
    else:
        info = update.check("1.2.0", mirror="auto")
        assert info["sha256"] == (None if mode == "校验和缺签" else checksum)
        assert bool(info["url"]) == (mode != "校验和缺签")
        assert patch.fetch_manifest(version, sources)[0]["version"] == version


def test_speed_probe_total_deadline(monkeypatch):
    event = Event()

    def stall(*a, **k):
        event.wait(2)
        raise requests.Timeout()

    monkeypatch.setattr(cloud, "get_update", stall)
    try:
        t = time.monotonic()
        sources = list(DEFAULT_UPDATE_MIRRORS)
        assert patch.rank_by_speed(sources, "file", timeout=.05) == sources
        assert time.monotonic() - t < 1
    finally:
        event.set()


def test_delayed_statistics_and_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(public.official, "sources", lambda *_: [])
    st = public.PublicStore(tmp_path, update_mirror="auto", defer_dataset=True,
                            event_source=lambda: None, tag_hosts=())
    assert st.dataset is None
    st.load_initial_dataset()
    assert st.dataset is not None
    calls = []

    def sync(base):
        calls.append(base)
        if base != public.RAW_BASE:
            raise requests.Timeout()
        return True

    monkeypatch.setattr(st, "_sync_from", sync)
    assert st.sync_data(force=True)
    assert calls == [p + public.RAW_BASE for p in (*DEFAULT_UPDATE_MIRRORS, "")]
    st.set_update_mirror("")
    assert st.base_urls == [public.RAW_BASE]
    st.playstyles.close()


def test_check_is_not_blocked_by_statistics(monkeypatch):
    started, release, done = Event(), Event(), Event()

    def sync():
        started.set()
        release.wait(3)
        done.set()
        return "已更新"

    monkeypatch.setattr(cloud, "refresh", lambda: {})
    monkeypatch.setattr(update, "check", lambda *a, **kw: None)
    worker = mainwindow.UpdateWorker("check", data_sync=sync)
    try:
        worker.run()
        assert started.wait(1) and not done.is_set()
    finally:
        release.set()
        assert done.wait(1)


def test_release_guards_and_split_package():
    source = (ROOT / "packaging/publish_release.ps1").read_text(encoding="utf8")
    assert source.index("Assert-CleanSource\n") < source.index("Invoke-Signing --check") < source.index("build.ps1")
    assert source.index("gh release create") < source.index("gh release upload") < source.rindex("Test-DraftAssets")
    assert source.rindex("Test-DraftAssets") < source.index("push --atomic") < source.rindex("--draft=false")
    assert "--force-with-lease" in source and "commit-tree $tree -m" in source
    assert patch.is_patchable("AramHex.pkg") and patch.is_patchable("_internal/lolhex/engine.pyc")


def test_small_patch_uses_cheaper_transfer():
    info = dict(size=200, sha256="a" * 64, files=["a.pyc"])
    manifest = dict(encoding="gzip", packed={"a.pyc": 100}, packs={"pack-from-1.zip": info})
    assert patch.choose_pack(manifest, ["a.pyc"]) is None
    info["size"] = 90
    assert patch.choose_pack(manifest, ["a.pyc"])[0] == "pack-from-1.zip"


def test_draft_verification_and_recovery(tmp_path, monkeypatch):
    seed = secrets.token_bytes(32)
    keys = TOOL["keyring"](seed)
    monkeypatch.setattr(sig, "PUBLIC_KEYS", keys)
    monkeypatch.setenv("ARAMHEX_SIGNING_KEY", seed.hex())
    manifest, sums = tmp_path / "manifest.json", tmp_path / "SHA256SUMS.txt"
    version, source = "9.0.0", "a" * 40
    manifest.write_text(json.dumps({"version": version}), encoding="utf-8")
    lines = []
    for name in ("AramHex-Setup-9.0.0.exe", "AramHex-Portable-9.0.0.zip"):
        (tmp_path / name).write_bytes(name.encode())
        lines.append(hashlib.sha256(name.encode()).hexdigest() + "  " + name)
    sums.write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["sign_release.py", "--sign", "--source", source, str(manifest), str(sums)])
    TOOL["main"]()
    monkeypatch.setattr("subprocess.check_output", lambda args: (tmp_path / args[-1].split(":")[1]).read_bytes())
    command = ["sign_release.py", "--verify", str(tmp_path), version, "--source", source, "--commit", "b" * 40]
    monkeypatch.setattr("sys.argv", command)
    TOOL["main"]()
    command[5] = "c" * 40
    with pytest.raises(SystemExit, match="不一致"):
        TOOL["main"]()
    command[5] = source
    (tmp_path / name).write_bytes(b"bad")
    with pytest.raises(SystemExit, match="摘要"):
        TOOL["main"]()


@pytest.mark.site
def test_legacy_site_cannot_authorize_installer_alone(tmp_path, monkeypatch):
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({"version": "9.0.0", "setup": {
        "name": "AramHex-Setup-9.0.0.exe", "sha256": "a"*64,
        "url": "https://example.invalid/setup.exe"}}).encode()
    monkeypatch.setattr(cloud, "get_update", lambda *a, **kw: response)
    info = update.check_site("1.0.0", 3, "https://example.invalid/latest.json")
    monkeypatch.setattr(update, "_sha_from_sums", lambda *a, **kw: None)
    with pytest.raises(sig.SignatureError):
        update.download(info, folder=tmp_path)
    assert not list(tmp_path.iterdir())


def test_signature_version_and_domain_are_bound(monkeypatch):
    seed, body = secrets.token_bytes(32), b"same content\n"
    keys = TOOL["keyring"](seed)
    monkeypatch.setattr(sig, "PUBLIC_KEYS", keys)
    manifest = TOOL["make_sidecar"](body, seed, keys, "manifest")
    sums = TOOL["make_sidecar"](body, seed, keys, "sha256sums")
    assert sig.signature_payload("manifest", body) == b"aramhex-update-sig-v1\0manifest\0" + body
    assert sig.signature_payload("sha256sums", body) == b"aramhex-update-sig-v1\0sha256sums\0" + body
    assert json.loads(manifest)["signature"] != json.loads(sums)["signature"]
    for encoded, purpose, other in ((manifest, "manifest", "sha256sums"), (sums, "sha256sums", "manifest")):
        obj = json.loads(encoded)
        assert obj["version"] == 1 and obj["purpose"] == purpose
        sig.verify(body, encoded, purpose=purpose)
        with pytest.raises(sig.SignatureError):
            sig.verify(body, encoded, purpose=other)
        with pytest.raises(sig.SignatureError):
            sig.verify(body, json.dumps(dict(obj, purpose=other)).encode(), purpose=other)
        for invalid in [dict(obj, version=v) for v in (0, 2, "1", True, 1.0, None)] + [
            {k: v for k, v in obj.items() if k != field} for field in ("version", "purpose")
        ]:
            with pytest.raises(sig.SignatureError):
                sig.verify(body, json.dumps(invalid).encode(), purpose=purpose)


@pytest.mark.parametrize("problem", ["extra", "duplicate", "missing", "malformed"])
def test_sums_rejected_before_signing_and_after_download(tmp_path, monkeypatch, problem):
    version = "9.0.0"
    seed = secrets.token_bytes(32)
    keys = TOOL["keyring"](seed)
    monkeypatch.setattr(sig, "PUBLIC_KEYS", keys)
    manifest, sums = tmp_path / "manifest.json", tmp_path / "SHA256SUMS.txt"
    manifest.write_bytes(json.dumps({"version": version}).encode())
    rows = []
    for name in ("AramHex-Setup-9.0.0.exe", "AramHex-Portable-9.0.0.zip"):
        (tmp_path / name).write_bytes(b"test")
        rows.append(hashlib.sha256(b"test").hexdigest() + "  " + name)
    if problem == "extra":
        rows.append(rows[0].replace("9.0.0", "8.0.0-test.1"))
    elif problem == "duplicate":
        rows.append(rows[0])
    elif problem == "missing":
        rows.pop()
    else:
        rows.append("invalid")
    sums.write_bytes("\n".join(rows).encode())
    monkeypatch.setattr("sys.argv", ["sign_release.py", "--dry-run", str(manifest), str(sums)])
    with pytest.raises(SystemExit, match="校验和"):
        TOOL["main"]()
    assert not list(tmp_path.glob("*.sig"))
    (tmp_path / "SHA256SUMS.txt.sig").write_bytes(TOOL["make_sidecar"](sums.read_bytes(), seed, keys, "sha256sums"))
    with pytest.raises(SystemExit, match="校验和"):
        TOOL["verify_assets"](tmp_path, version)


@pytest.mark.parametrize("has_digest", [True, False])
@pytest.mark.parametrize("failure", ["timeout", "mismatch"])
def test_signed_sums_network_failure_is_not_tampering(monkeypatch, has_digest, failure):
    name = "AramHex-Setup-9.0.0.exe"
    setup = {"name": name, "browser_download_url": "https://example.invalid/setup"}
    if has_digest:
        setup["digest"] = "sha256:" + "a"*64
    assets = [setup, {"name": update.SUMS, "browser_download_url": "https://example.invalid/sums"},
              {"name": update.SUMS + ".sig"}]
    seed = secrets.token_bytes(32)
    keys = TOOL["keyring"](seed)
    monkeypatch.setattr(sig, "PUBLIC_KEYS", keys)
    body = ("b"*64 + "  " + name).encode()

    def get(url, **kwargs):
        response = requests.Response()
        response.status_code = 200
        if url == update.API:
            response._content = json.dumps({"tag_name": "v9.0.0", "assets": assets}).encode()
        elif failure == "timeout":
            raise requests.Timeout("离线超时")
        elif url.endswith(".sig"):
            response._content = TOOL["make_sidecar"](body, seed, keys, "sha256sums")
        else:
            response._content = body
        return response

    monkeypatch.setattr(requests, "get", get)
    if failure == "timeout":
        with pytest.raises(requests.RequestException, match="无法获取已签名的校验和"):
            update.check("1.0.0", strict=True, site=None)
    elif has_digest:
        with pytest.raises(sig.SignatureError, match="摘要不一致"):
            update.check("1.0.0", strict=True, site=None)
    else:
        assert update.check("1.0.0", strict=True, site=None)["sha256"] == "b"*64


@pytest.mark.parametrize("silent", [True, False])
def test_signature_failure_never_falls_back_to_installer(monkeypatch, silent):
    def reject(*args, **kwargs):
        raise sig.SignatureError("公钥不受信任")

    monkeypatch.setattr(patch, "prepare", reject)
    monkeypatch.setattr(update, "download", lambda *a, **kw: pytest.fail("坏签名不得降级为全量安装"))
    monkeypatch.setattr(update, "pan_links", lambda: pytest.fail("签名无效时不应再请求备用线路"))
    worker = mainwindow.UpdateWorker("download", {"version": "9.0.0", "url": "https://example.invalid"}, silent=silent)
    manual, quiet = [], []
    worker.manual.connect(lambda msg, links: manual.append(msg))
    worker.silent_failed.connect(quiet.append)
    worker.run()
    assert (not manual if silent else not quiet)
    assert len(manual + quiet) == 1
    assert "签名校验失败" in (manual + quiet)[0] and "公钥不受信任" in (manual + quiet)[0]


def test_output_isolation_and_rollback_contracts():
    publisher = (ROOT / "packaging/publish_release.ps1").read_text(encoding="utf8")
    build = (ROOT / "packaging/build.ps1").read_text(encoding="utf8")
    installer = (ROOT / "packaging/LolHex.iss").read_text(encoding="utf8")
    assert '"build/release/$tag"' in publisher and "-ReleaseOut $releaseOut" in publisher
    assert "if (!$ReleaseOut)" in build and "Out = $ReleaseOut" in build
    assert publisher.count("w979897702/aramhex") == 1
    assert publisher.index("[Text.UTF8Encoding]::new($false)") < publisher.index("Invoke-ReleaseGit show")
    assert "$draft.Count -gt 1" in publisher
    assert "FileCopy(SourceDir" in installer and "CopyFile(SourceDir" not in installer
    restore = installer.split("procedure RestoreOldProgram;", 1)[1].split("RestoreFailed := False", 1)[0]
    assert restore.index("if not FileExists(Old + '\\AramHex.pkg')") < restore.index("DeleteFile(App + '\\AramHex.pkg')")


def test_draft_download_failure_cleans_temporary_directory(tmp_path):
    import shutil
    import subprocess

    pwsh = shutil.which("pwsh")
    if not pwsh:
        pytest.skip("需要 PowerShell 7")
    # 只加载核验函数，模拟下载中断。永不运行发布脚本入口或真正的 gh。
    source = (ROOT / "packaging/publish_release.ps1").read_text(encoding="utf8")
    function = source[source.index("function Test-DraftAssets {"):source.index("\n$signingKey =")]
    script = tmp_path / "verify.ps1"
    script.write_text(function + r"""
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$assets = @('SHA256SUMS.txt')
function gh {
    $output = $args[([array]::IndexOf($args, '--dir') + 1)]
    Set-Content -LiteralPath (Join-Path $output '中断.tmp') -Value '模拟数据'
    throw '模拟下载失败'
}
try {
    Test-DraftAssets
    throw '没有触发模拟异常'
} catch {
    if ($_.Exception.Message -ne '模拟下载失败') { throw }
}
""", encoding="utf8")
    result = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-File", str(script)],
                            capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert not list((tmp_path / "build").glob("verify-*"))
