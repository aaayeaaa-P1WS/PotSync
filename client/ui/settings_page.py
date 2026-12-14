#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""设置页（3.0.0 重做）。

- 页面与主页同宽（最大 1040）并居中，内容放不下时可以垂直滚动；
- 「外观」：模式 / 强调色 / 半透明三行，右侧显示当前值 + 说明按钮（?）；
- 「快捷方式」：开始菜单 / 桌面两个开关（Windows 11 风格的 switch）；
- 「关于」：应用标志 + 版本胶囊 + 软件更新（按钮左对齐，不再挤到卡片右边缘）；
- 「日志与诊断」：单色路径 + 打开日志目录按钮。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt, QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel,
                             QPushButton, QVBoxLayout, QWidget)

from diagnostics import log_path
from ui.infobutton import InfoButton, attach_hint
from ui.widgets import AppLogo, IconTile, ScrollPage, hline, set_button_icon
from version import APP_NAME, APP_VERSION


class SettingsPage(ScrollPage):
    def __init__(self, window):
        super().__init__(max_width=1040, top=28, bottom=26, side=32)
        self._window = window
        self.v.setSpacing(16)
        self._build(window)

    # ------------------------------------------------------------------
    # 小构件
    # ------------------------------------------------------------------
    @staticmethod
    def _card(icon_kind: str, title: str, desc: str = ""):
        """卡片：图标底座 + 标题 +（可选）说明。返回 (card, vbox, head_layout)。"""
        card = QFrame()
        card.setObjectName("card")
        box = QVBoxLayout(card)
        box.setContentsMargins(22, 16, 22, 18)
        box.setSpacing(0)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconTile(icon_kind, 36, 18, "accent"), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(1)
        tl = QLabel(title)
        tl.setObjectName("cardTitle")
        col.addWidget(tl)
        if desc:
            dl = QLabel(desc)
            dl.setObjectName("cardSub")
            dl.setWordWrap(True)
            col.addWidget(dl)
        head.addLayout(col, 1)
        box.addLayout(head)
        return card, box, head

    @staticmethod
    def _text_row(title: str, desc: str):
        """左文右值的行骨架：返回 (row_widget, hbox, value_label)。"""
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 9, 0, 9)
        h.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(1)
        t = QLabel(title)
        t.setObjectName("rowTitle")
        d = QLabel(desc)
        d.setObjectName("rowDesc")
        d.setWordWrap(True)
        col.addWidget(t)
        col.addWidget(d)
        h.addLayout(col, 1)
        value = QLabel("")
        value.setObjectName("valueText")
        value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        h.addWidget(value, 0, Qt.AlignVCenter)
        return row, h, value

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------
    def _build(self, w) -> None:
        v = self.v
        head = QVBoxLayout()
        head.setSpacing(4)
        title = QLabel("设置")
        title.setObjectName("title")
        sub = QLabel("外观、快捷方式与更新。改完立即生效。")
        sub.setObjectName("subtitle")
        head.addWidget(title)
        head.addWidget(sub)
        v.addLayout(head)

        self._build_appearance(w)
        self._build_shortcuts(w)
        self._build_about(w)
        self._build_diag(w)
        v.addStretch(1)

    # ---------- 外观 ----------
    def _build_appearance(self, w) -> None:
        card, box, head = self._card(
            "palette", "外观",
            "跟随 Windows 的深色 / 浅色设置与主题色，系统里切换后会自动生效。")
        btn = QPushButton("个性化设置")
        btn.setObjectName("outlineBtn")
        btn.setCursor(Qt.PointingHandCursor)
        set_button_icon(btn, "external", "text_dim", 14)
        attach_hint(btn, "打开 Windows 的「设置 → 个性化 → 颜色」，在那里更改模式或强调色。")
        btn.clicked.connect(self._open_personalization)
        head.addWidget(btn, 0, Qt.AlignTop)
        box.addSpacing(8)

        def add_row(title, desc, attr, hint):
            row, h, value = self._text_row(title, desc)
            h.addWidget(InfoButton(hint), 0, Qt.AlignVCenter)
            box.addWidget(row)
            setattr(w, attr, value)

        add_row("模式", "跟随 Windows 的深色或浅色设置",
                "lblThemeMode",
                "跟随 Windows 的深色 / 浅色设置自动切换，约 1.5 秒内生效，无需重启。")
        box.addWidget(hline())
        add_row("强调色", "使用系统主题色（强调色）",
                "lblAccent",
                "从 Windows 个性化里读取强调色。深色模式下会自动提亮，保证文字清楚。")
        box.addWidget(hline())
        add_row("半透明", "Win11 22H2+ 的 Mica 云母 / 亚克力背板",
                "lblTranslucent",
                "半透明由 Windows 11 的 Mica / 亚克力背板实现；旧系统或关闭透明效果时会自动改用不透明底色。")
        self.v.addWidget(card)

    # ---------- 快捷方式 ----------
    def _build_shortcuts(self, w) -> None:
        card, box, head = self._card(
            "shortcut", "快捷方式",
            "在开始菜单或桌面上放一个 PotSync 入口，随时打开。取消勾选就会删除对应的快捷方式。")
        box.addSpacing(6)
        items = (
            ("chkShortcutStart", "开始菜单快捷方式", "出现在「开始」菜单的最近添加 / 全部应用里。",
             "勾选后会在开始菜单的「程序」文件夹创建 PotSync 快捷方式。"),
            ("chkShortcutDesktop", "桌面快捷方式", "在桌面放一个 PotSync 图标。",
             "勾选后会在桌面创建 PotSync 快捷方式。"),
        )
        for i, (attr, title, desc, hint) in enumerate(items):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 10, 0, 10)
            h.setSpacing(12)
            col = QVBoxLayout()
            col.setSpacing(1)
            t = QLabel(title)
            t.setObjectName("rowTitle")
            d = QLabel(desc)
            d.setObjectName("rowDesc")
            d.setWordWrap(True)
            col.addWidget(t)
            col.addWidget(d)
            h.addLayout(col, 1)

            chk = QCheckBox()
            chk.setObjectName("switchBox")
            chk.setCursor(Qt.PointingHandCursor)
            chk.setAccessibleName(title)
            attach_hint(chk, hint)
            h.addWidget(chk, 0, Qt.AlignVCenter)
            box.addWidget(row)
            setattr(w, attr, chk)
            if i == 0:
                box.addWidget(hline())

        w.lblShortcutHint = QLabel("")
        w.lblShortcutHint.setObjectName("tip")
        w.lblShortcutHint.setWordWrap(True)
        w.lblShortcutHint.setContentsMargins(0, 8, 0, 0)
        box.addWidget(w.lblShortcutHint)
        self.v.addWidget(card)

    # ---------- 关于 / 更新 ----------
    def _build_about(self, w) -> None:
        card, box, _head = self._card("info", "关于")
        ident = QHBoxLayout()
        ident.setContentsMargins(0, 12, 0, 2)
        ident.setSpacing(12)
        ident.addWidget(AppLogo(42), 0, Qt.AlignVCenter)
        icol = QVBoxLayout()
        icol.setSpacing(1)
        nm = QLabel(f"{APP_NAME} 一起看")
        nm.setObjectName("cardTitleLarge")
        about = QLabel("在多台电脑之间同步 PotPlayer 的播放、暂停与进度。")
        about.setObjectName("cardSub")
        about.setWordWrap(True)
        icol.addWidget(nm)
        icol.addWidget(about)
        ident.addLayout(icol, 1)
        pill = QLabel(f"v{APP_VERSION}")
        pill.setObjectName("versionPill")
        ident.addWidget(pill, 0, Qt.AlignVCenter)
        box.addLayout(ident)

        proto = QLabel("同步协议 2.0 · 断线自动重连 · 房间状态保留")
        proto.setObjectName("tip")
        proto.setContentsMargins(0, 2, 0, 0)
        box.addWidget(proto)

        box.addSpacing(10)
        box.addWidget(hline())
        box.addSpacing(12)

        ut = QLabel("软件更新")
        ut.setObjectName("rowTitle")
        ud = QLabel("从 GitHub 检查新版本；有新版本时会在应用内下载并安装。")
        ud.setObjectName("rowDesc")
        ud.setWordWrap(True)
        box.addWidget(ut)
        box.addWidget(ud)
        box.addSpacing(6)

        w.lblUpdateHint = QLabel("")
        w.lblUpdateHint.setObjectName("tip")
        w.lblUpdateHint.setWordWrap(True)
        box.addWidget(w.lblUpdateHint)

        uh = QHBoxLayout()
        uh.setSpacing(8)
        w.btnUpdate = QPushButton("检查更新")
        w.btnUpdate.setObjectName("outlineBtn")
        w.btnUpdate.setCursor(Qt.PointingHandCursor)
        set_button_icon(w.btnUpdate, "refresh", "text_dim", 14)
        w.btnUpdate.clicked.connect(lambda: w._check_update(silent=False))
        w.btnNotes = QPushButton("更新内容")
        w.btnNotes.setObjectName("outlineBtn")
        w.btnNotes.setCursor(Qt.PointingHandCursor)
        set_button_icon(w.btnNotes, "info", "text_dim", 14)
        w.btnNotes.clicked.connect(w._show_notes)
        uh.addWidget(w.btnUpdate)
        uh.addWidget(w.btnNotes)
        uh.addStretch(1)
        box.addLayout(uh)
        self.v.addWidget(card)

    # ---------- 日志与诊断 ----------
    def _build_diag(self, w) -> None:
        card, box, _head = self._card(
            "log", "日志与诊断",
            "运行日志会追加写入本地文件，遇到问题时可以发给开发者排查。")
        box.addSpacing(8)

        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 6, 0, 6)
        h.setSpacing(10)
        path = QLabel(str(log_path()))
        path.setObjectName("monoText")
        path.setWordWrap(True)
        path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        h.addWidget(path, 1)
        box.addWidget(row)

        bh = QHBoxLayout()
        bh.setSpacing(8)
        w.btnOpenLog = QPushButton("打开日志目录")
        w.btnOpenLog.setObjectName("outlineBtn")
        w.btnOpenLog.setCursor(Qt.PointingHandCursor)
        set_button_icon(w.btnOpenLog, "folder", "text_dim", 14)
        w.btnOpenLog.clicked.connect(w._open_log_dir)
        bh.addWidget(w.btnOpenLog)
        bh.addStretch(1)
        box.addLayout(bh)
        self.v.addWidget(card)

    # ------------------------------------------------------------------
    @staticmethod
    def _open_personalization() -> None:
        QDesktopServices.openUrl(QUrl("ms-settings:personalization-colors"))


def build_settings(window):
    return SettingsPage(window)
