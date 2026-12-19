#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PotSync 客户端主窗口（PyQt5）

主页：修改昵称、设置服务器、创建房间、输入房间号/链接加入、从剪贴板一键加入
房间页：房间号与一键复制邀请链接、成员列表、媒体与同步状态、进度条（可拖动广播）、
        播放/暂停、事件日志
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional, Tuple

from PyQt5.QtCore import QTimer, QUrl, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QDesktopServices, QGuiApplication, QIcon
from PyQt5.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QListWidgetItem, QMainWindow,
    QPushButton, QStackedWidget, QStatusBar, QVBoxLayout, QWidget,
)

import diagnostics
import theme
import whatsnew
from net_client import NetClient
from pot_bridge import STATUS_RUNNING, STATUS_TEXT, PotPlayerBridge, Snapshot
from relay import EmbeddedServer
from sync_engine import SyncEngine
from tunnel import PublicEndpoint, TunnelManager
from ui import appicon
from ui import message as ui_message
from ui.home_page import build_home
from ui.notes_dialog import ask_update, show_notes
from ui.room_page import build_room
from ui.settings_page import build_settings
from ui.sidebar import Sidebar
from ui.widgets import refresh_theme, set_button_icon
from version import APP_NAME, APP_VERSION
import firewall
import shortcuts
import updater

log = logging.getLogger("potsync.ui")

CONFIG_DIR = Path.home() / ".potsync"
CONFIG_FILE = CONFIG_DIR / "config.json"
DEFAULT_SERVER = "127.0.0.1:8765"
DEFAULT_PORT = 8765
# 公网入口通过校验后，再观察一小段时间才允许复制邀请链接：
# 隧道刚分配地址时偶有抖动，立刻复制容易发出去一条马上失效的链接。
PUBLIC_LINK_SETTLE_S = 2.0

LINK_RE = re.compile(r"^\s*potsync://([^/:\s]+)(?::(\d+))?/([A-Za-z0-9]{4,10})\s*$")
CODE_RE = re.compile(r"^\s*([A-Za-z0-9]{4,10})\s*$")


def fmt_time(ms: int) -> str:
    ms = max(0, int(ms))
    total = ms // 1000
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def parse_invite(text: str) -> Tuple[Optional[str], Optional[int], Optional[str]]:
    """解析邀请链接或纯房间号，返回 (host, port, room)。

    端口缺省规则：IP/localhost → 8765（ws）；域名 → 443（wss，隧道/反代场景）。
    """
    if not text:
        return None, None, None
    m = LINK_RE.match(text)
    if m:
        host, port, code = m.group(1), m.group(2), m.group(3)
        if port:
            port = int(port)
        else:
            port = 8765 if _is_ip_host(host) else 443
        return host, port, code.upper()
    m = CODE_RE.match(text)
    if m:
        return None, None, m.group(1).upper()
    return None, None, None


def _is_ip_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    return re.match(r"^\d{1,3}(\.\d{1,3}){3}$", host) is not None


