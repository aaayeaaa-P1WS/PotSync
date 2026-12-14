#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""开始菜单 / 桌面快捷方式（2.7.0 起）

设置页的「快捷方式」卡片与安装包里的复选框共用同一套约定：

* 文件名固定 ``PotSync.lnk``；
* 位置 = Windows 的「开始菜单 → 程序」目录与桌面目录（用 SHGetFolderPathW
  取，OneDrive 重定向过的桌面也能拿到真实路径）；
* 是否勾选记在 HKCU\\Software\\PotSync\\Shortcuts（Desktop / StartMenu 两个
  DWORD 值），安装包的静默更新会读它，从而保留用户上次的选择。
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

SHORTCUT_NAME = "PotSync.lnk"

DESKTOP = "desktop"
START_MENU = "start_menu"
LABELS = {DESKTOP: "桌面", START_MENU: "开始菜单"}

_CSIDL_PROGRAMS = 0x0002
_CSIDL_DESKTOPDIRECTORY = 0x0010

_REG_PATH = r"Software\PotSync\Shortcuts"
_REG_VALUE = {DESKTOP: "Desktop", START_MENU: "StartMenu"}


# ---------- 位置 ----------

def _known_folder(csidl: int) -> Path:
    buf = ctypes.create_unicode_buffer(260)
    rc = ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf)
    if rc != 0:
        raise OSError(f"取系统目录失败（CSIDL=0x{csidl:04X}，错误码 0x{rc & 0xFFFFFFFF:08X}）")
    value = buf.value
    if not value:
        raise OSError(f"系统目录为空（CSIDL=0x{csidl:04X}）")
    return Path(value)


def shortcut_dir(where: str) -> Path:
    if where == DESKTOP:
        return _known_folder(_CSIDL_DESKTOPDIRECTORY)
    if where == START_MENU:
        return _known_folder(_CSIDL_PROGRAMS)
    raise ValueError(f"未知的快捷方式位置：{where!r}")


def shortcut_path(where: str) -> Path:
    return shortcut_dir(where) / SHORTCUT_NAME


def is_present(where: str) -> bool:
    try:
        return shortcut_path(where).is_file()
    except OSError:
        return False


def state() -> dict:
    """当前是否存在（读文件，不抛错）。"""
    return {DESKTOP: is_present(DESKTOP), START_MENU: is_present(START_MENU)}


# ---------- 偏好（设置页勾选状态） ----------

def record_pref(where: str, enabled: bool) -> None:
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _REG_PATH, 0,
                                winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _REG_VALUE[where], 0, winreg.REG_DWORD,
                              1 if enabled else 0)
    except Exception:
        # 偏好写不进去不影响快捷方式本身
        pass


def read_pref(where: str):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_PATH, 0,
                            winreg.KEY_QUERY_VALUE) as key:
            value, _kind = winreg.QueryValueEx(key, _REG_VALUE[where])
            return int(value) != 0
    except Exception:
        return None


# ---------- 创建 / 删除 ----------

def shortcut_target() -> tuple:
    """返回 (TargetPath, Arguments, WorkingDirectory)。"""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return str(exe), "", str(exe.parent)
    app_py = Path(__file__).resolve().parent / "app.py"
    python = Path(sys.executable)
    pyw = python.with_name("pythonw.exe")
    if pyw.is_file():
        python = pyw
    return str(python), f'"{app_py}"', str(app_py.parent)


def _shell():
    import win32com.client  # 延迟导入：仅在真正建快捷方式时才用
    return win32com.client.Dispatch("WScript.Shell")


def create_shortcut(where: str) -> Path:
    """创建（或覆盖）快捷方式，返回 .lnk 路径；失败抛异常。"""
    target, args, workdir = shortcut_target()
    path = shortcut_path(where)
    path.parent.mkdir(parents=True, exist_ok=True)
    shell = _shell()
    lnk = shell.CreateShortcut(str(path))
    lnk.TargetPath = target
    lnk.Arguments = args
    lnk.WorkingDirectory = workdir
    lnk.WindowStyle = 1
    lnk.Description = "PotSync 一起看 · 多台电脑同步看剧"
    lnk.IconLocation = f"{target},0"
    lnk.Save()
    if not path.is_file():
        raise OSError(f"快捷方式没有生成成功：{path}")
    return path


def remove_shortcut(where: str) -> bool:
    """删除快捷方式；本来就没有返回 False。"""
    path = shortcut_path(where)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def apply(where: str, enabled: bool) -> tuple:
    """设置页勾选/取消勾选时调用：真正创建/删除，并同步偏好。

    返回 (ok, error_message)。
    """
    if where not in LABELS:
        return False, f"未知位置：{where}"
    try:
        if enabled:
            create_shortcut(where)
        else:
            remove_shortcut(where)
        record_pref(where, enabled)
        return True, ""
    except Exception as exc:  # noqa: BLE001 - 返回给界面展示
        return False, str(exc)
