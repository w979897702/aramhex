"""仅发布机使用。私钥为环境变量或用户目录文件中的 32 字节十六进制种子。"""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import ctypes as ct
import ctypes.util
import _ssl
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lolhex import update_signatures as signatures


def read_seed():
    raw = os.environ.get("ARAMHEX_SIGNING_KEY")
    if not raw:
        file = (Path.home() / ".aramhex" / "signing.key").resolve()
        if file.is_relative_to(ROOT) or not file.is_file():
            raise SystemExit("缺少仓库外的发布私钥")
        raw = file.read_text(encoding="ascii")
    try:
        seed = bytes.fromhex(raw.strip())
    except ValueError:
        seed = b""
    if len(seed) != 32:
        raise SystemExit("发布私钥必须是 32 字节的十六进制种子")
    return seed


def openssl(seed, data=None):
    # 使用 CPython 随附的 OpenSSL 3，私钥既不落盘也不传入子进程。
    if len(seed) != 32:
        raise ValueError("私钥长度错误")
    name = (next(Path(_ssl.__file__).parent.glob("libcrypto-3*.dll"), None)
            if sys.platform == "win32" else ctypes.util.find_library("crypto"))
    if not name:
        raise SystemExit("需要带 OpenSSL 3 的 Python 发行版")
    lib = ct.CDLL(str(name))
    ptr, size, integer = ct.c_void_p, ct.c_size_t, ct.c_int

    def bind(name, result, *types):
        fn = getattr(lib, "EVP_" + name)
        fn.restype, fn.argtypes = result, types
        return fn

    new_key = bind("PKEY_new_raw_private_key_ex", ptr, ptr, ptr, ptr, ptr, size)
    free_key = bind("PKEY_free", None, ptr)
    public = bind("PKEY_get_raw_public_key", integer, ptr, ptr, ct.POINTER(size))
    new_ctx = bind("MD_CTX_new", ptr)
    free_ctx = bind("MD_CTX_free", None, ptr)
    init = bind("DigestSignInit", integer, ptr, ptr, ptr, ptr, ptr)
    digest = bind("DigestSign", integer, ptr, ptr, ct.POINTER(size), ptr, size)
    key = new_key(None, b"ED25519", None, seed, len(seed))
    if not key:
        raise SystemExit("无法加载发布密钥")
    try:
        n = 32 if data is None else 64
        buf, length = ct.create_string_buffer(n), size(n)
        if data is None:
            ok = public(key, buf, ct.byref(length))
        else:
            ctx = new_ctx()
            try:
                ok = (ctx and init(ctx, None, None, None, key) == 1
                      and digest(ctx, buf, ct.byref(length), data, len(data)))
            finally:
                free_ctx(ctx)
        if ok != 1 or length.value != n:
            raise SystemExit("OpenSSL 签名操作失败")
        return buf.raw
    finally:
        free_key(key)


def keyring(seed):
    public = openssl(seed)
    return {hashlib.sha256(public).hexdigest()[:16]: public.hex()}


def make_sidecar(data, seed, keys, purpose):
    signature = openssl(seed, signatures.signature_payload(purpose, data))
    obj = {"version": 1, "purpose": purpose, "key_id": next(iter(keys)), "signature": signature.hex()}
    sidecar = json.dumps(obj).encode()
    signatures.verify(data, sidecar, purpose=purpose, keys=keys)
    return sidecar


def check_sums(folder, version, data):
    """签名前与草稿回读使用相同的两份产物白名单，拒绝重复或旧版本条目。"""
    expected = {f"AramHex-Setup-{version}.exe", f"AramHex-Portable-{version}.zip"}
    actual = {}
    for line in data.decode("utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64})[ \t]+\*?(\S+)", line)
        if not match or match[2] in actual:
            raise SystemExit("校验和存在重复条目或格式错误")
        actual[match[2]] = match[1].lower()
    if actual.keys() != expected:
        raise SystemExit("校验和必须恰好包含当前版本的安装包和便携包")
    for name, digest in actual.items():
        with (folder / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise SystemExit("发布附件与签名摘要不一致")


def verify_assets(folder, version):
    data = (folder / "SHA256SUMS.txt").read_bytes()
    signatures.verify(data, (folder / "SHA256SUMS.txt.sig").read_bytes(), purpose="sha256sums")
    check_sums(folder, version, data)
    return hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    for option in ("check", "public", "dry-run", "sign", "verify"):
        mode.add_argument("--" + option, action="store_true")
    parser.add_argument("--source")
    parser.add_argument("--commit")
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args()
    if args.verify:
        folder, version = args.paths
        sums_hash = verify_assets(Path(folder), version)
        if args.commit:
            def read(name):
                return subprocess.check_output(["git", "show", f"{args.commit}:{name}"])
            manifest = read("manifest.json")
            signatures.verify(manifest, read("manifest.json.sig"), purpose="manifest")
            obj = json.loads(manifest)
            if (obj.get("version") != version or obj.get("source") != args.source or
                    obj.get("sums_sha256") != sums_hash):
                raise SystemExit("已推送的增量清单与源码或草稿不一致")
        return
    seed = secrets.token_bytes(32) if args.dry_run else read_seed()
    keys = keyring(seed)
    if args.public:
        print(json.dumps(keys))
        return
    if not args.dry_run and not keys.items() <= signatures.PUBLIC_KEYS.items():
        raise SystemExit("私钥与客户端内置公钥表不匹配，禁止发布")
    if args.check:
        return
    if len(args.paths) != 2:
        raise SystemExit("需要清单和安装包校验和两个文件")
    manifest, sums = map(Path, args.paths)
    manifest_data, sums_data = manifest.read_bytes(), sums.read_bytes()
    obj = json.loads(manifest_data)
    check_sums(sums.parent, obj["version"], sums_data)
    if args.source:
        obj.update(source=args.source, sums_sha256=hashlib.sha256(sums_data).hexdigest())
        manifest_data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        manifest.write_bytes(manifest_data)
    for path, purpose, data in ((manifest, "manifest", manifest_data), (sums, "sha256sums", sums_data)):
        Path(str(path) + ".sig").write_bytes(make_sidecar(data, seed, keys, purpose))


if __name__ == "__main__":
    main()
