"""更新元数据的独立签名。客户端仅验签，不含私钥或签名操作。"""
import hashlib
import json

import requests

# 键为公钥 SHA-256 的前 16 个十六进制字符。换钥先随旧版下发新公钥。
PUBLIC_KEYS: dict[str, str] = {
    "a48e64f74c84a718": "37e51c09a36ad77991ef552dafd10a0ba08c5c17f047b45fd4fd2068c618c76a",
}


class SignatureError(Exception):
    """签名无效时禁止把失败降级为未签名的全量安装。"""


# RFC 8032 §5.1，扩展扭曲爱德华坐标；只处理公开数据。
_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, -1, _P) % _P
_ZERO = (0, 1, 1, 0)


def _decode(raw):
    bits = int.from_bytes(raw, "little")
    y, sign = bits & ((1 << 255) - 1), bits >> 255
    if y >= _P:
        raise ValueError
    xx = (y*y - 1) * pow(_D*y*y + 1, -1, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if x*x % _P != xx:
        x = x * pow(2, (_P - 1) // 4, _P) % _P
    if x*x % _P != xx or (not x and sign):
        raise ValueError
    if x & 1 != sign:
        x = _P - x
    return x, y, 1, x*y % _P


def _add(p, q):
    x, y, z, t = p
    u, v, w, s = q
    a, b = (y - x)*(v - u), (y + x)*(v + u)
    c, d = 2*_D*t*s % _P, 2*z*w
    e, f, g, h = b - a, d - c, d + c, b + a
    return e*f % _P, g*h % _P, f*g % _P, e*h % _P


def _mul(n, point):
    out = _ZERO
    while n:
        if n & 1:
            out = _add(out, point)
        point = _add(point, point)
        n >>= 1
    return out


def _same(p, q):
    return all((p[i]*q[2] - q[i]*p[2]) % _P == 0 for i in (0, 1))


def verify_ed25519(public: bytes, data: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    scalar = int.from_bytes(signature[32:], "little")
    if scalar >= _L:
        return False
    try:
        a, r = _decode(public), _decode(signature[:32])
    except ValueError:
        return False
    if _same(a, _ZERO) or not _same(_mul(_L, a), _ZERO):
        return False
    h = hashlib.sha512(signature[:32] + public + data).digest()
    base = _decode(bytes.fromhex("58" + "66"*31))
    return _same(_mul(scalar, base), _add(r, _mul(int.from_bytes(h, "little") % _L, a)))


def signature_payload(purpose: str, data: bytes) -> bytes:
    """用途由调用端指定，防止将一种元数据的签名用于另一种。"""
    if purpose not in ("sha256sums", "manifest"):
        raise ValueError("未知的更新签名用途")
    return b"aramhex-update-sig-v1\0" + purpose.encode("ascii") + b"\0" + data


def verify(data: bytes, sidecar: bytes, *, purpose: str, keys=None) -> None:
    try:
        if len(sidecar) > 1024:
            raise ValueError
        obj = json.loads(sidecar)
        if type(obj["version"]) is not int or obj["version"] != 1 or obj["purpose"] != purpose:
            raise ValueError
        public = bytes.fromhex((PUBLIC_KEYS if keys is None else keys)[obj["key_id"]])
        if verify_ed25519(public, signature_payload(purpose, data), bytes.fromhex(obj["signature"])):
            return
    except (ValueError, TypeError, KeyError, RecursionError):
        pass
    raise SignatureError("更新签名错误或签名公钥尚未受信任，请从本项目发行页核实版本。")


def authenticate(response, url, get, timeout, *, purpose: str, direct: bool, required=False):
    """过渡期只允许直连 GitHub 明确返回 404 的缺签。线路不可用可换源，坏签名则中止。"""
    sidecar = get(url + ".sig", timeout=timeout)
    if sidecar.status_code == 404:
        if direct and not required:
            return
        raise requests.RequestException("该线路没有可信更新签名")
    sidecar.raise_for_status()
    verify(response.content, sidecar.content, purpose=purpose)