def detect_lan_ip() -> str:
    """探测本机局域网 IP（用于主机模式生成邀请链接）。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def lan_candidates() -> list:
    """本机可能被别人访问到的 IPv4 候选（去重、排除 0.0.0.0）。"""
    seen = []
    try:
        ip = detect_lan_ip()
        if ip and ip not in seen:
            seen.append(ip)
    except Exception:  # noqa: BLE001
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and ip not in seen and not ip.startswith("0."):
                seen.append(ip)
    except OSError:
        pass
    for fallback in ("127.0.0.1",):
        if fallback not in seen:
            seen.append(fallback)
    return seen


def pick_lan_ip(port: int) -> str:
    """挑一个真的能连上本机中继的地址。

    多网卡 / VPN / 切换过网络时，detect_lan_ip() 可能给出别的适配器地址
    （例如 192.168.75.x），本机连它反而不通。这里对候选逐个做一次
    真实 TCP 连接，谁通就用谁，全都不通就退回回环。
    """
    for ip in lan_candidates():
        try:
            with socket.create_connection((ip, port), timeout=0.8):
                return ip
        except OSError:
            continue
    return "127.0.0.1"


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg: dict) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                               encoding="utf-8")
    except Exception as exc:
        log.warning("保存配置失败: %s", exc)


class MainWindow(QMainWindow):
    _sigServerStarted = pyqtSignal(bool, int, str)  # 内嵌服务器启动结果（线程转投）
    _sigTunnelReady = pyqtSignal(object)            # PublicEndpoint（线程转投）
    _sigTunnelFailed = pyqtSignal(str)
    _sigTunnelStatus = pyqtSignal(str)
    _sigFirewall = pyqtSignal(bool, str)            # 防火墙权限申请结果（线程转投）
    _sigUpdateResult = pyqtSignal(bool, object, str)  # 检查更新结果(静默?, UpdateInfo|None, 错误)（线程转投）
    _sigUpdateReady = pyqtSignal(str, bool, str)      # 更新包下载结果(新exe路径, 成功?, 错误)（线程转投）
    _sigPortProbed = pyqtSignal(int, str)              # 端口占用探测结果（线程转投）：port, busy/free
    _sigServerChecked = pyqtSignal(int, bool, str, str)  # 中继自检完成（线程转投）：port, ok, err, lan_ip

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} 一起看 v{APP_VERSION} · PotPlayer 同步播放")
        self.resize(1160, 780)
        self.setMinimumSize(980, 640)
        # 半透明窗口：Win11 22H2+ 有 Mica 背板时才开，避免在旧系统上变成
        # “透出桌面、文字发虚”的廉价效果。
        self._translucent = theme.translucent_enabled()
        if self._translucent:
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WA_NoSystemBackground, True)

        self.cfg = load_config()
        self.bridge = PotPlayerBridge()
        self.net = NetClient(self)
        self.engine = SyncEngine(self.bridge, self.net, self)
        self.embedded: Optional[EmbeddedServer] = None
        self.tunnel: Optional[TunnelManager] = None
        self._server_before_host = ""
        self._host_port = DEFAULT_PORT
        self._try_ports: list = []
        self.public_endpoint: Optional[PublicEndpoint] = None
        self._tunnel_state = "off"      # off / starting / ready / failed
        self._tunnel_msg = ""
        self._public_ready_at = 0.0     # 公网入口通过校验的时刻（monotonic）

        self.room_code = ""
        self._pending: Optional[tuple] = None   # ("create",) / ("join", code)
        self._seeking = False
        self._last_media_shown = None
        self._snap: Optional[Snapshot] = None
        self._snap_t = 0.0
        self._closing = False
        self._resuming = False
        self._members: list = []
        # 可取消的前台操作（创建 / 加入房间）
        self._op: Optional[str] = None
        self._op_cancel = threading.Event()
        # 正在后台收尾的 disconnect（避免新旧两条网络线程重叠）
        self._net_stopping = threading.Event()
        self._tunnel_epoch = 0

        self._build_ui()
        self._wire()

        app = QApplication.instance()
        watcher = getattr(app, "_potsync_theme_watcher", None) if app else None
        if watcher is not None:
            watcher.changed.connect(self._on_theme_changed)
        self._on_theme_changed(theme.current())

        self.editNickname.setText(self.cfg.get("nickname", ""))
        self.editServer.setText(self.cfg.get("server", DEFAULT_SERVER))
        self.chkTunnel.setChecked(bool(self.cfg.get("tunnel", True)))
        self.chkHost.setChecked(bool(self.cfg.get("host_mode", False)))
        self.chkTunnel.setEnabled(self.chkHost.isChecked())

        # 首次启动：一次性申请全部防火墙网络权限
        QTimer.singleShot(600, self._maybe_setup_firewall)
        # 启动后静默检查更新（仅在配置了更新源时）
        QTimer.singleShot(3000, lambda: self._check_update(silent=True))
        # 更新完成后第一次启动：把这次的变化亮一次
        QTimer.singleShot(1600, self._maybe_show_whatsnew)
        # 进度条插值：两次采样之间按时间平滑推进，避免一秒一跳
        self._ui_tick = QTimer(self)
        self._ui_tick.setInterval(100)
        self._ui_tick.timeout.connect(self._tick_slider)
        self._ui_tick.start()

    # ---------- 检查更新 / 自更新 ----------

    def _check_update(self, silent: bool) -> None:
        self._persist()
        if not updater.configured_source(self.cfg):
            if not silent:
                ui_message.info(
                    self, "检查更新",
                    "尚未配置更新源。\n\n请在配置文件中添加更新源（详见 README「检查更新」一节）：\n"
                    f"{CONFIG_FILE}\n\n"
                    '  "update_repo": "你的GitHub用户名/仓库名"\n'
                    '或\n'
                    '  "update_url": "https://你的服务器/version.json"')
            return
        if not silent:
            self.status.showMessage("正在检查更新…", 5000)
        self.btnUpdate.setEnabled(False)
        self.lblUpdateHint.setText("正在检查…")
        import threading

        def work() -> None:
            try:
                info = updater.check_for_update(self.cfg)
                self._sigUpdateResult.emit(silent, info, "")
            except Exception as exc:
                self._sigUpdateResult.emit(silent, None, str(exc))

        threading.Thread(target=work, daemon=True,
                         name="potsync-updater").start()

    def _on_update_result(self, silent: bool,
                          info: Optional[updater.UpdateInfo], error: str) -> None:
        self.btnUpdate.setEnabled(True)
        if error:
            self.lblUpdateHint.setText("检查失败")
            if not silent:
                ui_message.warn(self, "检查更新", f"检查更新失败：\n{error}")
            return
        if info is None:
            self.lblUpdateHint.setText(f"已是最新版本（v{APP_VERSION}）")
            if not silent:
                ui_message.info(self, "检查更新",
                                        f"当前已是最新版本（v{APP_VERSION}）。")
            return
        # 发现新版本：用可滚动的更新说明对话框，完整展示最近几个版本的改动
        self.lblUpdateHint.setText(f"发现新版本 v{info.version.lstrip('vV')}")
        if silent:
            self.status.showMessage(
                f"发现新版本 v{info.version.lstrip('vV')}，可在「设置 → 关于」中更新", 8000)
            return
        if not self._ask_update(info):
            return
        self._download_and_apply(info)

    def _ask_update(self, info: "updater.UpdateInfo") -> bool:
        """展示「更新内容」并询问是否更新；返回用户是否确认。"""
        ver = info.version.lstrip("vV")
        section = whatsnew.section_for(ver)
        if section is not None:
            sections = [section]
        else:
            # 更新源里的说明（Markdown）：压成纯文本行，避免符号干扰阅读
            lines = []
            for raw in (info.notes or "").splitlines():
                line = raw.strip().lstrip("#").strip()
                if not line or set(line) <= set("-|= "):
                    continue
                lines.append(line)
            sections = [(ver, lines)] if lines else []
        return ask_update(self, ver, sections,
                          subtitle=f"当前 v{APP_VERSION}，可更新到 v{ver}")

    def _show_notes(self) -> None:
        """设置页「更新内容」：最近几个版本的变化。"""
        sections = whatsnew.recent_sections(5)
        if not sections:
            ui_message.info(self, "更新内容", "暂时没有可显示的更新说明。")
            return
        show_notes(self, sections, subtitle="最近几个版本的变化")

    def _maybe_show_whatsnew(self) -> None:
        """更新后第一次启动：把这次的变化亮一次。"""
        seen = str(self.cfg.get("last_seen_version", "") or "")
        if seen == APP_VERSION:
            return
        self.cfg["last_seen_version"] = APP_VERSION
        save_config(self.cfg)
        if not seen:
            return           # 全新安装，不打扰
        section = whatsnew.section_for(APP_VERSION)
        sections = [section] if section is not None else whatsnew.recent_sections(2)
        if sections:
            show_notes(self, sections,
                       subtitle=f"已更新到 v{APP_VERSION}，本次的变化")

    def _download_and_apply(self, info: "updater.UpdateInfo") -> None:
        import threading
        # 临时文件名带版本号：避免续传拼接到旧版本残留的临时文件（会损坏新包）
        safe_ver = "".join(c if (c.isalnum() or c in ".-") else "_"
                           for c in info.version)
        # 固定落在 ~/.potsync/updates/：即便替换失败，安装包也还在，可手动运行
        if updater.is_installer(info.url):
            # 安装包保留原始带版本号的文件名：PotSync-Setup-2.7.0.exe
            fname = os.path.basename(info.url.split("?", 1)[0])
            new_exe = updater.updates_dir() / (fname or f"PotSync-Setup-{safe_ver}.exe")
        else:
            new_exe = updater.updates_dir() / f"PotSync-{safe_ver}.exe"
        if new_exe.exists() and new_exe.stat().st_size > 1_000_000:
            new_exe.unlink()        # 上一轮残留，重新下载避免拼接到坏文件
        self.status.showMessage("正在下载新版本…", 10000)
        self.btnUpdate.setEnabled(False)

        def status(msg: str) -> None:
            self._sigTunnelStatus.emit(f"下载更新：{msg}")

        def work() -> None:
            try:
                updater.download_update(info, new_exe, status=status)
                self._sigUpdateReady.emit(str(new_exe), True, "")
            except Exception as exc:
                self._sigUpdateReady.emit(str(new_exe), False, str(exc))

        threading.Thread(target=work, daemon=True,
                         name="potsync-updl").start()

    def _on_update_ready(self, new_exe: str, ok: bool, error: str) -> None:
        self.btnUpdate.setEnabled(True)
        if not ok:
            ui_message.warn(self, "下载更新", f"下载失败：\n{error}")
            return
        if getattr(sys, "frozen", False):
            hint = ("更新时会自动退出并重启；如果重启失败，安装包仍保留在：\n"
                    f"{Path(new_exe).parent}\n可随时手动运行它。")
            if ui_message.ask(
                    self, "下载完成",
                    f"新版本已下载完成，现在重启并更新？\n\n{hint}",
                    ok_text="重启并更新"):
                import os
                updater.apply_and_restart(Path(sys.executable), Path(new_exe),
                                          old_pid=os.getpid())
                QApplication.instance().quit()
        else:
            ui_message.info(self, "下载完成",
                                    f"新版本已下载到：\n{new_exe}\n（源码模式运行，"
                                    "请手动替换或直接用新版本启动）")

    # ---------- 防火墙权限（首次启动一次性申请） ----------

    def _maybe_setup_firewall(self) -> None:
        import threading
        frozen = getattr(sys, "frozen", False)
        if not frozen and "--setup-firewall" not in sys.argv:
            return
        app_exe = Path(sys.executable)
        if firewall.rules_installed(app_exe):
            return
        self.status.showMessage(
            "首次运行：正在申请网络权限（将弹出一次系统授权，请点击「是」）…", 10000)

        def work() -> None:
            ok, msg = firewall.install_rules(app_exe)
            self._sigFirewall.emit(ok, msg)

        threading.Thread(target=work, daemon=True,
                         name="potsync-firewall").start()

    def _on_firewall_done(self, ok: bool, msg: str) -> None:
        if ok:
            self.status.showMessage("网络权限已就绪：以后当主机不会再被防火墙拦截", 6000)
            self._log("防火墙权限已配置完成")
        else:
            self.status.showMessage("网络权限申请未完成", 6000)
            self._log(f"⚠ 防火墙权限未配置（{msg}）：加入别人房间不受影响；"
                      "当主机时如弹出 Windows 防火墙提示，请点击「允许」")

    # ================= UI 构建 =================

    def _build_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("root")
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.sidebar = Sidebar(root)
        self.sidebar.navigate.connect(self._navigate)
        layout.addWidget(self.sidebar)

        content = QWidget(root)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self.stack = QStackedWidget(content)
        self.stack.addWidget(self._build_home())        # 0 主页
        self.stack.addWidget(self._build_room())        # 1 房间
        self.settings_page = self._build_settings()
        self.stack.addWidget(self.settings_page)       # 2 设置
        self.stack.currentChanged.connect(lambda _i: self._update_nav())
        content_layout.addWidget(self.stack, 1)
        layout.addWidget(content, 1)
        self.setCentralWidget(root)

        self.status = QStatusBar(self)
        self.setStatusBar(self.status)
        self.lblConn = QLabel("● 未连接")
        self.lblConn.setObjectName("connLabel")
        self.lblConn.setProperty("state", "idle")
        self.lblRtt = QLabel("")
        self.status.addPermanentWidget(self.lblRtt)
        # 连接中 / 重连中的「取消」按钮：状态栏里的上下文操作。
        self.btnConnCancel = QPushButton("取消")
        self.btnConnCancel.setObjectName("statusBtn")
        self.btnConnCancel.setCursor(Qt.PointingHandCursor)
        self.btnConnCancel.setFocusPolicy(Qt.NoFocus)
        self.btnConnCancel.setVisible(False)
        self.btnConnCancel.clicked.connect(self._cancel_connection)
        self.status.addPermanentWidget(self.btnConnCancel)
        self.status.addPermanentWidget(self.lblConn)
        self._update_nav()

    def _build_home(self) -> QWidget:
        return build_home(self)

    def _build_room(self) -> QWidget:
        return build_room(self)

    def _build_settings(self) -> QWidget:
        return build_settings(self)

    # ================= 导航 / 主题 / 连接状态 =================

    def _navigate(self, index: int) -> None:
        if index == 1 and not self.room_code:
            self.sidebar.set_current(self.stack.currentIndex())
            return
        self.stack.setCurrentIndex(index)

    def _update_nav(self) -> None:
        self.sidebar.set_page_enabled(1, bool(self.room_code))
        self.sidebar.set_current(self.stack.currentIndex())

    def _go_home(self) -> None:
        if self.stack.currentIndex() != 0:
            self.stack.setCurrentIndex(0)
        self._update_nav()

    def _go_room(self) -> None:
        if self.stack.currentIndex() != 1:
            self.stack.setCurrentIndex(1)
        self._update_nav()

    def _set_conn(self, state: str, text: str) -> None:
        """状态栏连接指示：用动态属性驱动配色，避免到处写死样式表。"""
        self.lblConn.setText(text)
        if self.lblConn.property("state") != state:
            self.lblConn.setProperty("state", state)
            style = self.lblConn.style()
            style.unpolish(self.lblConn)
            style.polish(self.lblConn)
        btn = getattr(self, "btnConnCancel", None)
        if btn is not None:
            # 正在执行创建 / 加入操作时，主页的进度条上已经有「取消」；
            # 其余连接中 / 重连中状态才由状态栏这个按钮兜底，避免两个「取消」并排。
            busy = state == "warn" and self._op is None
            btn.setVisible(busy)
            if busy:
                reconnecting = "重连" in text
                btn.setText("停止重连" if reconnecting else "取消")
                if reconnecting:
                    btn.setToolTip("停止自动重连，退出当前房间" if self.room_code
                                   else "停止自动重连")
                else:
                    btn.setToolTip("取消当前连接")

    def _set_badge(self, text: str, kind: str = "muted") -> None:
        badge = getattr(self, "lblBadge", None)
        if badge is None:
            return
        badge.setText(text)
        if badge.property("kind") != kind:
            badge.setProperty("kind", kind)
            style = badge.style()
            style.unpolish(badge)
            style.polish(badge)

    def _on_theme_changed(self, pal) -> None:
        if pal is None:
            pal = theme.current()
        self.sidebar.refresh(pal, pal.mode, pal.accent)
        self._apply_window_icon(pal)
        label = getattr(self, "lblThemeMode", None)
        if label is not None:
            label.setText(f"跟随系统 · {'深色' if pal.mode == 'dark' else '浅色'}")
        accent_label = getattr(self, "lblAccent", None)
        if accent_label is not None:
            accent_label.setText(f"跟随系统 · {pal.accent.upper()}")
        glass_label = getattr(self, "lblTranslucent", None)
        if glass_label is not None:
            glass_label.setText("已启用（Mica）" if pal.translucent else "已关闭")
        if getattr(self, "_members", None):
            self._on_members(self._members)
        try:
            refresh_theme(self, pal)
        except Exception:  # noqa: BLE001 - 换色失败不影响功能
            log.debug("刷新主题图标失败", exc_info=True)
        self.update()

    def _apply_window_icon(self, pal=None) -> None:
        pal = pal or theme.current()
        try:
            ic = appicon.icon(pal.accent)
            self.setWindowIcon(ic)
            app = QApplication.instance()
            if app is not None:
                app.setWindowIcon(ic)
        except Exception:  # 图标失败不影响主流程
            log.debug("设置窗口图标失败", exc_info=True)

    def _open_log_dir(self) -> None:
        try:
            folder = diagnostics.log_path().parent
            folder.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        except Exception as exc:
            self._log(f"打开日志目录失败：{exc}")

    # ---------- 快捷方式（2.7.0） ----------

    def _refresh_shortcuts(self) -> None:
        """把复选框状态同步成快捷方式是否真实存在。"""
        for where, name in (("desktop", "chkShortcutDesktop"),
                            ("start_menu", "chkShortcutStart")):
            chk = getattr(self, name, None)
            if chk is None:
                continue
            chk.blockSignals(True)
            try:
                chk.setChecked(shortcuts.is_present(where))
            finally:
                chk.blockSignals(False)

    def _on_shortcut_toggled(self, where: str, checked: bool) -> None:
        ok, err = shortcuts.apply(where, checked)
        label = shortcuts.LABELS.get(where, where)
        hint = getattr(self, "lblShortcutHint", None)
        if ok:
            msg = f"已创建{label}快捷方式" if checked else f"已删除{label}快捷方式"
            if hint is not None:
                hint.setText(msg)
            self._log(msg)
            return
        if hint is not None:
            hint.setText(f"{label}快捷方式设置失败：{err}")
        self._log(f"⚠ {label}快捷方式设置失败：{err}")
        self._refresh_shortcuts()
        ui_message.warn(self, "快捷方式", f"{label}快捷方式设置失败：\n{err}")

    # ================= 信号接线 =================

    def _wire(self) -> None:
        self._sigServerStarted.connect(self._on_server_started)
        self._sigPortProbed.connect(self._on_port_probed)
        self._sigServerChecked.connect(self._on_server_checked)
        self._sigTunnelReady.connect(self._on_tunnel_ready)
        self._sigTunnelFailed.connect(self._on_tunnel_failed)
        self._sigTunnelStatus.connect(self._on_tunnel_status)
        self._sigFirewall.connect(self._on_firewall_done)
        self._sigUpdateResult.connect(self._on_update_result)
        self._sigUpdateReady.connect(self._on_update_ready)
        for where, name in (("desktop", "chkShortcutDesktop"),
                            ("start_menu", "chkShortcutStart")):
            chk = getattr(self, name, None)
            if chk is not None:
                chk.toggled.connect(
                    lambda checked, w=where: self._on_shortcut_toggled(w, checked))
        self._refresh_shortcuts()
        n = self.net
        n.sigConnecting.connect(self._on_connecting)
        n.sigConnected.connect(self._on_connected)
        n.sigConnectionLost.connect(self._on_connection_lost)
        n.sigDisconnected.connect(self._on_disconnected)
        n.sigError.connect(self._on_error)
        n.sigRoomCreated.connect(self._on_room_created)
        n.sigRoomJoined.connect(self._on_room_joined)
        n.sigRoomResumed.connect(self._on_room_resumed)
        n.sigResumeFailed.connect(self._on_resume_failed)
        n.sigState.connect(self._on_remote_state)
        n.sigMembers.connect(self._on_members)
        n.sigNotice.connect(self._log)
        n.sigRtt.connect(lambda ms: self.lblRtt.setText(f"延迟 {ms} ms"))

        e = self.engine
        e.sigLocalState.connect(self._on_local_state)
        e.sigSyncInfo.connect(self._on_sync_info)
        e.sigLog.connect(self._log)
        e.sigBroadcastState.connect(self._broadcast_state)

    def _on_sync_info(self, text: str) -> None:
        self.lblSync.setText(text or "")
        state = "ok"
        if text.startswith("⏳"):
            state = "wait"
        elif text.startswith("⚠") or text.startswith("偏差"):
            state = "warn"
        elif text.startswith("未检测到"):
            state = "idle"
        elif not text:
            state = "ok"
        if self.lblSync.property("state") != state:
            self.lblSync.setProperty("state", state)
            style = self.lblSync.style()
            style.unpolish(self.lblSync)
            style.polish(self.lblSync)

    # ================= 配置 / 昵称 =================

    def _nickname(self) -> str:
        name = self.editNickname.text().strip()
        return name or "匿名"

    def _server(self) -> Tuple[str, int]:
        text = self.editServer.text().strip() or DEFAULT_SERVER
        host, _, port = text.partition(":")
        try:
            return host.strip(), int(port) if port else 8765
        except ValueError:
            return host.strip(), 8765

    def _persist(self) -> None:
        self.cfg["nickname"] = self.editNickname.text().strip()
        self.cfg["server"] = self.editServer.text().strip() or DEFAULT_SERVER
        self.cfg["host_mode"] = self.chkHost.isChecked()
        self.cfg["tunnel"] = self.chkTunnel.isChecked()
        save_config(self.cfg)

    def _save_nickname(self) -> None:
        self._persist()
        if self.net.connected and self.stack.currentIndex() == 1:
            self.net.rename(self._nickname())
        self.status.showMessage("昵称已保存", 2000)

    # ================= 房间进出 =================

    # ================= 操作进度 / 取消 =================

    def _begin_op(self, kind: str) -> None:
        """开始一个可取消的前台操作：创建 / 加入房间。"""
        self._op = kind
        self._op_cancel = threading.Event()
        for b in (getattr(self, "btnCreate", None), getattr(self, "btnJoin", None),
                  getattr(self, "btnJoinClip", None)):
            if b is not None:
                b.setEnabled(False)
        text = ("正在创建房间…（本地秒开，公网入口在后台连接）"
                if kind == "create" else "正在加入房间…")
        self._show_op_bar(text)

    def _show_op_bar(self, text: str = "") -> None:
        bar = getattr(self, "opBar", None)
        if bar is None:
            return
        if text and getattr(self, "lblOp", None) is not None:
            self.lblOp.setText(text)
        bar.setVisible(bool(text))

    def _end_op(self) -> None:
        self._op = None
        self._show_op_bar("")
        for b in (getattr(self, "btnCreate", None), getattr(self, "btnJoin", None),
                  getattr(self, "btnJoinClip", None)):
            if b is not None:
                b.setEnabled(True)

    def _op_cancelled(self) -> bool:
        return self._op is None or self._op_cancel.is_set()

    def _cancel_op(self) -> None:
        """取消正在进行的创建/加入：界面立刻恢复可操作，收尾放后台。"""
        if self._op is None:
            return
        self._op_cancel.set()
        self._abort_connection()

    def _abort_connection(self) -> None:
        """停掉进行中的连接/重连，回到干净的未连接主页（取消与停止重连共用）。"""
        self._pending = None
        self._try_ports = []
        self._log("已取消当前操作")
        self.status.showMessage("已取消", 3000)
        self._end_op()
        self._stop_tunnel()
        self._tunnel_state = "off"
        self._stop_embedded(wait=False)
        self._disconnect_net_async()
        self._set_conn("bad", "● 未连接")
        self._set_badge("未连接", "bad")
        self._update_reach()
        self._go_home()

    def _cancel_connection(self) -> None:
        """状态栏的「取消 / 停止重连」：中断正在进行的连接或自动重连。"""
        if self.room_code:
            # 房间里的重连：停止重试就意味着离开房间，回到主页。
            self._leave_room()
            self.status.showMessage("已停止重连，已离开房间", 3000)
            return
        if self._op is not None:
            self._cancel_op()
            return
        # 首次连接失败后进入的自动重连循环没有 op 在跑，也要能停下。
        self._abort_connection()

    def _disconnect_net_async(self) -> None:
        """后台线程里做 net.disconnect() 的 join，界面不卡；期间新的连接请求会稍等。"""
        if self._net_stopping.is_set():
            return
        self._net_stopping.set()
        net = self.net

        def work() -> None:
            try:
                net.disconnect()
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._net_stopping.clear()

        threading.Thread(target=work, daemon=True, name="potsync-net-stop").start()

    def _ensure_connected(self, pending: tuple,
                          endpoint: Optional[Tuple[str, int]] = None) -> None:
        if self._op is None and self._op_cancel.is_set():
            return
        if self._net_stopping.is_set():
            # 上一次断开还在收尾：稍等再连，避免两条网络线程重叠
            self._pending = pending
            QTimer.singleShot(120, lambda: self._ensure_connected(pending, endpoint))
            return
        self._persist()
        if self.net.connected:
            self._pending = None
            self._do_pending(pending)
        else:
            self._pending = pending
            host, port = endpoint or self._server()
            self.status.showMessage(f"正在连接 {host}:{port} …")
            self.net.connect_to(host, port)

    def _do_pending(self, pending: tuple) -> None:
        if pending[0] == "create":
            self.net.create_room(self._nickname())
        else:
            self.net.join_room(pending[1], self._nickname())

    def _create_room(self) -> None:
        if self._op is not None:
            return
        self._persist()
        self._begin_op("create")
        if self.chkHost.isChecked() and not (self.embedded and self.embedded.running):
            self._start_embedded_then_create()
        else:
            self._ensure_connected(("create",))

    # ---------- 主机模式（内嵌服务器 + 内网穿透） ----------

    def _toggle_host_mode(self, checked: bool) -> None:
        self.chkTunnel.setEnabled(checked)
        if checked:
            self._server_before_host = self.editServer.text()
            self.editServer.setText(f"{detect_lan_ip()}:{DEFAULT_PORT}")
            if self.chkTunnel.isChecked():
                self.status.showMessage("主机模式：创建房间时将自动建立公网隧道", 5000)
            else:
                self.status.showMessage("主机模式（未开内网穿透）：仅同一网络的好友可加入", 5000)
        else:
            if self._server_before_host:
                self.editServer.setText(self._server_before_host)
            self._stop_tunnel()
            self._stop_embedded(wait=False)
        self._update_reach()

    def _start_embedded_then_create(self) -> None:
        base_port = self._server()[1]
        self._try_ports = list(range(base_port, base_port + 10))
        self._persist()
        self._try_next_port()

    def _try_next_port(self) -> None:
        if self._op_cancelled():
            return
        if not self._try_ports:
            self._end_op()
            ui_message.warn(self, "内置服务器启动失败",
                                "本机 10 个连续端口均被占用，请在服务器栏更换端口后重试。")
            return
        port = self._try_ports.pop(0)
        self.status.showMessage(f"正在检查端口 {port} 是否可用…", 3000)
        threading.Thread(target=self._probe_port_worker, args=(port,),
                         daemon=True, name="potsync-port-probe").start()

    def _probe_port_worker(self, port: int) -> None:
        busy = self._port_in_use(port)
        self._sigPortProbed.emit(port, "busy" if busy else "free")

    def _on_port_probed(self, port: int, state: str) -> None:
        if self._op_cancelled():
            return
        if state == "busy":
            self._log(f"端口 {port} 已被其它程序占用，改用下一个端口…")
            self._try_next_port()
            return
        self.status.showMessage(f"正在本机启动内置服务器（端口 {port}）…", 4000)
        self.embedded = EmbeddedServer(
            "0.0.0.0", port,
            on_ready=lambda ok, err, p=port: self._sigServerStarted.emit(ok, p, err))
        self.embedded.start()

    @staticmethod
    def _port_in_use(port: int) -> bool:
        """本机该端口上是否已有进程在监听（含只监听 127.0.0.1 的情况）。"""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.4)
            return sock.connect_ex(("127.0.0.1", port)) == 0

    def _local_relay_probe(self, port: int) -> Tuple[bool, str]:
        """确认 ``127.0.0.1:port`` 真的连到我们刚起的服务器。

        Windows 允许另一个进程先占住 ``127.0.0.1:port``（常见于本机其它
        Web 服务），我们再去绑定 ``0.0.0.0:port`` 仍可能成功；此时回环
        流量会被系统优先送给那个更具体的监听者，于是公网隧道转发过去拿到
        的是别人的响应，校验阶段会报“公网响应不是 PotSync 中继服务”。
        这里用与隧道完全相同的路径做一次本机回环探测，把这种端口占用在
        建房之前就识别出来。
        """
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
                sock.sendall(b"GET / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
                data = b""
                while len(data) < 512:
                    chunk = sock.recv(256)
                    if not chunk:
                        break
                    data += chunk
        except OSError as exc:
            return False, f"{type(exc).__name__}: {exc}"
        if b"PotSync" in data:
            return True, ""
        head = data.split(b"\r\n", 1)[0].decode("latin-1", "replace")[:80]
        return False, f"回环端口返回的不是中继服务（{head or '无响应'}）"

    def _on_server_started(self, ok: bool, port: int, err: str) -> None:
        if self._op_cancelled() or self.embedded is None:
            return
        if getattr(self.embedded, "port", -1) != port:
            return
        if not ok:
            # 端口被占用则自动尝试下一个
            if self._try_ports and ("address" in err.lower() or "10048" in err
                                    or "占用" in err or "bind" in err.lower()):
                self._log(f"端口 {port} 被占用，尝试下一个端口…")
                self.embedded = None
                self._try_next_port()
                return
            self._end_op()
            ui_message.warn(self, "内置服务器启动失败",
                                f"无法在本机启动服务器：\n{err}")
            return
        # 回环自检和局域网地址挑选放到后台线程，界面不卡
        self.status.showMessage("正在确认本机中继服务…", 4000)
        threading.Thread(target=self._server_check_worker, args=(port,),
                         daemon=True, name="potsync-server-check").start()

    def _server_check_worker(self, port: int) -> None:
        probe_ok, probe_err = self._local_relay_probe(port)
        lan_ip = pick_lan_ip(port) if probe_ok else ""
        self._sigServerChecked.emit(port, probe_ok, probe_err, lan_ip)

    def _on_server_checked(self, port: int, probe_ok: bool, probe_err: str, lan_ip: str) -> None:
        if self._op_cancelled() or self.embedded is None:
            return
        if getattr(self.embedded, "port", -1) != port:
            return
        if not probe_ok:
            self._log(f"端口 {port} 被其它程序占用（{probe_err}），尝试下一个端口…")
            if self._try_ports:
                try:
                    self.embedded.stop()
                except Exception:  # noqa: BLE001
                    pass
                self.embedded = None
                self._try_next_port()
                return
            self._end_op()
            ui_message.warn(self, "端口被其它程序占用",
                                f"本机 127.0.0.1:{port} 上跑的是别的程序，"
                                f"导致公网入口无法指向本程序。\n\n"
                                f"请关闭占用该端口的程序，或在服务器栏换个端口再试。")
            return
        self._host_port = port
        self._tunnel_notice_shown = False
        lan = f"{lan_ip}:{port}"
        self.editServer.setText(lan)
        if lan_ip != detect_lan_ip():
            self._log(f"局域网地址选用 {lan_ip}:{port}（默认网卡地址连不通，已自动换一个）")
        self._persist()
        if self.chkHost.isChecked() and self.chkTunnel.isChecked():
            # 关键：先用本机地址把房间建起来（秒进房间），
            # 公网入口在后台并发竞速，好了再更新邀请链接。
            self._tunnel_state = "starting"
            self._start_tunnel(port)
        else:
            self._tunnel_state = "off"
        self._update_reach()
        # 主机自己连回环：不依赖网卡地址是否可达，也不会被防火墙的入站规则挡住。
        # 端口归属已经由 _local_relay_probe 确认过，不会再连到别人身上。
        self._ensure_connected(("create",), endpoint=("127.0.0.1", port))

    def _start_tunnel(self, local_port: int) -> None:
        self._stop_tunnel()
        self._tunnel_epoch = getattr(self, "_tunnel_epoch", 0) + 1
        epoch = self._tunnel_epoch
        self._public_ready_at = 0.0
        self.tunnel = TunnelManager(
            on_ready=lambda ep, e=epoch: e == self._tunnel_epoch and self._sigTunnelReady.emit(ep),
            on_error=lambda err, e=epoch: e == self._tunnel_epoch and self._sigTunnelFailed.emit(err),
            on_status=lambda s, e=epoch: e == self._tunnel_epoch and self._sigTunnelStatus.emit(s),
            # 失败后按 30/90/180 秒退避自动重试：朋友的网络一般几十秒就恢复，
            # 不用让用户盯着界面手动点「重试公网」。
            retry_delays=(30, 90, 180))
        preferred = self.cfg.get("tunnel_provider") or None
        self._log("正在后台建立公网入口（几种方式同时尝试，谁先通就用谁）…")
        self.tunnel.start(local_port, preferred=preferred)

    def _on_tunnel_status(self, msg: str) -> None:
        self.status.showMessage(msg, 8000)
        if "已断开" in msg:
            # 通道掉了：先把旧地址撤下来，避免好友点进失效链接；
            # TunnelManager 会在后台自动重建，成功后再刷新。
            self.public_endpoint = None
            self._tunnel_state = "starting"
            self._tunnel_msg = msg
            self._public_ready_at = 0.0
            self._log(msg)
            self._update_reach()

    def _on_tunnel_ready(self, ep: PublicEndpoint) -> None:
        # 房间早就建好了，这里只更新公网入口与邀请链接，不重连。
        self.public_endpoint = ep
        self._tunnel_state = "ready"
        self._tunnel_msg = ""
        self._public_ready_at = time.monotonic()
        if getattr(ep, "external_verified", False):
            self._log(f"公网入口已建立（外部节点确认可访问）（{ep.provider}）：{ep.display}")
            self.status.showMessage("公网入口已建立：外部节点确认可以访问", 6000)
        elif getattr(ep, "unverified", False):
            self._log(f"公网入口已建立，但本机网络访问不到它（{ep.provider}）：{ep.display}")
            self.status.showMessage(
                "公网入口已建立；本机网络访问不到它，异地好友可能可以加入", 8000)
        self.cfg["tunnel_provider"] = ep.provider
        save_config(self.cfg)
        self._log(f"公网入口已就绪（{ep.provider}）：{ep.display}")
        self.status.showMessage(
            f"公网入口已就绪（{ep.provider}），正在确认稳定性…", 4000)
        self._update_reach()
        # 稳定窗口结束后再放开复制按钮；期间入口若再次掉线，状态会重置。
        QTimer.singleShot(int(PUBLIC_LINK_SETTLE_S * 1000) + 50,
                          self._update_reach)

    def _on_tunnel_failed(self, msg: str) -> None:
        self.public_endpoint = None
        self._tunnel_state = "failed"
        self._tunnel_msg = msg
        self._public_ready_at = 0.0
        self._log(f"公网入口建立失败：{msg}")
        self.status.showMessage(
            "公网连接失败：当前只有同一个网络能加入，可点「重试公网」", 8000)
        self._update_reach()
        # 只记一次提示，不弹模态框打断操作；后台仍按 30/90/180 秒自动重试。
        if not getattr(self, "_tunnel_notice_shown", False):
            self._tunnel_notice_shown = True
            self._log("提示：打开代理（或换手机热点）后点「重试公网」；也可用 Tailscale 组网，"
                      "或把自己的服务器地址填进「服务器地址」。")

    # ---------- 公网状态展示 / 重试 ----------

    def _reach_text(self) -> tuple:
        """返回 (state, 标题, 说明)。state: off / connecting / connected / unverified / failed。"""
        if not self.chkHost.isChecked():
            if self.net.connected and self.room_code:
                return ("connected", "已连接", "已加入房间；公网入口由房主负责")
            if self.room_code:
                return ("connecting", "正在重新连接…", "")
            return ("off", "未连接", "")
        if not self.chkTunnel.isChecked():
            return ("off", "公网未连接", "未开启内网穿透：同一个网络里的朋友可以加入；异地朋友需要先开启")
        if self._tunnel_state == "starting":
            return ("connecting", "正在连接公网…", "局域网已经可以加入；公网入口就绪后这里会自动更新")
        if self._tunnel_state == "ready" and self.public_endpoint is not None:
            ep = self.public_endpoint
            url = ep.display
            if getattr(ep, "external_verified", False):
                return ("connected", "公网已连接（外部验证通过）",
                        f"{url} · 本机直接访问不了它，但外部节点确认可以连通")
            if getattr(ep, "unverified", False):
                return ("unverified", "公网已连接，但本机无法验证",
                        f"{url} · 这台电脑访问不到该地址，异地好友可能可以加入")
            if not self._copy_link_ready():
                return ("connected", "公网已连接", f"{url} · 正在确认稳定性…")
            tail = "（约 60 分钟后会过期，届时会自动换新地址）" if ep.provider == "pinggy" else ""
            return ("connected", "公网已连接", f"{url} · 本机已验证可以访问{tail}")
        if self._tunnel_state == "failed":
            return ("failed", "公网连接失败", "当前只有同一个网络能加入；可以点「重试公网」再试一次")
        return ("off", "公网未连接", "已取消公网连接；同一个网络里的朋友仍可以加入")

    def _update_reach(self) -> None:
        self._update_copy_link()
        lab = getattr(self, "lblReach", None)
        detail = getattr(self, "lblReachDetail", None)
        btn = getattr(self, "btnRetryTunnel", None)
        panel = getattr(self, "reachPanel", None)
        dot = getattr(self, "lblReachDot", None)
        if lab is None:
            return
        host_mode = self.chkHost.isChecked()
        if not host_mode and not self.room_code:
            lab.setVisible(False)
            if detail is not None:
                detail.setVisible(False)
            if btn is not None:
                btn.setVisible(False)
            if panel is not None:
                panel.setVisible(False)
            return
        state, text, desc = self._reach_text()
        lab.setVisible(True)
        lab.setText(text)
        # 面板 / 状态点 / 标题 一起换色（QSS: [reach="..."]）
        for widget in (lab, detail, panel, dot):
            if widget is None:
                continue
            if widget.property("reach") != state:
                widget.setProperty("reach", state)
                style = widget.style()
                style.unpolish(widget)
                style.polish(widget)
        if detail is not None:
            detail.setText(desc)
            detail.setVisible(bool(desc))
        if panel is not None:
            panel.setVisible(True)
        if btn is not None:
            tunnel_on = bool(host_mode and self.chkTunnel.isChecked())
            cancelling = bool(tunnel_on and state == "connecting"
                              and self._tunnel_state == "starting")
            if cancelling:
                btn.setText("取消连接")
                btn.setIcon(QIcon())
                btn._ps_icon = None
                btn.setToolTip("取消正在进行的公网连接尝试；同一个网络的朋友仍可以加入")
            else:
                btn.setText("重新连接")
                set_button_icon(btn, "refresh", "text_dim", 14)
                btn.setToolTip("重新尝试建立公网入口")
            show_retry = bool(tunnel_on and (cancelling or state in ("failed", "unverified", "off")))
            btn.setVisible(show_retry)

    def _copy_link_ready(self) -> bool:
        """公网入口是否已稳定到可以对外分享。

        主机模式只允许复制公网链接：局域网地址对异地好友没有意义，
        隧道建立期间/失败后按钮保持禁用，避免用户复制到一条无效链接。
        """
        if not self.room_code:
            return False
        if not self.chkHost.isChecked():
            # 加入方：链接就是房主的公网入口，进房后即可复制。
            return True
        if not self.chkTunnel.isChecked():
            return False
        if self._tunnel_state != "ready" or self.public_endpoint is None:
            return False
        return (time.monotonic() - self._public_ready_at) >= PUBLIC_LINK_SETTLE_S

    def _update_copy_link(self) -> None:
        btn = getattr(self, "btnCopyLink", None)
        if btn is None:
            return
        if not self.room_code:
            btn.setEnabled(False)
            btn.setToolTip("进入房间后才能复制邀请链接")
            return
        if not self.chkHost.isChecked():
            btn.setEnabled(True)
            btn.setToolTip("复制当前房间的邀请链接")
            return
        if not self.chkTunnel.isChecked():
            btn.setEnabled(False)
            btn.setToolTip("未开启内网穿透，公网邀请链接不可用")
            return
        if self._tunnel_state == "starting":
            btn.setEnabled(False)
            btn.setToolTip("公网入口正在建立，稳定后按钮会自动可用")
            return
        if self._tunnel_state == "failed":
            btn.setEnabled(False)
            btn.setToolTip("公网入口建立失败，请先点「重试公网」")
            return
        if self._tunnel_state != "ready" or self.public_endpoint is None:
            btn.setEnabled(False)
            btn.setToolTip("公网入口尚未就绪")
            return
        if not self._copy_link_ready():
            btn.setEnabled(False)
            btn.setToolTip("正在确认公网入口稳定性，稍候即可复制")
            return
        btn.setEnabled(True)
        btn.setToolTip("复制公网邀请链接（异地好友可直接加入）")

    def _retry_tunnel(self) -> None:
        if not (self.chkHost.isChecked() and self.chkTunnel.isChecked()):
            self.status.showMessage("先在主页勾选「内网穿透」再重试", 4000)
            return
        if self._tunnel_state == "starting":
            self._cancel_tunnel()
            return
        self.public_endpoint = None
        self._tunnel_state = "starting"
        self._public_ready_at = 0.0
        self._update_reach()
        self._start_tunnel(self._host_port or DEFAULT_PORT)

    def _cancel_tunnel(self) -> None:
        """取消正在进行的公网连接尝试：留在房间，同一个网络仍可加入。"""
        if self._tunnel_state != "starting":
            return
        self._stop_tunnel()
        self._tunnel_state = "off"
        self._tunnel_msg = ""
        self._log("已取消公网连接")
        self.status.showMessage("已取消公网连接；同一个网络里的朋友仍可以加入", 5000)
        self._update_reach()

    def _stop_tunnel(self) -> None:
        self._tunnel_epoch = getattr(self, "_tunnel_epoch", 0) + 1
        tunnel, self.tunnel = self.tunnel, None
        self.public_endpoint = None
        self._public_ready_at = 0.0
        if getattr(self, "_tunnel_state", "off") == "ready":
            self._tunnel_state = "off"
        if tunnel is not None:
            # stop() 要结束子进程并等看护线程退出（最坏可达 2 秒），放后台线程做。
            threading.Thread(target=tunnel.stop, daemon=True,
                             name="potsync-stop-tunnel").start()
        self.btnCreate.setEnabled(True)
        self._update_reach()

    def _stop_embedded(self, wait: bool = True) -> None:
        embedded, self.embedded = self.embedded, None
        if embedded is None:
            return
        try:
            embedded.stop()
        except Exception:  # noqa: BLE001
            return
        if wait:
            embedded.wait_stopped(2)
        else:
            threading.Thread(target=embedded.wait_stopped, args=(2,),
                             daemon=True, name="potsync-embedded-stop").start()

    def _join_from_input(self) -> None:
        if self._op is not None:
            return
        text = self.editJoin.text()
        host, port, code = parse_invite(text)
        if not code:
            self.status.showMessage("无法识别的房间号或邀请链接", 3000)
            return
        if host:
            self.editServer.setText(f"{host}:{port or 8765}")
        self._persist()
        self._begin_op("join")
        self._ensure_connected(("join", code))

    def _join_from_clipboard(self) -> None:
        if self._op is not None:
            return
        text = QGuiApplication.clipboard().text()
        host, port, code = parse_invite(text or "")
        if not code:
            self.status.showMessage("剪贴板里没有有效的邀请链接/房间号", 3000)
            self._log("剪贴板内容不是有效的邀请链接")
            return
        if host:
            self.editServer.setText(f"{host}:{port or 8765}")
        self.editJoin.setText(code)
        self._log(f"已从剪贴板读取邀请链接，加入房间 {code}")
        self._persist()
        self._begin_op("join")
        self._ensure_connected(("join", code))

    def _leave_room(self) -> None:
        self._tunnel_notice_shown = False
        if self._op is not None:
            self._op_cancel.set()
            self._end_op()
            self._pending = None
            self._try_ports = []
        self._stop_tunnel()
        self.net.leave_room()
        # 断开在后台线程完成（最多 join 1.5s）；置位后网络线程不会再重连。
        self._disconnect_net_async()
        self.engine.leave_room()
        self.room_code = ""
        self._update_reach()
        self._go_home()
        self._set_badge("未连接", "bad")
        self._set_conn("bad", "● 未连接")
        self._log("已离开房间")

    # ================= 邀请链接 =================

    def _copy_invite_link(self) -> None:
        if not self._copy_link_ready():
            hint = self.btnCopyLink.toolTip() if hasattr(self, "btnCopyLink") else ""
            self.status.showMessage(hint or "公网入口尚未稳定，暂时无法复制邀请链接", 4000)
            return
        if self.chkHost.isChecked():
            ep = self.public_endpoint
            host, port = ep.host, ep.port
            tip = f"公网链接（{ep.provider}）已复制，异地好友可直接加入"
        else:
            host, port = self._server()
            tip = "邀请链接已复制到剪贴板"
        link = f"potsync://{host}:{port}/{self.room_code}"
        QGuiApplication.clipboard().setText(link)
        self.status.showMessage(tip, 3500)
        self._log(f"邀请链接已复制：{link}")

    # ================= 网络回调 =================

    def _on_connecting(self, attempt: int, delay_ms: int) -> None:
        if attempt <= 1:
            self._set_conn("warn", "● 连接中…")
        else:
            self._set_conn("warn", f"● 重连中（第 {attempt} 次）")
        if self.stack.currentIndex() == 1 and attempt in (2, 4, 6, 8):
            self._log(f"正在重连（第 {attempt} 次，{delay_ms / 1000:.1f}s 后重试）…")

    def _on_connected(self) -> None:
        self._set_conn("ok", "● 已连接")
        self._set_badge("已连接", "ok")
        if self.stack.currentIndex() == 1 and self.room_code:
            self._resuming = True
            self.status.showMessage("已重新连上服务器，正在恢复房间…", 4000)
            self._log("已重新连上服务器，正在恢复房间…")
        else:
            self.status.showMessage("已连接服务器", 2000)
        self._update_reach()
        if self._pending:
            pending, self._pending = self._pending, None
            self._do_pending(pending)

    def _on_connection_lost(self, reason: str) -> None:
        """意外掉线：房间与成员身份都保留，只显示重连状态，绝不主动退房。"""
        self._set_conn("warn", "● 重连中…")
        self._set_badge("重连中", "warn")
        self.lblRtt.setText("")
        self._update_reach()
        if self.stack.currentIndex() == 1:
            self._log(f"⚠ 连接中断（{reason}），正在自动重连；房间与播放器状态都保留")
            self.status.showMessage("连接中断，正在自动重连…", 8000)
        else:
            self.status.showMessage(f"连接中断：{reason}", 4000)

    def _on_disconnected(self, reason: str, generation: int = -1) -> None:
        """连接线程彻底结束（主动关闭或已无法恢复）时的兜底。"""
        if self._closing:
            return
        if generation >= 0 and generation != getattr(self.net, "_generation", generation):
            return          # 旧连接线程的迟到信号：新的连接已经开始了，不能动它的状态
        if self._op is not None:
            self._end_op()
        self._set_conn("bad", "● 未连接")
        self._set_badge("未连接", "bad")
        self.lblRtt.setText("")
        if self.stack.currentIndex() == 1:
            self.engine.leave_room()
            self.room_code = ""
            self._go_home()
            self.status.showMessage("与服务器断开，已退出房间", 4000)
        self._update_reach()

    def _on_room_resumed(self, room: str, state: Optional[dict], members: list) -> None:
        """重连后服务器原地恢复了成员身份（房间还在、宽限期内）。"""
        self._resuming = False
        if self.stack.currentIndex() != 1 or self.room_code != room:
            self._enter_room(room, state, members)
            self._log(f"已恢复房间 {room}")
            return
        self._on_members(members)
        self.engine.enter_room(state)   # 重新对齐进度与播放/暂停
        self._set_badge("已恢复", "ok")
        self._log("✓ 已恢复房间，正在按服务器时间对齐进度…")
        self.status.showMessage("已恢复房间", 3000)

    def _on_resume_failed(self, message: str) -> None:
        """房间已解散/身份过期：这时才真正回主页。"""
        self._resuming = False
        self._log(f"⚠ 房间无法恢复：{message}")
        if self.stack.currentIndex() == 1:
            self.engine.leave_room()
            self.room_code = ""
            self._go_home()
            self.status.showMessage(f"房间已不存在（{message}），请重新创建或加入", 6000)

    def _on_error(self, message: str) -> None:
        if self._op is not None:
            self._end_op()
        self._log(f"⚠ {message}")
        self.status.showMessage(message, 4000)

    def _on_room_created(self, room: str, state: Optional[dict], members: list) -> None:
        self._enter_room(room, state, members)
        self._log(f"房间 {room} 已创建，把邀请链接发给好友吧")
        if self.chkHost.isChecked():
            self._log("你是主机：好友通过你的 IP 直连；关闭本程序会断开所有人")

    def _on_room_joined(self, room: str, state: Optional[dict], members: list) -> None:
        self._enter_room(room, state, members)
        self._log(f"已加入房间 {room}")

    def _enter_room(self, room: str, state: Optional[dict], members: list) -> None:
        if self._op is not None:
            self._end_op()
        self.room_code = room
        self.lblRoomCode.setText(room)
        self._update_reach()
        self._on_members(members)
        self.txtLog.clear()
        self._go_room()
        self._set_badge("已连接", "ok")
        self.engine.enter_room(state)
        if state:
            self._log(f"同步房间状态：{'暂停' if state.get('paused') else '播放中'} "
                      f"@ {fmt_time(state.get('position', 0))}")

    def _on_remote_state(self, s: dict) -> None:
        self.engine.apply_remote_state(s)

    def _on_members(self, members: list) -> None:
        self._members = list(members or [])
        self.listMembers.clear()
        count = getattr(self, "lblMemberCount", None)
        if count is not None:
            count.setText(str(len(self._members)))
        for m in self._members:
            name = str(m.get("name", "匿名") or "匿名")
            online = bool(m.get("online", True))
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, name)
            item.setData(Qt.UserRole + 1, online)
            if not online:
                item.setToolTip("离线，等待重连")
            self.listMembers.addItem(item)

    def _broadcast_state(self, state: dict) -> None:
        self.net.send_state(
            paused=state["paused"], position=state["position"],
            media=state.get("media", ""), duration=state.get("duration", 0),
            action=state.get("action", "state"))

    # ================= 本地状态显示 =================

    def _on_local_state(self, snap: Optional[Snapshot]) -> None:
        if snap is None:
            if self.stack.currentIndex() == 1:
                self.lblStatus.setText("PotPlayer 未运行")
            else:
                self.lblStatus.setText("未检测到 PotPlayer")
            return
        self._snap = snap
        self._snap_t = time.monotonic()
        self.lblStatus.setText(STATUS_TEXT.get(snap.status, "未知"))
        running = snap.status == STATUS_RUNNING
        self.btnToggle.setText("暂停" if running else "播放")
        set_button_icon(self.btnToggle, "pause" if running else "play",
                        "on_accent", 15)
        media = snap.media or "还没有打开视频"
        if media != self._last_media_shown:
            self._last_media_shown = media
            self.lblMedia.setText(media)
        if snap.duration > 0:
            if self.slider.maximum() != snap.duration:
                self.slider.setRange(0, snap.duration)
            if not self._seeking and snap.status != STATUS_RUNNING:
                # 播放中交给 100ms 插值定时器推进，避免每 400ms 跳一格
                self.slider.setValue(snap.position)
            self.lblCur.setText(fmt_time(self.slider.value() if self._seeking
                                         else snap.position))
            self.lblDur.setText(fmt_time(snap.duration))
        else:
            self.lblCur.setText("00:00")
            self.lblDur.setText("00:00")

    def _tick_slider(self) -> None:
        snap = self._snap
        if snap is None or self._seeking:
            return
        if self.stack.currentIndex() != 1 or snap.status != STATUS_RUNNING:
            return
        if snap.duration <= 0 or self.slider.maximum() != snap.duration:
            return
        pos = snap.position + int((time.monotonic() - self._snap_t) * 1000)
        pos = min(max(pos, 0), snap.duration)
        self.slider.setValue(pos)
        self.lblCur.setText(fmt_time(pos))

    # ================= 进度条 =================

    def _seek_start(self) -> None:
        self._seeking = True

    def _seek_commit(self) -> None:
        self._seeking = False
        self.engine.user_seek(self.slider.value())

    # ================= 日志 / 关闭 =================

    def _log(self, text: str) -> None:
        if not text:
            return
        from datetime import datetime
        self.txtLog.appendPlainText(f"[{datetime.now():%H:%M:%S}] {text}")

    def _copy_log(self) -> None:
        """把当前活动日志复制到剪贴板，方便发给开发者排查。"""
        text = self.txtLog.toPlainText().strip()
        if not text:
            self.status.showMessage("还没有日志可复制", 2500)
            return
        QGuiApplication.clipboard().setText(text)
        self.status.showMessage("已复制活动日志", 2500)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        pal = theme.current()
        theme.apply_titlebar(self, pal.mode == "dark")
        if getattr(self, "_translucent", False):
            if not theme.enable_backdrop(self, pal):
                # 背板没开起来：退回不透明底色，保证可读性
                self._translucent = False
                fallback = theme.build_palette(pal.mode, pal.accent, translucent=False)
                theme.apply(QApplication.instance(), fallback.mode, fallback.accent)

    def closeEvent(self, event) -> None:
        self._closing = True
        self._persist()
        try:
            self.net.leave_room()
        except Exception:  # noqa: BLE001
            pass
        self.net.shutdown()
        tunnel = self.tunnel
        self.tunnel = None
        if tunnel is not None:
            try:
                tunnel.stop()
            except Exception:  # noqa: BLE001
                pass
        self._stop_embedded()
        super().closeEvent(event)
