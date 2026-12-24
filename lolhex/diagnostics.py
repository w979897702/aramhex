"""性能排查用的非身份信息：不读账号、设备序列号、主机名或环境变量。"""

from __future__ import annotations

import logging
import os
import platform
import sys
import time

log = logging.getLogger(__name__)
_STARTED = time.monotonic()


def health_status(snap, settings):
    """只返回固定文案。灰色表示待机、关闭或配置项，不用连通性推断窗口模式。"""
    from .config import DEFAULT_UPDATE_MIRRORS, UPDATE_MIRROR_AUTO
    active = snap.get("phase") == "ingame"
    blank = snap.get("vision", {}).get("blank")
    client = snap.get("lcu_status", "not_running")
    lcu = {"permission_denied": "权限不足，请检查与客户端的运行权限是否一致",
           "api_error": "接口暂不可用", "connected": "已连接",
           "disabled": "已关闭"}.get(client, "未检测到客户端")
    live = snap.get("live_connected")
    match_enabled = settings.match_data_enabled
    status = snap.get("item_set_status")
    mine = snap.get("actual_hero_id") or (snap.get("champ_select") or {}).get("mine") or snap.get("hero_id")
    imported = status and status[0] == mine
    ok = bool(imported and status[1].startswith("已导入"))
    mirror = settings.update_mirror
    route = ("自动加速" if mirror == UPDATE_MIRROR_AUTO else "直连 GitHub" if not mirror else
             f"线路 {DEFAULT_UPDATE_MIRRORS.index(mirror)+1}" if mirror in DEFAULT_UPDATE_MIRRORS else "自定义加速")
    return [
        ("窗口模式", "画面全黑，请检查无边框或窗口模式" if active and blank else
         "窗口截图可用" if active and blank is False else "等待画面检测" if active else "等待游戏窗口",
         not blank if active and blank is not None else None),
        ("LCU", lcu, True if client == "connected" else False if client in ("api_error", "permission_denied") else None),
        ("2999", "已关闭" if not match_enabled else "待机" if not active else "已连接" if live else "等待局内数据",
         bool(live) if active and match_enabled else None),
        ("配装", ("已导入" if ok else "导入未确认") if imported else
         "等待选人" if settings.item_set_auto_import and settings.client_data_enabled else "自动导入已关闭",
         ok if imported else None),
        ("更新", route, None),
    ]


def diagnostic_summary(snap, settings):
    from . import __version__, logupload
    rows = [f"AramHex {__version__}", f"系统 Windows {windows_release()}"]
    rows.extend(f"{name}  {desc}" for name, desc, _ in health_status(snap, settings))
    rows.append(resource_summary())
    return logupload.redact("\n".join(rows))


def export_diagnostics(path, home, snap, settings):
    """手动保存到本地，仅写入两个经过脱敏的文本条目。"""
    from zipfile import ZipFile, ZIP_DEFLATED
    from .logupload import local_diagnostic_log
    summary = diagnostic_summary(snap, settings)
    events = local_diagnostic_log(home)
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("诊断摘要.txt", summary)
        archive.writestr("运行日志.txt", events)


def runtime_context(settings) -> None:
    memory = "unknown"
    if os.name == "nt":
        status = _system_memory()
        if status:
            memory = f"{status[0]}/{status[1]}MB"
    log.info("运行环境：系统=%s %s CPU=%s 逻辑核=%s 大小核=%s 可用/总内存=%s 识别语言=%s 速度=%s 标题间隔=%s毫秒 启动扫描间隔=%s秒",
             "Windows" if os.name == "nt" else sys.platform, windows_release(), cpu_name(),
             os.cpu_count(), core_classes() or "unknown", memory,
             settings.game_lang, settings.speed, settings.scan_interval_ms, settings.bootstrap_interval_s)


def cpu_name() -> str:
    """日志里的 CPU 型号：注册表读到的型号，读不到用 platform 的描述，再没有写 unknown。"""
    return cpu_model() or (platform.processor() if os.name != "nt" else "") or "unknown"


