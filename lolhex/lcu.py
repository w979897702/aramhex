"""只访问当前客户端的本机选人和配装接口，凭据仅在请求期间使用。"""
from __future__ import annotations

import base64
import ctypes
import json
import threading
from ctypes import wintypes
from dataclasses import dataclass, field
from functools import cache
from http.client import HTTPException
from pathlib import Path

from .item_sets import build_item_sets, clear_item_sets, merge_item_sets
from .liveclient import LiveClientPoller, _local_connection, _local_get
from .vision import window

PHASE = "/lol-gameflow/v1/gameflow-phase"
SESSION = "/lol-champ-select/v1/session"
SUMMONER = "/lol-summoner/v1/current-summoner"
_item_set_lock = threading.Lock()


@dataclass(frozen=True, slots=True)
class LcuCredentials:
    port: int
    headers: dict = field(repr=False)


@dataclass(frozen=True, slots=True)
class LcuChampSelect:
    mine: str | None
    team: tuple[str, ...]
    bench: tuple[str, ...]
    session_id: str


def _champ_id(value):
    return str(value) if type(value) is int and 0 < value < 100000 else None


def parse_select(data):
    if not isinstance(data, dict) or not isinstance(data.get("myTeam"), list):
        return None
    cell = data.get("localPlayerCellId")
    mine, team, bench = None, [], []
    for row in data["myTeam"]:
        if not isinstance(row, dict):
            continue
        champ = _champ_id(row.get("championId"))
        if champ:
            team.append(champ)
        if type(cell) is int and row.get("cellId") == cell:
            mine = champ
    rows = data.get("benchChampions") or []
    if not isinstance(rows, list):
        return None
    for row in rows:
        champ = _champ_id(row.get("championId") if isinstance(row, dict) else row)
        if champ and champ not in bench:
            bench.append(champ)
    if not team and not bench:
        return None
    game_id = data.get("gameId")
    session = str(game_id) if type(game_id) in (int, str) else ""
    return LcuChampSelect(mine, tuple(team), tuple(bench), session[:64])


@cache
def _kernel32():
    """首次读取客户端路径时再加载，后续轮询复用同一套函数签名。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel


def _image_path(pid):
    """只查询进程映像路径，不读取命令行、内存或其他安装目录。"""
    kernel = _kernel32()
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        length = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(length.value)
        if kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(length)):
            return Path(buf.value)
    finally:
        kernel.CloseHandle(handle)
    return None


def client_lockfile():
    hwnd = window.find_client_window()
    if not hwnd or not window.IS_WINDOWS:
        return None
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    path = _image_path(pid.value)
    if path and path.name.lower() in ("leagueclientux.exe", "leagueclient.exe"):
        return path.parent / "lockfile"
    return None


def _credentials(path):
    if path is None or path.is_symlink():
        return None
    with path.open("rb") as stream:
        parts = stream.read(1025).strip().split(b":")
    if len(parts) != 5:
        return None
    name, pid, port, secret, protocol = parts
    if (name.lower() not in (b"leagueclient", b"leagueclientux") or not pid.isdigit()
            or not port.isdigit() or not secret or len(secret) > 256 or protocol != b"https"):
        return None
    if not 0 < int(port) <= 65535 or not 0 < int(pid) < 2**32:
        return None
    # 锁文件的服务进程必须仍在同一个游戏目录中，避免旧文件指向已被复用的端口。
    owner = _image_path(int(pid))
    if not owner or owner.parent != path.parent or owner.name.lower() not in ("leagueclient.exe", "leagueclientux.exe"):
        return None
    headers = {"Authorization": "Basic " + base64.b64encode(b"riot:" + secret).decode("ascii")}
    return LcuCredentials(int(port), headers)


def read_selection(path):
    conn = _credentials(path)
    if not conn:
        return None
    phase = _local_get(conn.port, PHASE, conn.headers)
    if phase == "ChampSelect":
        return parse_select(_local_get(conn.port, SESSION, conn.headers))
    return False if isinstance(phase, str) and phase else None


def current_summoner_id(conn):
    data = _local_get(conn.port, SUMMONER, conn.headers)
    if not isinstance(data, dict):
        raise ValueError("当前召唤师信息异常")
    value = data.get("summonerId") or data.get("accountId")
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if type(value) is not int or value <= 0:
        raise ValueError("无法确认当前召唤师")
    return value


def _put_item_sets(creds, path, payload):
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    conn = _local_connection(creds.port)
    try:
        conn.request("PUT", path, body=body, headers={**creds.headers, "Content-Type": "application/json"})
        return conn.getresponse().status in (200, 201, 204)
    finally:
        conn.close()


def _write_item_sets(sets, creds, can_write=None):
    # 一次锁住完整的读改写过程，避免手动操作和后台导入互相覆盖。
    with _item_set_lock:
        try:
            conn = creds or _credentials(client_lockfile())
            if not conn:
                return False, "未检测到运行中的英雄联盟客户端"
            sid = current_summoner_id(conn)
            path = f"/lol-item-sets/v1/item-sets/{sid}/sets"
            existing = _local_get(conn.port, path, conn.headers)
            if sets:
                payload = merge_item_sets(existing, sets)
            else:
                payload = clear_item_sets(existing)
                if payload["itemSets"] == existing["itemSets"]:
                    return True, "没有需要清除的助手配装"
        except (OSError, HTTPException, ValueError, TypeError, RecursionError):
            return False, "无法读取客户端配装，未写入任何方案"
        # 两次读取期间可能已经换英雄、进入加载画面或关掉自动导入。
        if can_write is not None and not can_write():
            return False, "已取消本次导入"
        try:
            if _put_item_sets(conn, path, payload):
                return True, f"已导入 {len(sets)} 套流派配装到商店" if sets else "已清除助手配装"
        except (OSError, HTTPException, ValueError, TypeError, RecursionError):
            pass  # 异常可能含本机请求信息，不记录原文
        return False, "客户端配装写入未确认，请检查客户端"


def sync_item_sets(hero_id, hero_name, styles, creds=None, *, can_write=None) -> tuple[bool, str]:
    sets = build_item_sets(hero_id, hero_name, styles)
    if not sets:
        return False, "当前英雄暂无可导入的配装"
    return _write_item_sets(sets, creds, can_write)


def remove_item_sets(creds=None) -> tuple[bool, str]:
    return _write_item_sets([], creds)


class LcuPoller(LiveClientPoller):
    interval = .6

    def read(self):
        return read_selection(client_lockfile())
