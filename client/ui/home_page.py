#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主页（一起看）：个人资料、创建房间、加入房间。

3.0.0 界面重做：
- 页面最大宽度 1040，左右留白随窗口宽度自适应并居中；
- 宽窗口中「创建房间」与「加入房间」并排两列，窗口变窄自动改为上下堆叠；
- 统一的字号层级 / 图标底座 / 大号主行动按钮（QSS 的 [cta="true"]）。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QCheckBox, QFrame, QGridLayout, QHBoxLayout,
                             QLabel, QLineEdit, QPushButton, QSizePolicy,
                             QVBoxLayout, QWidget)

from ui.infobutton import attach_hint
from ui.widgets import IconTile, ScrollPage

# 页面宽度达到这个值才把「创建 / 加入」并排；再窄就上下排。
WIDE_LAYOUT_MIN = 780


class HomePage(ScrollPage):
    """主页。"""

    def __init__(self, window):
        super().__init__(max_width=1040, top=28, bottom=26, side=32)
        self._window = window
        self._wide = None
        self.v.setSpacing(18)
        self._build(window)
        self._apply_columns()

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------
    def _build(self, w) -> None:
        v = self.v

        # 标题区
        head = QVBoxLayout()
        head.setSpacing(4)
        title = QLabel("一起看")
        title.setObjectName("title")
        sub = QLabel("在多台电脑之间同步 PotPlayer 的播放、暂停与进度")
        sub.setObjectName("subtitle")
        head.addWidget(title)
        head.addWidget(sub)
        v.addLayout(head)

        # 操作进度条（带「取消」）
        bar = QFrame()
        bar.setObjectName("opBar")
        bar.setVisible(False)
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(16, 8, 8, 8)
        bh.setSpacing(10)
        w.lblOp = QLabel("")
        w.lblOp.setObjectName("opText")
        w.lblOp.setWordWrap(True)
        w.btnCancelOp = QPushButton("取消")
        w.btnCancelOp.setObjectName("outlineBtn")
        w.btnCancelOp.setCursor(Qt.PointingHandCursor)
        w.btnCancelOp.setToolTip("取消当前操作")
        w.btnCancelOp.clicked.connect(w._cancel_op)
        bh.addWidget(w.lblOp, 1)
        bh.addWidget(w.btnCancelOp, 0, Qt.AlignVCenter)
        w.opBar = bar
        v.addWidget(bar)

        # 个人资料（横条卡片）
        prof = QFrame()
        prof.setObjectName("card")
        ph = QHBoxLayout(prof)
        ph.setContentsMargins(18, 14, 18, 14)
        ph.setSpacing(14)
        ph.addWidget(IconTile("user", 40, 20, "neutral"), 0, Qt.AlignVCenter)
        pcol = QVBoxLayout()
        pcol.setSpacing(7)
        ptext = QVBoxLayout()
        ptext.setSpacing(1)
        pt = QLabel("个人资料")
        pt.setObjectName("cardTitle")
        ps = QLabel("昵称会显示在房间成员列表里，随时可以改。")
        ps.setObjectName("cardSub")
        ptext.addWidget(pt)
        ptext.addWidget(ps)
        pcol.addLayout(ptext)
        irow = QHBoxLayout()
        irow.setSpacing(8)
        w.editNickname = QLineEdit()
        w.editNickname.setPlaceholderText("给自己起个名字")
        w.editNickname.setMaxLength(24)
        w.editNickname.setClearButtonEnabled(True)
        w.editNickname.returnPressed.connect(w._save_nickname)
        w.btnSaveNick = QPushButton("保存")
        w.btnSaveNick.setObjectName("outlineBtn")
        w.btnSaveNick.setCursor(Qt.PointingHandCursor)
        w.btnSaveNick.setMinimumWidth(76)
        w.btnSaveNick.clicked.connect(w._save_nickname)
        irow.addWidget(w.editNickname, 1)
        irow.addWidget(w.btnSaveNick)
        pcol.addLayout(irow)
        ph.addLayout(pcol, 1)
        v.addWidget(prof)

        # 创建 / 加入：响应式两列网格
        host = QWidget()
        host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._grid = QGridLayout(host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(16)
        self._grid.setVerticalSpacing(16)
        self.create_card = QFrame()
        self.create_card.setObjectName("heroCard")
        self.join_card = QFrame()
        self.join_card.setObjectName("card")
        self._grid.addWidget(self.create_card, 0, 0)
        self._grid.addWidget(self.join_card, 0, 1)
        self._grid.setColumnStretch(0, 1)
        self._grid.setColumnStretch(1, 1)
        v.addWidget(host)

        self._build_create(w, self.create_card)
        self._build_join(w, self.join_card)

        # 页面脚注
        foot = QHBoxLayout()
        foot.setContentsMargins(2, 0, 2, 0)
        tip = QLabel("双方需要打开同一个视频文件；房间号即邀请凭证，请只分享给一起看的人。")
        tip.setObjectName("tip")
        tip.setWordWrap(True)
        foot.addWidget(tip, 1)
        v.addLayout(foot)

    def _build_create(self, w, card: QFrame) -> None:
        box = QVBoxLayout(card)
        box.setContentsMargins(22, 18, 22, 22)
        box.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconTile("broadcast", 44, 22, "accent"), 0, Qt.AlignTop)
        ht = QVBoxLayout()
        ht.setSpacing(2)
        t = QLabel("创建房间")
        t.setObjectName("cardTitleLarge")
        s = QLabel("由你来当主机，好友通过房间号加入。")
        s.setObjectName("cardSub")
        s.setWordWrap(True)
        ht.addWidget(t)
        ht.addWidget(s)
        head.addLayout(ht, 1)
        box.addLayout(head)
        box.addSpacing(6)

        w.chkHost = QCheckBox("在本机启动中继服务器")
        w.chkHost.setCursor(Qt.PointingHandCursor)
        attach_hint(w.chkHost, "不用单独装服务端：这台电脑会开一个中继端口，同一网络里的朋友可以直接加入。")
        w.chkHost.toggled.connect(w._toggle_host_mode)
        box.addWidget(w.chkHost)
        d1 = QLabel("由这台电脑直接做主机，同一个网络里的朋友可以连上来。")
        d1.setObjectName("optionDesc")
        d1.setWordWrap(True)
        d1.setContentsMargins(27, 0, 0, 0)
        box.addWidget(d1)

        tunnel = QWidget()
        tl = QVBoxLayout(tunnel)
        tl.setContentsMargins(27, 2, 0, 0)
        tl.setSpacing(4)
        w.chkTunnel = QCheckBox("开启内网穿透，异地好友可直接加入")
        w.chkTunnel.setCursor(Qt.PointingHandCursor)
        attach_hint(w.chkTunnel, "自动生成公网地址（Cloudflare / Pinggy 等通道），不需要设置路由器端口映射。")
        tl.addWidget(w.chkTunnel)
        d2 = QLabel("自动生成公网地址，不用设置路由器；首次使用会先下载组件。")
        d2.setObjectName("optionDesc")
        d2.setWordWrap(True)
        tl.addWidget(d2)
        box.addWidget(tunnel)

        box.addStretch(1)

        w.btnCreate = QPushButton("创建房间")
        w.btnCreate.setObjectName("primaryBtn")
        w.btnCreate.setProperty("cta", True)
        w.btnCreate.setCursor(Qt.PointingHandCursor)
        w.btnCreate.clicked.connect(w._create_room)
        box.addWidget(w.btnCreate)

    def _build_join(self, w, card: QFrame) -> None:
        box = QVBoxLayout(card)
        box.setContentsMargins(22, 18, 22, 22)
        box.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconTile("link", 44, 22, "neutral"), 0, Qt.AlignTop)
        ht = QVBoxLayout()
        ht.setSpacing(2)
        t = QLabel("加入房间")
        t.setObjectName("cardTitleLarge")
        s = QLabel("输入好友分享的房间号或邀请链接。")
        s.setObjectName("cardSub")
        s.setWordWrap(True)
        ht.addWidget(t)
        ht.addWidget(s)
        head.addLayout(ht, 1)
        box.addLayout(head)
        box.addSpacing(4)

        lab = QLabel("服务器地址")
        lab.setObjectName("fieldLabel")
        w.editServer = QLineEdit()
        w.editServer.setPlaceholderText("1.2.3.4:8765")
        w.editServer.setClearButtonEnabled(True)
        hint = QLabel("局域网填内网地址；好友用公网地址（主机开了内网穿透会自动生成）。")
        hint.setObjectName("tip")
        hint.setWordWrap(True)
        box.addWidget(lab)
        box.addWidget(w.editServer)
        box.addWidget(hint)

        lab2 = QLabel("房间号 / 邀请链接")
        lab2.setObjectName("fieldLabel")
        w.editJoin = QLineEdit()
        w.editJoin.setPlaceholderText("房间号，或 potsync://… 邀请链接")
        w.editJoin.setClearButtonEnabled(True)
        w.editJoin.returnPressed.connect(w._join_from_input)
        box.addSpacing(2)
        box.addWidget(lab2)
        box.addWidget(w.editJoin)

        box.addSpacing(4)
        brow = QHBoxLayout()
        brow.setSpacing(8)
        w.btnJoin = QPushButton("加入房间")
        w.btnJoin.setObjectName("primaryBtn")
        w.btnJoin.setProperty("cta", True)
        w.btnJoin.setCursor(Qt.PointingHandCursor)
        w.btnJoin.clicked.connect(w._join_from_input)
        w.btnJoinClip = QPushButton("从剪贴板读取")
        w.btnJoinClip.setObjectName("outlineBtn")
        w.btnJoinClip.setProperty("cta", True)
        w.btnJoinClip.setCursor(Qt.PointingHandCursor)
        attach_hint(w.btnJoinClip, "读取剪贴板里的邀请链接或房间号并填进来。")
        w.btnJoinClip.clicked.connect(w._join_from_clipboard)
        brow.addWidget(w.btnJoin, 3)
        brow.addWidget(w.btnJoinClip, 2)
        box.addLayout(brow)

    # ------------------------------------------------------------------
    # 响应式两列
    # ------------------------------------------------------------------
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_columns()

    def _apply_columns(self) -> None:
        wide = self.width() >= WIDE_LAYOUT_MIN
        if wide == self._wide:
            return
        self._wide = wide
        self._grid.removeWidget(self.create_card)
        self._grid.removeWidget(self.join_card)
        self._grid.setColumnStretch(0, 1)
        self._grid.setColumnStretch(1, 1 if wide else 0)
        if wide:
            self._grid.addWidget(self.create_card, 0, 0)
            self._grid.addWidget(self.join_card, 0, 1)
        else:
            self._grid.addWidget(self.create_card, 0, 0)
            self._grid.addWidget(self.join_card, 1, 0)


def build_home(window):
    return HomePage(window)
