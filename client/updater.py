#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
检查更新与自更新
================

更新源（优先级从高到低）：

1. ~/.potsync/config.json 中 "update_url"：指向一个 version.json 的 http(s) 地址，
   格式：{"version": "1.2.0", "url": "https://…/PotSync.exe", "notes": "更新说明"}
2. ~/.potsync/config.json 中 "update_repo"：GitHub 仓库 "owner/repo"
3. 内置默认仓库 DEFAULT_UPDATE_REPO（官方发布仓库，所有客户端开箱即可检查更新）

GitHub 仓库读取其最新 Release（tag 为版本号，资产包含安装包 PotSync-Setup-<版本>.exe 或旧式独立 exe，正文为更新说明）。

发现新版本后：断点续传下载（复用隧道模块的多镜像下载器）→ 生成替换批处理
→ 重启软件完成自更新（Windows 无法替换运行中的 exe，故由批处理在退出后替换）。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable, Optional, Tuple

import netdl
from tunnel import _download_file
from version import APP_NAME, APP_VERSION

log = logging.getLogger("potsync.updater")

# 官方发布仓库：所有客户端默认从这里检查更新（用户配置可覆盖）
DEFAULT_UPDATE_REPO = "aaayeaaa-P1WS/PotSync"

GITHUB_API = "https://api.github.com/repos/{repo}/releases/latest"
REQUEST_TIMEOUT = 20


class UpdateInfo:
    def __init__(self, version: str, url: str, notes: str = "",
                 sha256: str = "", sha256_url: str = "") -> None:
        self.version = version
        self.url = url
        self.notes = notes
        self.sha256 = sha256            # 期望的 exe SHA-256（小写 hex，可为空）
        self.sha256_url = sha256_url    # 或提供校验和文本的下载地址（可为空）

    def __repr__(self) -> str:
        return f"UpdateInfo(v{self.version}, {self.url})"


def parse_version(s: str) -> tuple:
    """'v1.2.3' / '1.2.3' → (1, 2, 3)；无法解析的部分按 0 处理。"""
    s = (s or "").strip().lstrip("vV")
    parts = []
    for piece in s.split(".")[:4]:
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(latest: str, current: str = APP_VERSION) -> bool:
    return parse_version(latest) > parse_version(current)