def cpu_model() -> str:
    """CPU 型号，如「13th Gen Intel(R) Core(TM) i5-13400F」，只读 Windows 注册表；读不到为空（不拿别的描述凑）。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except (OSError, ImportError, ValueError):
        return ""


def windows_release() -> str:
    """"10" / "11"（按内部版本号，22000 起是 11），别的系统为空。不用 platform.release()：它在 Windows 上会查 WMI，可能慢。"""
    if os.name != "nt":
        return ""
    v = sys.getwindowsversion()
    return ("11" if v.build >= 22000 else "10") if v.major == 10 else ""


_MACHINE: dict | None = None


def machine() -> dict:
    """云控规则按电脑挑选用（1.1.9）：{"os": "10"/"11"/""，"hybrid": True/False/None，"vendor": "intel"/"amd"/""，
    "cpu": 型号或空}。每项单独读，读不到的为空或 None，带这项条件的规则就不生效。只算一次。"""
    global _MACHINE
    if _MACHINE is None:
        out = {"os": "", "hybrid": None, "vendor": "", "cpu": ""}
        for key, read in (("os", windows_release), ("cpu", cpu_model), ("hybrid", core_classes)):
            try:
                out[key] = read()
            except Exception:
                log.exception("读本机信息出错：%s", key)
        cores = out["hybrid"]
        out["hybrid"] = None if not cores else cores != "否"
        low = out["cpu"].lower()
        out["vendor"] = "intel" if "intel" in low else "amd" if "amd" in low else ""
        _MACHINE = out
    return _MACHINE


def core_classes() -> str:
    """大小核（1.1.8）：按 Windows CPU Set 的 EfficiencyClass 数逻辑核，大核在前，如「P16+E8」；
    只有一种核时为「否」；拿不到（Windows 10 以前、非 Windows）为空。"""
    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.GetSystemCpuSetInformation.argtypes = (ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
                                                 wintypes.HANDLE, wintypes.ULONG)
        k.GetSystemCpuSetInformation.restype = wintypes.BOOL
        need = wintypes.ULONG(0)
        k.GetSystemCpuSetInformation(None, 0, ctypes.byref(need), None, 0)
        if not need.value:
            return ""
        buf = ctypes.create_string_buffer(need.value)
        if not k.GetSystemCpuSetInformation(buf, need, ctypes.byref(need), None, 0):
            return ""
        return format_core_classes(cpu_set_classes(buf.raw[:need.value]))
    except (AttributeError, OSError, ValueError):
        return ""


def cpu_set_classes(raw: bytes) -> dict[int, int]:
    """SYSTEM_CPU_SET_INFORMATION 数组 → {EfficiencyClass: 逻辑核数}。每条开头是 Size、Type（0 = CpuSet），
    EfficiencyClass 在第 18 字节。"""
    out: dict[int, int] = {}
    pos = 0
    while pos + 19 <= len(raw):
        size = int.from_bytes(raw[pos:pos + 4], "little")
        if size < 19:
            break
        if int.from_bytes(raw[pos + 4:pos + 8], "little") == 0:
            cls = raw[pos + 18]
            out[cls] = out.get(cls, 0) + 1
        pos += size
    return out


def format_core_classes(classes: dict[int, int]) -> str:
    if not classes:
        return ""
    if len(classes) == 1:
        return "否"
    counts = [classes[c] for c in sorted(classes, reverse=True)]  # EfficiencyClass 大的是大核
    return "+".join(f"{'P' if i == 0 else 'E'}{n}" for i, n in enumerate(counts))


def _system_memory() -> tuple[int, int] | None:
    """系统可用/总内存（MB）；拿不到返回 None。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                        *[(name, ctypes.c_ulonglong) for name in
                          ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]]
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.available // (1024**2), status.total // (1024**2)
    except (AttributeError, OSError):
        pass
    return None


def _process_memory() -> tuple[int, int, int] | None:
    """本进程 工作集/峰值工作集/私有提交（MB）；拿不到返回 None。只读计数器，不遍历内存。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                        *[(name, ctypes.c_size_t) for name in
                          ("peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged", "nonpaged",
                           "pagefile", "peak_pagefile", "private")]]
        c = Counters()
        c.cb = ctypes.sizeof(c)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        fn = getattr(k32, "K32GetProcessMemoryInfo", None) or ctypes.windll.psapi.GetProcessMemoryInfo
        fn.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
        if fn(k32.GetCurrentProcess(), ctypes.byref(c), c.cb):
            mb = 1024**2
            return c.ws // mb, c.peak_ws // mb, c.private // mb
    except (AttributeError, OSError):
        pass
    return None


def resource_summary() -> str:
    """每局结束记一次：本程序已运行多久、占多少内存、系统还剩多少（排查开久了内存不够）。"""
    hours = (time.monotonic() - _STARTED) / 3600
    proc, system = _process_memory(), _system_memory()
    parts = [f"已运行={hours:.1f}小时"]
    if proc:
        parts.append(f"本程序内存={proc[0]}MB（峰值{proc[1]}MB，私有{proc[2]}MB）")
    if system:
        parts.append(f"系统可用/总内存={system[0]}/{system[1]}MB")
    return " ".join(parts)
