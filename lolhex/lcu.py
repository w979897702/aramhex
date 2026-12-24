"""只访问当前客户端的本机选人和配装接口，凭据仅在请求期间使用。"""
from __future__ import annotations

import base64
import ctypes
import json
import re
import stat
import threading
from ctypes import wintypes
from dataclasses import dataclass, field
from functools import cache
from http.client import HTTPException
from pathlib import Path

from .item_sets import build_item_sets, merge_item_sets, unchanged_player_sets, verify_item_sets
from .liveclient import LiveClientPoller, _local_connection, _local_get
from .vision import window

PHASE = "/lol-gameflow/v1/gameflow-phase"
FLOW = "/lol-gameflow/v1/session"
SESSION = "/lol-champ-select/v1/session"
SUMMONER = "/lol-summoner/v1/current-summoner"
_CLIENT_IMAGES = ("leagueclientux.exe", "leagueclient.exe")
_item_set_lock = threading.Lock()
UNCONFIRMED = "客户端配装写入未确认，请检查客户端后再手动导入"
CONFLICT = "客户端配装正在变化，本次未写入，请稍后手动重试"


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
    game_mode: str = ""
    map_id: int = 0
    my_spells: tuple[int, ...] = ()
    side: int | None = None


@dataclass(frozen=True, slots=True)
class LcuPhase:
    phase: str


def target_mode(game_mode="", map_id=0) -> bool | None:
    """已知模式优先，未知时用明确的地图编号兜底。"""
    mode = str(game_mode).strip().upper()
    if mode in ("CLASSIC", "CHERRY", "URF", "ARURF", "ONEFORALL", "NEXUSBLITZ",
                "PRACTICETOOL", "SWIFTPLAY", "TUTORIAL") or mode.startswith("TFT"):
        return False
    if mode.startswith(("ARAM", "KIWI")):
        return True
    if map_id == 12:
        return True
    return False if map_id in (11, 21, 22, 30) else None


def _flow_mode(data):
    def obj(value):
        return value if isinstance(value, dict) else {}

    data = obj(data)
    game = obj(data.get("gameData"))
    arena = obj(data.get("map"))
    queue = obj(game.get("queue"))
    for source in (queue, arena, game, data):
        mode = source.get("gameMode")
        if isinstance(mode, str) and mode:
            break
    mid = arena.get("id") or arena.get("mapId") or game.get("mapId") or queue.get("mapId") or data.get("mapId")
    return mode if isinstance(mode, str) else "", int(mid) if re.fullmatch("[0-9]{1,6}", str(mid)) else 0


def _champ_id(value):
    return str(value) if type(value) is int and 0 < value < 100000 else None


def parse_select(data):
    if not isinstance(data, dict) or not isinstance(data.get("myTeam"), list):
        return None
    cell = data.get("localPlayerCellId")
    mine, team, bench = None, [], []
    spells, side = (), None
    for row in data["myTeam"]:
        if not isinstance(row, dict):
            continue
        champ = _champ_id(row.get("championId"))
        if champ:
            team.append(champ)
        if type(cell) is int and row.get("cellId") == cell:
            mine = champ
            pair = row.get("spell1Id"), row.get("spell2Id")
            if all(_champ_id(i) for i in pair) and pair[0] != pair[1]:
                spells = pair
            if type(row.get("team")) is int and row["team"] in (1, 2):
                side = row["team"]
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
    return LcuChampSelect(mine, tuple(team), tuple(bench), session[:64], my_spells=spells, side=side)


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


def _handle_path(handle):
    length = wintypes.DWORD(32768)
    buf = ctypes.create_unicode_buffer(length.value)
    if _kernel32().QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(length)):
        return Path(buf.value)
    return None


def _open_for_query(pid):
    handle = _kernel32().OpenProcess(0x1000, False, pid)
    # 只在调用处读取错误码，避免关闭句柄或其他调用改变错误状态。
    if not handle and window.IS_WINDOWS and ctypes.get_last_error() == 5:
        raise PermissionError
    return handle


def _image_path(pid):
    handle = _open_for_query(pid)
    if not handle:
        return None
    try:
        return _handle_path(handle)
    finally:
        _kernel32().CloseHandle(handle)


def _client_pid():
    hwnd = window.find_client_window()
    if not hwnd or not window.IS_WINDOWS:
        return None
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value or None


