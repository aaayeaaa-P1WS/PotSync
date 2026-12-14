#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""房间页：房间号 / 公网状态 / 成员 / 正在播放 / 活动日志（3.0.0 重做）。

- 顶部用大号房间号 + 一块状态面板（reachPanel）说明「谁能加入」；
- 成员列表用自定义 delegate 画首字母头像 + 在线/离线；
- 播放区用「影片底座 + 媒体名」的信息层级，播放/暂停按钮带图标；
- 日志区占满剩余高度。
"""

from __future__ import annotations

from PyQt5.QtCore import QRectF, QSize, Qt
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt5.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QLabel,
                             QListWidget, QPlainTextEdit, QPushButton,
                             QSizePolicy, QSlider, QStyle,
                             QStyledItemDelegate, QVBoxLayout)

import theme
from ui.infobutton import attach_hint
from ui.widgets import IconTile, ScrollPage, set_button_icon


class MemberDelegate(QStyledItemDelegate):
    """成员行：圆形首字母头像 + 姓名 + 在线/离线小字。"""

    ROW_H = 46

    def sizeHint(self, option, index):
        return QSize(120, self.ROW_H)

    def paint(self, painter, option, index):
        pal = theme.current()
        rect = option.rect
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        if option.state & QStyle.State_MouseOver:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(pal.surface_hover))
            painter.drawRoundedRect(QRectF(rect.adjusted(2, 2, -2, -2)), 8, 8)

        name = str(index.data(Qt.DisplayRole) or "")
        online = bool(index.data(Qt.UserRole + 1))

        d = 30.0
        x = rect.left() + 5.0
        y = rect.center().y() - d / 2.0 + 0.5
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(pal.accent_soft if online else pal.surface_alt))
        painter.drawEllipse(QRectF(x, y, d, d))
        f = QFont(painter.font())
        f.setPixelSize(13)
        f.setWeight(QFont.DemiBold)
        painter.setFont(f)
        painter.setPen(QColor(pal.accent_text if online else pal.text_muted))
        initial = (name.strip()[:1] or "?").upper()
        painter.drawText(QRectF(x, y, d, d), int(Qt.AlignCenter), initial)

        f.setPixelSize(14)
        f.setWeight(QFont.Normal)
        painter.setFont(f)
        fm = QFontMetrics(f)

        status = "在线" if online else "离线"
        f2 = QFont(f)
        f2.setPixelSize(12)
        fm2 = QFontMetrics(f2)
        sw = fm2.horizontalAdvance(status) + 2
        right = rect.right() - 6.0
        painter.setFont(f2)
        painter.setPen(QColor(pal.success if online else pal.text_muted))
        painter.drawText(QRectF(right - sw, rect.top(), sw, rect.height()),
                         int(Qt.AlignRight | Qt.AlignVCenter), status)

        painter.setFont(f)
        painter.setPen(QColor(pal.text if online else pal.text_muted))
        nx = x + d + 10.0
        nw = max(10.0, right - sw - 8.0 - nx)
        painter.drawText(QRectF(nx, rect.top(), nw, rect.height()),
                         int(Qt.AlignLeft | Qt.AlignVCenter),
                         fm.elidedText(name, Qt.ElideRight, int(nw)))
        painter.restore()


class RoomPage(ScrollPage):
    def __init__(self, window):
        super().__init__(max_width=1120, top=22, bottom=18, side=32)
        self.v.setSpacing(14)
        self._build(window)

    # ------------------------------------------------------------------
    def _build(self, w) -> None:
        v = self.v

        # ---------- 顶部：房间号 + 公网状态 + 操作按钮 ----------
        top = QHBoxLayout()
        top.setSpacing(16)

        left = QVBoxLayout()
        left.setSpacing(2)
        eyebrow = QLabel("当前房间")
        eyebrow.setObjectName("eyebrow")
        w.lblRoomCode = QLabel("——————")
        w.lblRoomCode.setObjectName("roomCode")
        w.lblRoomCode.setTextInteractionFlags(Qt.TextSelectableByMouse)
        left.addWidget(eyebrow)
        left.addWidget(w.lblRoomCode)

        w.reachPanel = QFrame()
        w.reachPanel.setObjectName("reachPanel")
        w.reachPanel.setVisible(False)
        rp = QHBoxLayout(w.reachPanel)
        rp.setContentsMargins(14, 10, 16, 11)
        rp.setSpacing(10)
        w.lblReachDot = QLabel("●")
        w.lblReachDot.setObjectName("reachDot")
        w.lblReachDot.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        rc = QVBoxLayout()
        rc.setSpacing(2)
        w.lblReach = QLabel("")
        w.lblReach.setObjectName("reachState")
        w.lblReach.setWordWrap(True)
        w.lblReach.setTextInteractionFlags(Qt.TextSelectableByMouse)
        w.lblReach.setVisible(False)
        w.lblReachDetail = QLabel("")
        w.lblReachDetail.setObjectName("reachDetail")
        w.lblReachDetail.setWordWrap(True)
        w.lblReachDetail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        w.lblReachDetail.setVisible(False)
        rc.addWidget(w.lblReach)
        rc.addWidget(w.lblReachDetail)
        rp.addWidget(w.lblReachDot, 0, Qt.AlignTop)
        rp.addLayout(rc, 1)
        left.addSpacing(8)
        left.addWidget(w.reachPanel)

        right = QVBoxLayout()
        right.setSpacing(8)
        right.addStretch(1)
        brow = QHBoxLayout()
        brow.setSpacing(8)
        w.btnRetryTunnel = QPushButton("重新连接")
        w.btnRetryTunnel.setObjectName("retryTunnelBtn")
        w.btnRetryTunnel.setCursor(Qt.PointingHandCursor)
        w.btnRetryTunnel.setVisible(False)
        set_button_icon(w.btnRetryTunnel, "refresh", "text_dim", 14)
        w.btnRetryTunnel.clicked.connect(w._retry_tunnel)
        w.btnCopyLink = QPushButton("复制邀请链接")
        w.btnCopyLink.setObjectName("copyLinkBtn")
        w.btnCopyLink.setCursor(Qt.PointingHandCursor)
        w.btnCopyLink.setEnabled(False)
        w.btnCopyLink.setToolTip("进入房间后才能复制邀请链接")
        set_button_icon(w.btnCopyLink, "copy", "on_accent", 14)
        w.btnCopyLink.clicked.connect(w._copy_invite_link)
        w.btnLeave = QPushButton("离开房间")
        w.btnLeave.setObjectName("dangerBtn")
        w.btnLeave.setCursor(Qt.PointingHandCursor)
        w.btnLeave.clicked.connect(w._leave_room)
        brow.addWidget(w.btnRetryTunnel)
        brow.addWidget(w.btnCopyLink)
        brow.addWidget(w.btnLeave)
        right.addLayout(brow)
        top.addLayout(left, 1)
        top.addLayout(right, 0)
        v.addLayout(top)

        # ---------- 中部：成员 + 正在播放 ----------
        mid = QHBoxLayout()
        mid.setSpacing(14)

        members_card = QFrame()
        members_card.setObjectName("card")
        m = QVBoxLayout(members_card)
        m.setContentsMargins(16, 14, 16, 14)
        m.setSpacing(8)
        mh = QHBoxLayout()
        mh.setSpacing(8)
        mt = QLabel("成员")
        mt.setObjectName("cardTitle")
        w.lblMemberCount = QLabel("0")
        w.lblMemberCount.setObjectName("countPill")
        mh.addWidget(mt)
        mh.addWidget(w.lblMemberCount)
        mh.addStretch(1)
        m.addLayout(mh)
        w.listMembers = QListWidget()
        w.listMembers.setObjectName("memberList")
        w.listMembers.setFrameShape(QFrame.NoFrame)
        w.listMembers.setSpacing(1)
        w.listMembers.setMouseTracking(True)
        w.listMembers.setSelectionMode(QAbstractItemView.NoSelection)
        w.listMembers.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        w.listMembers.setItemDelegate(MemberDelegate(w.listMembers))
        m.addWidget(w.listMembers, 1)
        members_card.setMinimumWidth(216)
        members_card.setMaximumWidth(254)
        mid.addWidget(members_card)

        play = QFrame()
        play.setObjectName("card")
        pb = QVBoxLayout(play)
        pb.setContentsMargins(20, 14, 20, 16)
        pb.setSpacing(10)
        ph = QHBoxLayout()
        pt = QLabel("正在播放")
        pt.setObjectName("cardTitle")
        w.lblBadge = QLabel("等待连接")
        w.lblBadge.setObjectName("badge")
        w.lblBadge.setProperty("kind", "muted")
        ph.addWidget(pt)
        ph.addStretch(1)
        ph.addWidget(w.lblBadge)
        pb.addLayout(ph)

        mrow = QHBoxLayout()
        mrow.setSpacing(12)
        mrow.addWidget(IconTile("film", 46, 24, "neutral"), 0, Qt.AlignTop)
        mcol = QVBoxLayout()
        mcol.setSpacing(2)
        w.lblMedia = QLabel("—")
        w.lblMedia.setObjectName("mediaName")
        w.lblMedia.setWordWrap(True)
        w.lblStatus = QLabel("未检测到 PotPlayer")
        w.lblStatus.setObjectName("statusLine")
        w.lblStatus.setWordWrap(True)
        mcol.addWidget(w.lblMedia)
        mcol.addWidget(w.lblStatus)
        mrow.addLayout(mcol, 1)
        pb.addLayout(mrow)

        w.lblSync = QLabel("")
        w.lblSync.setObjectName("syncLabel")
        w.lblSync.setWordWrap(True)
        pb.addWidget(w.lblSync)

        prow = QHBoxLayout()
        prow.setSpacing(10)
        w.lblCur = QLabel("00:00")
        w.lblCur.setObjectName("timeText")
        w.lblCur.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        w.lblCur.setFixedWidth(42)
        w.lblDur = QLabel("00:00")
        w.lblDur.setObjectName("timeText")
        w.lblDur.setFixedWidth(42)
        w.slider = QSlider(Qt.Horizontal)
        w.slider.setRange(0, 0)
        w.slider.setCursor(Qt.PointingHandCursor)
        w.slider.sliderPressed.connect(w._seek_start)
        w.slider.sliderReleased.connect(w._seek_commit)
        prow.addWidget(w.lblCur)
        prow.addWidget(w.slider, 1)
        prow.addWidget(w.lblDur)
        pb.addLayout(prow)

        brow = QHBoxLayout()
        brow.setSpacing(8)
        w.btnPrev = QPushButton("上一集")
        w.btnPrev.setObjectName("outlineBtn")
        w.btnPrev.setCursor(Qt.PointingHandCursor)
        w.btnPrev.clicked.connect(lambda: w.engine.user_episode(-1))
        w.btnToggle = QPushButton("播放")
        w.btnToggle.setObjectName("primaryBtn")
        w.btnToggle.setCursor(Qt.PointingHandCursor)
        w.btnToggle.setMinimumWidth(100)
        set_button_icon(w.btnToggle, "play", "on_accent", 15)
        w.btnToggle.clicked.connect(w.engine.user_toggle_play_pause)
        w.btnNext = QPushButton("下一集")
        w.btnNext.setObjectName("outlineBtn")
        w.btnNext.setCursor(Qt.PointingHandCursor)
        w.btnNext.clicked.connect(lambda: w.engine.user_episode(1))
        w.btnSyncMe = QPushButton("以我的进度为准")
        w.btnSyncMe.setObjectName("outlineBtn")
        w.btnSyncMe.setCursor(Qt.PointingHandCursor)
        w.btnSyncMe.clicked.connect(w.engine.user_force_sync_to_me)
        brow.addWidget(w.btnPrev)
        brow.addWidget(w.btnToggle)
        brow.addWidget(w.btnNext)
        brow.addStretch(1)
        brow.addWidget(w.btnSyncMe)
        pb.addLayout(brow)
        mid.addWidget(play, 1)

        v.addLayout(mid)

        # ---------- 活动日志 ----------
        log_card = QFrame()
        log_card.setObjectName("card")
        lb = QVBoxLayout(log_card)
        lb.setContentsMargins(18, 12, 18, 16)
        lb.setSpacing(8)
        lh = QHBoxLayout()
        lh.setSpacing(8)
        lt = QLabel("活动日志")
        lt.setObjectName("cardTitle")
        lh.addWidget(lt)
        lh.addStretch(1)
        w.btnCopyLog = QPushButton("复制日志")
        w.btnCopyLog.setObjectName("ghostBtn")
        w.btnCopyLog.setCursor(Qt.PointingHandCursor)
        attach_hint(w.btnCopyLog, "把活动日志全文复制到剪贴板，方便排查问题。")
        set_button_icon(w.btnCopyLog, "copy", "text_dim", 13)
        w.btnCopyLog.clicked.connect(w._copy_log)
        lh.addWidget(w.btnCopyLog)
        lb.addLayout(lh)
        w.txtLog = QPlainTextEdit()
        w.txtLog.setReadOnly(True)
        w.txtLog.setObjectName("logView")
        w.txtLog.setMaximumBlockCount(300)
        w.txtLog.setMinimumHeight(130)
        lb.addWidget(w.txtLog, 1)
        v.addWidget(log_card, 1)


def build_room(window):
    return RoomPage(window)
