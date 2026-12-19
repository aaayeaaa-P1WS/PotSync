#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GUI 冒烟测试（离屏）
====================

不显示窗口，验证：界面构建、邀请链接解析、剪贴板复制/读取加入、
主机模式（勾选"在本机启动服务器"→ 内置中继启动 → 自动创建房间 → 进入房间页）。

运行：python tests/test_gui.py
"""

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# 本机开启系统代理时，强制本地回环地址直连（urllib/websockets 均读取该变量）
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))

from PyQt5.QtWidgets import QApplication  # noqa: E402
from PyQt5.QtGui import QColor, QGuiApplication   # noqa: E402

app = QApplication(sys.argv)

from main_window import MainWindow, detect_lan_ip, fmt_time, parse_invite  # noqa: E402
from version import APP_VERSION  # noqa: E402
import theme  # noqa: E402
import updater  # noqa: E402

# 测试中禁用静默检查更新：避免真实网络请求与弹窗阻塞离屏测试
updater.configured_source = lambda cfg: None


def wait_for(pred, timeout: float = 15.0, desc: str = "") -> bool:
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.05)
    if desc:
        print(f"  …等待超时: {desc}")
    return False


def main() -> int:
    # 链接解析
    assert parse_invite("potsync://1.2.3.4:8765/AB12CD") == ("1.2.3.4", 8765, "AB12CD")
    assert parse_invite("potsync://1.2.3.4/AB12CD") == ("1.2.3.4", 8765, "AB12CD")
    assert parse_invite("potsync://example.com/XY9Z22") == ("example.com", 443, "XY9Z22")
    assert parse_invite("potsync://abc-def.trycloudflare.com/XY9Z22") == \
        ("abc-def.trycloudflare.com", 443, "XY9Z22")
    assert parse_invite("  ab12cd ") == (None, None, "AB12CD")
    assert parse_invite("hello world") == (None, None, None)
    assert fmt_time(3661000) == "1:01:01"
    print("PASS  邀请链接解析 / 时间格式化")

    w = MainWindow()
    w.show()
    app.processEvents()

    # 标题栏与主页展示版本号，检查更新按钮可用
    assert APP_VERSION in w.windowTitle(), w.windowTitle()
    assert w.btnUpdate.text() == "检查更新" and w.btnUpdate.isEnabled()
    print(f"PASS  标题栏与主页版本号展示 -> v{APP_VERSION}")

    # 侧边栏导航（未入房时房间页禁用）与主题切换
    assert w.sidebar.current() == 0
    assert not w.sidebar._buttons[1][0].isEnabled()
    w.sidebar._buttons[2][0].click()
    app.processEvents()
    assert w.stack.currentIndex() == 2
    w.sidebar._buttons[0][0].click()
    app.processEvents()
    assert w.stack.currentIndex() == 0
    print("PASS  侧边栏导航（设置页往返，未入房时房间页禁用）")

    for mode, word in (("light", "浅色"), ("dark", "深色")):
        w._on_theme_changed(theme.build_palette(mode))
        app.processEvents()
        assert word in w.lblThemeMode.text(), w.lblThemeMode.text()
    assert not w.windowIcon().isNull()
    print("PASS  深浅色主题切换与窗口图标")

    # 强调色跟随系统：图标与强调色变体都要能生成（3 号同步箭头图形）
    from ui import appicon
    for accent in ("#0067C0", "#107C10", "#8764B8", "#C2410C"):
        assert not appicon.icon(accent).isNull(), accent
        assert not appicon.pixmap(24, accent).isNull(), accent
    pal = theme.build_palette("dark", "#8764B8")
    assert pal.accent == theme.fit_accent("#8764B8", "dark")
    print(f"PASS  强调色跟随（多色图标生成，当前 {pal.accent}）")

    # 设置页：冗余说明收进 ⓘ，按钮有边框；更新说明可滚动
    tips = w.settings_page.findChildren(type(w.btnUpdate), "infoBtn")
    assert len(tips) >= 3, len(tips)
    assert all(t.text_hint() for t in tips), "ⓘ 必须自带悬浮说明"
    assert all(not t.toolTip() for t in tips), "ⓘ 不再使用系统 tooltip（会延迟 700ms）"
    assert w.btnUpdate.objectName() == "outlineBtn"
    assert w.lblUpdateHint.text() == ""
    assert w.btnNotes.text() == "更新内容"
    print(f"PASS  设置页精简（{len(tips)} 个 ⓘ 即时说明 / 更新内容入口）")

    # 更新内容：纯文本解析 + 覆盖到 2.0.0
    import whatsnew
    secs = whatsnew.sections()
    versions = [v for v, _ in secs]
    assert "2.2.2" in versions and "2.0.0" in versions, versions
    text = whatsnew.load_text()
    assert "#" not in text and "**" not in text, "更新内容不能带 Markdown 符号"
    one = dict(secs)["2.2.0"]
    assert 2 <= len(one) <= 6, len(one)
    sec = whatsnew.section_for("v2.2.1")
    assert sec is not None and sec[1] == dict(secs)["2.2.1"], sec
    print("PASS  更新内容（纯文本 / 含 2.0.0 / 按版本取用）")

    # 更新弹窗：内容可滚动，且按钮文案明确
    from ui.notes_dialog import NotesDialog
    dlg = NotesDialog(w, whatsnew.recent_sections(8))
    dlg.show()
    app.processEvents()
    assert dlg.view.verticalScrollBar().maximum() > 0, "更新内容需要可滚动"
    assert dlg.btnAccept.text() == "知道了", "缺少关闭按钮"
    dlg.close()
    dlg.deleteLater()
    print("PASS  更新内容对话框（可滚动 / 有按钮）")

    # 半透明配色：开启时底色是 rgba，关闭时退回不透明 hex
    glass = theme.build_palette("dark", "#8764B8", translucent=True)
    solid = theme.build_palette("dark", "#8764B8", translucent=False)
    g_bg = glass.tokens()["bg_a"]
    s_bg = solid.tokens()["bg_a"]
    assert g_bg.startswith("rgba(") and not g_bg.endswith("1.00)"), g_bg
    assert s_bg.endswith("1.00)"), s_bg
    assert glass.tokens()["window_base"] == "transparent"
    assert solid.tokens()["window_base"] == solid.bg
    print("PASS  半透明配色（rgba 底色 / 关闭时退回不透明）")

    # Win11 规范自检：危险按钮黑字对比度 ≥4.5、控件圆角 4px、主按钮文字对比度
    def _lum(hex_color: str) -> float:
        c = QColor(hex_color)

        def ch(v: float) -> float:
            v /= 255.0
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

        return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())

    def _ratio(fg: str, bg: str) -> float:
        a, b = _lum(fg), _lum(bg)
        return (max(a, b) + 0.05) / (min(a, b) + 0.05)

    for _mode in ("light", "dark"):
        _pal = theme.build_palette(_mode, "#0067C0", translucent=False)
        _tk = _pal.tokens()
        _danger = _ratio(_tk["on_danger"], _tk["danger_solid"])
        assert _danger >= 4.5, f"{_mode} 危险按钮对比度 {_danger:.2f}"
        _primary = _ratio(_tk["on_accent"], _pal.accent)
        assert _primary >= 4.5, f"{_mode} 主按钮对比度 {_primary:.2f}"
        assert _tk["radius_small"] == "4px", _tk["radius_small"]
    print("PASS  Win11 规范（危险按钮黑字 ≥4.5 / 主按钮 ≥4.5 / 控件圆角 4px）")

    # 一键复制邀请链接（以加入方身份；主机模式需要公网入口就绪）
    w.chkHost.setChecked(False)
    w.room_code = "AB12CD"
    w._copy_invite_link()
    clip = QGuiApplication.clipboard().text()
    assert clip.startswith("potsync://") and clip.endswith("/AB12CD"), clip
    print(f"PASS  一键复制邀请链接 -> {clip}")

    # 从剪贴板读取链接并加入（自动填充房间号与服务器）
    w._join_from_clipboard()
    app.processEvents()
    assert w.editJoin.text() == "AB12CD"
    print("PASS  从剪贴板读取链接并加入（自动填充 + 触发加入）")
    w._cancel_op()  # 结束上一步的加入操作（2.6.0 起加入是可取消的前台操作），避免占用后续建房场景
    app.processEvents()

    # 主机模式：勾选后自动填本机 IP
    w.chkHost.setChecked(True)
    app.processEvents()
    host_field = w.editServer.text()
    assert host_field.endswith(":8765"), host_field
    assert host_field.split(":")[0] == detect_lan_ip(), host_field
    print(f"PASS  主机模式自动填充本机地址 -> {host_field}")

    # 主机模式创建房间：内嵌服务器启动 + 自动连接 + 进入房间页
    # （测试中关闭内网穿透，避免真实下载/建隧道；穿透链路见 tools/live_tunnel_check.py）
    w.chkTunnel.setChecked(False)
    w._create_room()
    assert wait_for(lambda: w.stack.currentIndex() == 1, 15, "创建房间并进入房间页")
    code = w.lblRoomCode.text()
    assert len(code) == 6, code
    assert w.embedded is not None and w.embedded.running
    print(f"PASS  主机模式一键建房：内嵌服务器运行中，房间 {code}")

    # 成员列表显示自己
    assert w.listMembers.count() >= 1
    print("PASS  房间页成员列表")

    # 公网未就绪时「复制邀请链接」必须禁用，且直接调用也不能复制局域网地址
    assert not w.btnCopyLink.isEnabled(), "公网未就绪时复制按钮不应可用"
    sentinel = "potsync://sentinel.invalid/ZZZZZZ"
    QGuiApplication.clipboard().setText(sentinel)
    w._copy_invite_link()
    assert QGuiApplication.clipboard().text() == sentinel, "未就绪时不应改写剪贴板"
    print("PASS  公网未就绪时复制按钮禁用且无局域网链接")

    # 模拟公网入口通过校验并稳定：按钮放开，复制的是公网地址
    from tunnel import PublicEndpoint
    w.chkTunnel.setChecked(True)
    w.public_endpoint = PublicEndpoint("demo.trycloudflare.com", 443, "cloudflared")
    w._tunnel_state = "ready"
    w._public_ready_at = time.monotonic() - 10
    w._update_reach()
    assert w.btnCopyLink.isEnabled(), w.btnCopyLink.toolTip()
    w._copy_invite_link()
    clip = QGuiApplication.clipboard().text()
    assert clip == f"potsync://demo.trycloudflare.com:443/{code}", clip
    print(f"PASS  公网稳定后复制公网链接 -> {clip}")

    # ---------- 2.6.0: 公网状态五态（未连接/连接中/已连接/已连接但本机无法验证/失败）----------
    w._tunnel_state = "starting"
    w.public_endpoint = None
    w._update_reach()
    assert w.lblReach.text() == "正在连接公网…", w.lblReach.text()
    assert w.lblReach.property("reach") == "connecting"
    assert not w.btnRetryTunnel.isHidden(), "公网连接中也要有取消按钮"
    assert w.btnRetryTunnel.text() == "取消连接"
    assert "局域网已经可以加入" in w.lblReachDetail.text()

    w._tunnel_state = "failed"
    w._tunnel_msg = "模拟失败"
    w.public_endpoint = None
    w._update_reach()
    assert w.lblReach.text() == "公网连接失败"
    assert w.lblReach.property("reach") == "failed"
    assert not w.btnRetryTunnel.isHidden(), "失败时才出现重试按钮"
    assert w.btnRetryTunnel.text() == "重新连接"
    assert "同一个网络" in w.lblReachDetail.text()
    print("PASS  公网状态：连接中 / 失败 的文案与重试按钮")

    ep = PublicEndpoint("abc.bore.pub", 12345, "bore")
    ep.unverified = True
    w.public_endpoint = ep
    w._tunnel_state = "ready"
    w._public_ready_at = time.monotonic() - 10
    w._update_reach()
    assert w.lblReach.property("reach") == "unverified", w.lblReach.property("reach")
    assert "本机无法验证" in w.lblReach.text()
    assert "外部节点确认" not in w.lblReach.text()
    assert "本机已验证" not in w.lblReachDetail.text()
    assert not w.btnRetryTunnel.isHidden(), "无法验证时也给出重试入口"

    ep.external_verified = True
    w._update_reach()
    assert w.lblReach.property("reach") == "connected"
    assert "外部验证通过" in w.lblReach.text()
    print("PASS  公网状态：已连接但本机无法验证 / 外部验证通过")

    w.chkTunnel.setChecked(False)
    w._update_reach()
    assert w.lblReach.text() == "公网未连接"
    assert w.lblReach.property("reach") == "off"
    print("PASS  公网状态：未开启内网穿透时显示未连接")

    # 非主机 / 加入方：未连接与已连接
    w.chkHost.setChecked(False)
    w.room_code = ""
    w._update_reach()
    assert w.lblReach.isHidden(), "加入方还没房间时不显示公网状态"
    w.room_code = "AB12CD"
    w.net._ws = None  # 模拟未连接
    w._update_reach()
    assert w.lblReach.property("reach") == "connecting"
    w.net._ws = object()
    w._update_reach()
    assert w.lblReach.property("reach") == "connected"
    assert "房主" in w.lblReachDetail.text()
    w.net._ws = None
    print("PASS  公网状态：加入方未连接 / 已连接文案")

    # ---------- 2.6.0: 操作可取消、取消后界面立刻可用 ----------
    w.chkHost.setChecked(True)
    w.chkTunnel.setChecked(False)
    w._begin_op("create")
    assert w._op == "create" and not w.btnCreate.isEnabled()
    assert not w.opBar.isHidden() and "正在创建房间" in w.lblOp.text()
    t0 = time.monotonic()
    w._cancel_op()
    assert time.monotonic() - t0 < 1.0, "取消操作不能卡住界面线程"
    assert w._op is None and w.btnCreate.isEnabled() and w.opBar.isHidden()
    assert w.stack.currentIndex() == 0
    print("PASS  创建/加入可取消：取消立刻回到主页并恢复按钮")

    # ---------- 3.0.1: 连接中 / 重连中都要有取消按钮 ----------
    w._set_conn("warn", "● 连接中…")
    assert not w.btnConnCancel.isHidden(), "连接中状态栏要显示取消按钮"
    assert w.btnConnCancel.text() == "取消"
    w._set_conn("warn", "● 重连中（第 2 次）")
    assert w.btnConnCancel.text() == "停止重连"
    w._set_conn("bad", "● 未连接")
    assert w.btnConnCancel.isHidden(), "非连接状态不显示取消按钮"

    w.room_code = ""
    w._set_conn("warn", "● 重连中（第 3 次）")
    w.btnConnCancel.click()
    assert w._op is None and w.lblConn.text() == "● 未连接"
    assert w.btnConnCancel.isHidden()

    w.room_code = "AB12CD"
    w._set_conn("warn", "● 重连中（第 2 次）")
    w.btnConnCancel.click()
    assert w.room_code == "" and w.stack.currentIndex() == 0
    assert w.lblConn.text() == "● 未连接"
    print("PASS  连接中 / 重连中可取消：停止重连、房间内退出重连回主页")

    # 公网连接中：同一个「重新连接」按钮变成「取消连接」，点了只停隧道
    w.chkHost.setChecked(True)
    w.chkTunnel.setChecked(True)
    w.room_code = "AB12CD"
    w._tunnel_state = "starting"
    w.public_endpoint = None
    w._update_reach()
    assert not w.btnRetryTunnel.isHidden() and w.btnRetryTunnel.text() == "取消连接"
    w._retry_tunnel()          # 连接中 → 取消
    assert w._tunnel_state == "off" and w.room_code == "AB12CD"
    assert w.lblReach.text() == "公网未连接"
    assert "已取消公网连接" in w.lblReachDetail.text()
    assert w.btnRetryTunnel.text() == "重新连接"
    assert not w.btnRetryTunnel.isHidden()
    w.room_code = ""
    w.chkTunnel.setChecked(False)
    print("PASS  公网连接中可取消（留在房间，局域网仍可加入）")

    # 停止隧道（最坏要等几个子进程退出）必须放后台，界面线程不能等
    class _SlowTunnel:
        def stop(self):
            time.sleep(1.2)

    w.tunnel = _SlowTunnel()
    t0 = time.monotonic()
    w._stop_tunnel()
    assert time.monotonic() - t0 < 0.5, "停止隧道同步等待了，界面会卡"
    assert w.tunnel is None
    w._tunnel_state = "off"
    w._update_reach()
    time.sleep(1.3)
    print("PASS  停止隧道走后台线程（界面线程耗时 < 0.5s）")

    # 收尾：断开并停止内嵌服务器
    w.net.leave_room()
    w._stop_embedded()
    assert w.embedded is None
    print("PASS  离开房间并停止内嵌服务器")

    print("\n全部通过 ✔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