def _http_json(url: str) -> dict:
    """读 JSON。先走 urllib（快），被 RST 时改走 curl（HTTP/2 更抗干扰）。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": f"{APP_NAME}/{APP_VERSION}",
        "Accept": "application/vnd.github+json",
    })
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        log.debug("urllib 读取失败(%s)，改用 curl: %s", url, exc)
        return json.loads(netdl.fetch_text(url, timeout=REQUEST_TIMEOUT))


def _parse_version_json(data: dict) -> UpdateInfo:
    if not data.get("version") or not data.get("url"):
        raise ValueError("version.json 缺少 version 或 url 字段")
    return UpdateInfo(str(data["version"]), str(data["url"]),
                      str(data.get("notes", "")),
                      sha256=str(data.get("sha256", "")))


def _parse_github_release(data: dict) -> UpdateInfo:
    version = str(data.get("tag_name") or data.get("name") or "")
    assets = []
    for asset in data.get("assets", []):
        name = str(asset.get("name", "")).lower()
        dl = str(asset.get("browser_download_url", ""))
        if dl:
            assets.append((name, dl))
    exe_assets = [a for a in assets if a[0].endswith(".exe")]
    sha_assets = [a for a in assets if a[0].endswith(".sha256")]
    ver_digits = "".join(ch for ch in version if ch.isdigit())

    def pick(pool):
        versioned = [a for a in pool if ver_digits and ver_digits in a[0]]
        return (versioned or pool or [("", "")])[0]

    # 2.7.0 起主发布资产是安装包 PotSync-Setup-<版本>.exe：自动更新下载它，
    # 用 Inno Setup 的完整安装向导升级（装好后主程序一直叫 PotSync.exe）。
    chosen = pick([a for a in exe_assets if "potsync" in a[0] and "setup" in a[0]])
    if not chosen[1]:
        # 旧命名（PotSync-<版本>.exe / PotSync.exe）仍然识别
        chosen = pick([a for a in exe_assets if "potsync" in a[0]])
    if not chosen[1]:
        chosen = pick(exe_assets)
    name, url = chosen
    if not version or not url:
        raise ValueError("Release 中未找到版本号或安装包资产")
    sha256_url = ""
    for sn, sd in sha_assets:              # 优先同名文件：<资产>.sha256
        if name and sn == name + ".sha256":
            sha256_url = sd
            break
    if not sha256_url and sha_assets:      # 兼容旧发布的另一个名字
        sha256_url = sha_assets[-1][1]
    return UpdateInfo(version, url, str(data.get("body", "")),
                      sha256_url=sha256_url)


def is_installer(path) -> bool:
    """文件名是否是安装包（如 PotSync-Setup-2.7.0.exe），而不是直接运行的主程序。"""
    name = str(path).replace("\\", "/").split("/")[-1].split("?")[0].lower()
    return name.endswith(".exe") and "setup" in name


def configured_source(cfg: dict) -> Optional[str]:
    """返回实际生效的更新源描述（用于 UI 显示），完全无更新源时返回 None。"""
    if cfg.get("update_url"):
        return cfg["update_url"]
    repo = cfg.get("update_repo") or DEFAULT_UPDATE_REPO
    if repo:
        return f"github.com/{repo}"
    return None


def check_for_update(cfg: dict) -> Optional[UpdateInfo]:
    """有更新返回 UpdateInfo；已是最新返回 None；出错抛异常。"""
    if cfg.get("update_url"):
        info = _parse_version_json(_http_json(cfg["update_url"]))
    else:
        repo = cfg.get("update_repo") or DEFAULT_UPDATE_REPO
        if not repo:
            raise ValueError("未配置更新源")
        info = _parse_github_release(
            _http_json(GITHUB_API.format(repo=repo)))
    return info if is_newer(info.version) else None


def _http_text(url: str) -> str:
    """小文件文本读取（校验和 / version.json）：curl 优先，镜像兜底。"""
    return netdl.fetch_text(url, timeout=REQUEST_TIMEOUT)


def _parse_sha256_text(text: str) -> str:
    """从 sha256sum 格式文本（'<hash>  <文件名>'）提取 64 位 hex 校验和。"""
    token = (text or "").strip().split()[0].strip().lower() if text.strip() else ""
    if len(token) == 64 and all(c in "0123456789abcdef" for c in token):
        return token
    raise ValueError("校验和文件格式异常")


def _file_sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _expected_sha256(info: UpdateInfo) -> str:
    """解析期望校验和：优先内联字段，其次 sha256_url 文本；拿不到返回 ""。"""
    direct = (info.sha256 or "").strip().lower()
    if direct:
        return direct
    if info.sha256_url:
        try:
            return _parse_sha256_text(_http_text(info.sha256_url))
        except Exception as exc:
            log.warning("获取校验和失败，本次跳过校验: %s", exc)
    return ""


def download_update(info: UpdateInfo, dst: Path,
                    status: Optional[Callable[[str], None]] = None) -> Path:
    """断点续传下载新版本 exe（复用隧道模块的多镜像下载器）。

    完整性保障：发布方附带 .sha256 时，下载后必校验；校验失败删除残留
    从头重新下载一次，仍失败则抛错——绝不让损坏的包进入替换重启流程
    （历史上"续传拼接了旧版本残留临时文件"会导致新 exe 启动即报
    Failed to extract / decompression return code -3）。
    """
    expected = _expected_sha256(info)
    _download_file(info.url, dst, status=status, expected_min=1_000_000)
    if expected and _file_sha256(dst) != expected:
        log.warning("更新包校验失败，删除残留并重新完整下载")
        if status:
            status("校验失败，重新完整下载…")
        dst.unlink(missing_ok=True)
        _download_file(info.url, dst, status=status, expected_min=1_000_000)
        if _file_sha256(dst) != expected:
            dst.unlink(missing_ok=True)
            raise RuntimeError("更新包校验失败（重试后仍不一致），"
                               "请稍后再试或到发布页手动下载")
    return dst


UPDATE_DIR = Path.home() / ".potsync" / "updates"


def update_log_path() -> Path:
    log_dir = Path.home() / ".potsync" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / "update.log"


def updates_dir() -> Path:
    """下载的安装包长期保留在这里，替换失败时还能手动运行。"""
    UPDATE_DIR.mkdir(parents=True, exist_ok=True)
    return UPDATE_DIR


def _resource(name: str) -> Path:
    """在源码运行与 PyInstaller onefile 两种布局下找 resources 文件。"""
    here = Path(__file__).resolve().parent
    candidates = [here / "resources" / name]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        base = Path(meipass)
        candidates += [base / "resources" / name,
                       base / "client" / "resources" / name]
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError(f"缺少更新脚本模板：{name}")


def _ps_escape(value: object) -> str:
    """PowerShell 单引号字符串内部转义（单引号翻倍）。"""
    return str(value).replace("'", "''")


def make_update_script(current_exe: Path, new_exe: Path,
                       old_pid: Optional[int] = None) -> Path:
    """渲染"退出后替换并重启"的 PowerShell 脚本，返回脚本路径。

    这里修的正是更新后"缺 DLL / 起不来"那类问题：

    * 只等**本进程 PID** 退出（旧实现按镜像名等，多开或改名会误判，
      文件还占着就去 move）；
    * 先复制成同目录的 `*.new` 再顶替，复制失败时原程序完好无损；
    * 安装包只复制不搬走，替换/启动失败还能手动运行；
    * `Start-Process -WorkingDirectory` 指到程序目录（旧实现从 bat 的
      工作目录启动，相对路径资源会找不到）；
    * 启动后观察 8 秒，秒退则重试两次并把原因写进 `logs/update.log`，
      仍失败则弹原生消息框告知"包还在哪、怎么手动跑"。
    """
    template = _resource("update.ps1").read_text(encoding="utf-8")
    body = (template
            .replace("@@OLD_EXE@@", _ps_escape(current_exe))
            .replace("@@NEW_EXE@@", _ps_escape(new_exe))
            .replace("@@OLD_PID@@", str(int(old_pid or 0)))
            .replace("@@LOG_PATH@@", _ps_escape(update_log_path())))
    # 用唯一文件名：以前固定写 potsync_update.ps1，若上一次更新的脚本还没退出
    # （比如正停在失败提示框上），新脚本会覆盖它、或者两个实例互相踩踏，
    # 表现就是"点了更新没反应、日志里也没有新记录"。
    fd, name = tempfile.mkstemp(prefix="potsync_update_", suffix=".ps1")
    os.close(fd)
    script_path = Path(name)
    # PowerShell 5.1 按 BOM 判断 UTF-8；没有 BOM 中文会变乱码
    script_path.write_text(body, encoding="utf-8-sig")
    return script_path


def launch_flags() -> int:
    """拉起更新脚本时使用的创建标志（Windows）。

    为什么不是 DETACHED_PROCESS：PowerShell 5.1 在没有控制台的分离进程里执行
    `-File` 会立刻静默退出，脚本一行都不跑，update.log 也没有任何记录，用户看到
    的就是「点了更新没反应，重启后还是旧版本」。CREATE_NO_WINDOW 只隐藏窗口，
    脚本能正常执行，也不会闪黑框。
    """
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return int(create_no_window) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def installer_args(new_exe: Path, install_dir: Path) -> list:
    """升级参数：走完整安装向导（和手动安装一样）；/DIR 只是预填安装位置。"""
    return [str(new_exe), f"/DIR={install_dir}"]


def apply_and_restart(current_exe: Path, new_exe: Path,
                      old_pid: Optional[int] = None) -> None:
    """启动更新（调用方随后应立即退出本程序）。

    安装包（2.7.0 起）：以完整安装向导运行 Inno Setup 安装包（欢迎 → 安装位置 →
    进度 → 快捷方式 → 完成），安装位置预填为当前程序所在目录；安装器自己会
    结束仍在运行的 PotSync（PrepareToInstall），装完由向导的「打开 PotSync」启动。
    独立 exe（旧资产命名）：仍走 PowerShell 替换脚本。
    """
    if is_installer(new_exe):
        subprocess.Popen(
            installer_args(new_exe, Path(current_exe).parent),
            creationflags=launch_flags(), close_fds=True,
            cwd=str(Path(new_exe).parent),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    script = make_update_script(current_exe, new_exe, old_pid)
    # 关键：这里绝对不能用 DETACHED_PROCESS。
    # PowerShell 5.1 在 DETACHED_PROCESS 下没有可用控制台，-File 脚本会静默退出：
    # 进程立刻结束、脚本一行都没执行、update.log 也不会有任何记录，表现为
    # “点了更新没反应 / 重启后还是旧版本”。CREATE_NO_WINDOW 则只隐藏控制台窗口，
    # 脚本正常执行且不会闪出黑框。
    flags = launch_flags()
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-WindowStyle", "Hidden", "-File", str(script)],
        creationflags=flags, close_fds=True, cwd=str(script.parent),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


if __name__ == "__main__":
    print(f"{APP_NAME} {APP_VERSION}")
    print("当前版本元组:", parse_version(APP_VERSION))