def client_lockfile():
    pid = _client_pid()
    try:
        path = _image_path(pid) if pid else None
    except PermissionError:
        return None
    if path and path.name.lower() in _CLIENT_IMAGES:
        return path.parent / "lockfile"
    return None


def _local_auth(port, secret):
    headers = {"Authorization": "Basic " + base64.b64encode(b"riot:" + secret).decode("ascii")}
    return LcuCredentials(port, headers)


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
    try:
        owner = _image_path(int(pid))
    except PermissionError:
        return None
    if not owner or owner.parent != path.parent or owner.name.lower() not in _CLIENT_IMAGES:
        return None
    return _local_auth(int(port), secret)


class _UnicodeString(ctypes.Structure):
    _fields_ = (("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                ("Buffer", ctypes.c_void_p))


@cache
def _query_process_info():
    query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    query.argtypes = (wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
                      ctypes.POINTER(wintypes.ULONG))
    query.restype = wintypes.LONG
    return query


def _process_cmdline(pid) -> str | None:
    """只查询当前客户端窗口所属进程。权限不足交给界面提示，不尝试提权。"""
    if not window.IS_WINDOWS or not pid or pid != _client_pid():
        return None
    handle = _open_for_query(pid)
    if not handle:
        return None
    try:
        # 用实际查询句柄核对映像，防止客户端重启后进程号被复用。
        path = _handle_path(handle)
        if not path or path.name.lower() not in _CLIENT_IMAGES or pid != _client_pid():
            return None
        query = _query_process_info()
        size = 2048
        for _ in range(3):
            buf = ctypes.create_string_buffer(size)
            used = wintypes.ULONG()
            # ProcessCommandLineInformation 返回本次缓冲区内的 UNICODE_STRING。
            status = query(handle, 60, buf, size, ctypes.byref(used)) & 0xFFFFFFFF
            if status in (0xC0000022, 0xC0000061):  # 访问被拒绝或缺少权限
                raise PermissionError
            if status in (0xC0000004, 0xC0000023, 0x80000005):
                if not size < used.value <= 65536 + ctypes.sizeof(_UnicodeString):
                    return None
                size = used.value
                continue
            if status or not ctypes.sizeof(_UnicodeString) <= used.value <= size:
                return None
            text = _UnicodeString.from_buffer(buf)
            offset = (text.Buffer or 0) - ctypes.addressof(buf)
            if (offset < ctypes.sizeof(_UnicodeString) or offset % 2 or text.Length % 2
                    or not 0 < text.Length <= text.MaximumLength or offset + text.Length > used.value):
                return None
            return buf[offset:offset + text.Length].decode("utf-16-le")
    except (AttributeError, UnicodeDecodeError):
        return None
    finally:
        _kernel32().CloseHandle(handle)
    return None


def parse_cmdline_credentials(cmdline: str) -> LcuCredentials | None:
    """仅接受完整独立参数。拒绝重复键，不把原始参数放入异常或日志。"""
    if not isinstance(cmdline, str) or "\0" in cmdline or cmdline.count('"') % 2:
        return None
    fields = {}
    for arg in re.findall(r'(?:[^\s"]+|"[^"]*")+', cmdline):
        if arg.startswith('"') and arg.endswith('"'):
            arg = arg[1:-1]
        key, _, value = arg.partition("=")
        if key not in ("--app-port", "--remoting-auth-token"):
            continue
        if key in fields:
            return None
        fields[key] = value[1:-1] if value.startswith('"') and value.endswith('"') else value
    port = fields.get("--app-port", "")
    token = fields.get("--remoting-auth-token", "")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 0 < int(port) <= 65535:
        return None
    if (not 1 <= len(token) <= 256 or not token.isascii() or not token.isprintable()
            or any(c in token for c in "\"' ")):
        return None
    return _local_auth(int(port), token.encode("ascii"))


def client_credentials() -> LcuCredentials | None:
    """只在当前客户端的普通锁文件缺失、空白或不可读取时尝试备用入口。"""
    pid = _client_pid()
    if not pid:
        return None
    path = _image_path(pid)
    if not path or path.name.lower() not in _CLIENT_IMAGES:
        return None
    lock = path.parent / "lockfile"
    try:
        info = lock.lstat()
    except FileNotFoundError:
        pass
    else:
        if (not stat.S_ISREG(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return None
        if info.st_size:
            try:
                return _credentials(lock)
            except OSError as exc:
                # 共享冲突和读取权限不足时仍只使用已核验的当前窗口，不提升权限。
                if not isinstance(exc, PermissionError) and getattr(exc, "winerror", None) not in (32, 33):
                    raise
                alternate = _process_cmdline(pid)
                result = parse_cmdline_credentials(alternate) if alternate else None
                if not result:
                    raise PermissionError from None
                return result
    cmd = _process_cmdline(pid)
    return parse_cmdline_credentials(cmd) if cmd else None


def read_selection(path):
    return _read_selection(_credentials(path))


def _read_selection(conn):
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
            conn = creds if creds is not None else client_credentials()
        except PermissionError:
            return False, "检测到客户端但无权限读取本机接口，请检查助手与客户端的运行权限"
        except OSError:
            conn = None
        if not conn:
            return False, "未检测到运行中的英雄联盟客户端"
        try:
            sid = current_summoner_id(conn)
            path = f"/lol-item-sets/v1/item-sets/{sid}/sets"
            existing = _local_get(conn.port, path, conn.headers)
            for _ in range(2):
                payload = merge_item_sets(existing, sets)
                if can_write is not None and not can_write():
                    return False, "已取消本次导入"
                if not sets and payload["itemSets"] == existing["itemSets"]:
                    return True, "没有需要清除的助手配装"
                latest = _local_get(conn.port, path, conn.headers)
                if not isinstance(latest, dict) or existing.get("accountId") != latest.get("accountId"):
                    return False, CONFLICT
                if unchanged_player_sets(existing, latest):
                    payload = merge_item_sets(latest, sets)
                    break
                existing = latest
            else:
                return False, CONFLICT
        except (OSError, HTTPException, ValueError, TypeError, RecursionError):
            return False, "无法读取客户端配装，未写入任何方案"
        # 重新合并期间可能换英雄或关掉自动导入。
        if can_write is not None and not can_write():
            return False, "已取消本次导入"
        try:
            _put_item_sets(conn, path, payload)
        except (OSError, HTTPException, ValueError, TypeError, RecursionError):
            pass  # 异常可能含本机请求信息，不记录原文
        # 即使 PUT 超时，写入也可能已经成功。只读回核实，绝不盲重放或回滚整表。
        try:
            actual = _local_get(conn.port, path, conn.headers)
            if isinstance(actual, dict) and verify_item_sets(payload, actual):
                return True, f"已导入 {len(sets)} 套流派配装到商店" if sets else "已清除助手配装"
        except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError):
            pass
        return False, UNCONFIRMED


def sync_item_sets(hero_id, hero_name, styles, creds=None, *, can_write=None) -> tuple[bool, str]:
    sets = build_item_sets(hero_id, hero_name, styles)
    if not sets:
        return False, "当前英雄暂无可导入的配装"
    return _write_item_sets(sets, creds, can_write)


def remove_item_sets(creds=None) -> tuple[bool, str]:
    return _write_item_sets([], creds)


class LcuPoller(LiveClientPoller):
    interval = .6
    status = "not_running"
    _pid = None
    _creds = None

    def close(self):
        super().close()
        self._pid = self._creds = None
        self.interval = .6

    def _get(self, path):
        return self.session.get(self._creds.port, path, self._creds.headers)

    def read(self):
        self.status = "api_error"
        try:
            pid = _client_pid()
            if not pid or pid != self._pid:
                self.close()
            if not pid:
                self.status = "not_running"
                return None
            if self._creds is None:
                creds = client_credentials()
                if not creds or pid != _client_pid():
                    return None
                self._pid, self._creds = pid, creds
            phase = self._get(PHASE)
            if not isinstance(phase, str) or not phase:
                raise ValueError("客户端阶段异常")
            if phase != "ChampSelect":
                self.interval = 2.5
                self.status = "connected"
                return LcuPhase(phase)
            self.interval = .6
            selected = parse_select(self._get(SESSION))
            if selected is None:
                raise ValueError("选人数据未就绪")
            try:
                mode, mid = _flow_mode(self._get(FLOW))
            except (OSError, HTTPException, ValueError):
                self.session.close()
                mode, mid = "", 0
            self.status = "connected"
            return LcuChampSelect(selected.mine, selected.team, selected.bench, selected.session_id, mode, mid,
                                  selected.my_spells, selected.side)
        except PermissionError:
            self.status = "permission_denied"
        except (OSError, HTTPException, ValueError):
            pass
        self.close()
        return None
