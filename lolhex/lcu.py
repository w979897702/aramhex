"""仅使用当前客户端安装目录的锁文件和两个本机只读选人接口。"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from .liveclient import LiveClientPoller, _local_get
from .vision import window

PHASE = "/lol-gameflow/v1/gameflow-phase"
SESSION = "/lol-champ-select/v1/session"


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


def read_selection(path):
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
    phase = _local_get(int(port), PHASE, headers)
    if phase == "ChampSelect":
        return parse_select(_local_get(int(port), SESSION, headers))
    return False if isinstance(phase, str) and phase else None


class LcuPoller(LiveClientPoller):
    interval = .6

    def read(self):
        return read_selection(client_lockfile())
