#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 QPainter 画的极简线性图标（不依赖字体/图片资源）。

全部按当前主题颜色生成位图，切换深浅色时重新生成即可。
3.0.0 起图标网格统一为 20px、1.6px 圆头笔触；新增了广播、复制、剪贴板、
文件夹、刷新、播放/暂停、影片、用户等图标，供新界面使用。
"""

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import (QColor, QFont, QIcon, QLinearGradient, QPainter,
                         QPainterPath, QPen, QPixmap)


def _dpr() -> float:
    try:
        from PyQt5.QtWidgets import QApplication
        screen = QApplication.primaryScreen()
        return float(screen.devicePixelRatio()) if screen else 1.0
    except Exception:
        return 1.0


def _canvas(size: int) -> tuple:
    ratio = _dpr()
    pm = QPixmap(int(size * ratio), int(size * ratio))
    pm.fill(Qt.transparent)
    pm.setDevicePixelRatio(ratio)
    return pm, ratio


def pixmap(kind: str, color: str, size: int = 18) -> QPixmap:
    pm, ratio = _canvas(size)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    # 注意：QPixmap 设了 devicePixelRatio 后，QPainter 已按 DPR 放大坐标，
    # 这里不能再 scale 一次，否则图形会被裁到左上角。
    pen = QPen(QColor(color))
    pen.setWidthF(max(1.4, size * 0.085))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    s = float(size)

    if kind == "home":
        path = QPainterPath()
        path.moveTo(s * 0.11, s * 0.47)
        path.lineTo(s * 0.50, s * 0.13)
        path.lineTo(s * 0.89, s * 0.47)
        p.drawPath(path)
        p.drawRoundedRect(QRectF(s * 0.23, s * 0.44, s * 0.54, s * 0.43), 2.0, 2.0)

    elif kind == "room":
        p.drawRoundedRect(QRectF(s * 0.12, s * 0.18, s * 0.76, s * 0.64), s * 0.14, s * 0.14)
        tri = QPainterPath()
        tri.moveTo(QPointF(s * 0.42, s * 0.36))
        tri.lineTo(QPointF(s * 0.66, s * 0.50))
        tri.lineTo(QPointF(s * 0.42, s * 0.64))
        tri.closeSubpath()
        p.setBrush(QColor(color))
        p.drawPath(tri)

    elif kind == "settings":
        # 三根滑杆，比齿轮更贴近 Win11 设置图标
        for i, (y, knob) in enumerate(((0.30, 0.66), (0.50, 0.34), (0.70, 0.58))):
            p.drawLine(QPointF(s * 0.18, s * y), QPointF(s * 0.82, s * y))
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(s * knob, s * y), s * 0.085, s * 0.085)
            p.setBrush(Qt.NoBrush)

    elif kind == "sun":
        p.drawEllipse(QPointF(s * 0.5, s * 0.5), s * 0.18, s * 0.18)
        for i in range(8):
            import math
            a = math.pi * i / 4
            p.drawLine(QPointF(s * (0.5 + 0.27 * math.cos(a)), s * (0.5 + 0.27 * math.sin(a))),
                       QPointF(s * (0.5 + 0.36 * math.cos(a)), s * (0.5 + 0.36 * math.sin(a))))

    elif kind == "moon":
        outer = QPainterPath()
        outer.addEllipse(QRectF(s * 0.15, s * 0.14, s * 0.68, s * 0.68))
        inner = QPainterPath()
        inner.addEllipse(QRectF(s * 0.36, s * 0.02, s * 0.62, s * 0.62))
        p.fillPath(outer.subtracted(inner), QColor(color))

    elif kind == "link":
        # 两节链环，比两个圆角矩形更像「链接」
        p.save()
        p.translate(s * 0.5, s * 0.5)
        p.rotate(-45)
        p.translate(-s * 0.5, -s * 0.5)
        p.drawRoundedRect(QRectF(s * 0.08, s * 0.34, s * 0.44, s * 0.32), s * 0.16, s * 0.16)
        p.drawRoundedRect(QRectF(s * 0.48, s * 0.34, s * 0.44, s * 0.32), s * 0.16, s * 0.16)
        p.restore()

    elif kind == "log":
        for y in (0.28, 0.50, 0.72):
            p.drawLine(QPointF(s * 0.18, s * y), QPointF(s * 0.82, s * y))

    elif kind == "broadcast":
        # 中心点 + 两侧信号弧（主机 / 公网广播）
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(s * 0.5, s * 0.5), s * 0.075, s * 0.075)
        p.setBrush(Qt.NoBrush)
        p.setPen(pen)
        for r in (0.26, 0.40):
            rect = QRectF(s * (0.5 - r), s * (0.5 - r), s * 2 * r, s * 2 * r)
            p.drawArc(rect, -48 * 16, 96 * 16)
            p.drawArc(rect, 132 * 16, 96 * 16)

    elif kind == "copy":
        p.drawRoundedRect(QRectF(s * 0.12, s * 0.22, s * 0.48, s * 0.48),
                          s * 0.09, s * 0.09)
        p.drawRoundedRect(QRectF(s * 0.40, s * 0.40, s * 0.48, s * 0.48),
                          s * 0.09, s * 0.09)

    elif kind == "clipboard":
        p.drawRoundedRect(QRectF(s * 0.20, s * 0.20, s * 0.60, s * 0.68),
                          s * 0.08, s * 0.08)
        p.drawRoundedRect(QRectF(s * 0.36, s * 0.10, s * 0.28, s * 0.18),
                          s * 0.04, s * 0.04)
        p.drawLine(QPointF(s * 0.34, s * 0.52), QPointF(s * 0.66, s * 0.52))
        p.drawLine(QPointF(s * 0.34, s * 0.68), QPointF(s * 0.58, s * 0.68))

    elif kind == "folder":
        path = QPainterPath()
        path.moveTo(s * 0.12, s * 0.30)
        path.lineTo(s * 0.40, s * 0.30)
        path.lineTo(s * 0.49, s * 0.40)
        path.lineTo(s * 0.88, s * 0.40)
        path.lineTo(s * 0.88, s * 0.82)
        path.lineTo(s * 0.12, s * 0.82)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.12, s * 0.44), QPointF(s * 0.88, s * 0.44))

    elif kind == "refresh":
        rect = QRectF(s * 0.17, s * 0.17, s * 0.66, s * 0.66)
        p.drawArc(rect, 20 * 16, 300 * 16)
        # 逆时针端在左下（约 320° 方向），顺手补个小箭头：用一段折线表示
        head = QPainterPath()
        head.moveTo(s * 0.36, s * 0.12)
        head.lineTo(s * 0.52, s * 0.14)
        head.lineTo(s * 0.43, s * 0.28)
        p.drawPath(head)

    elif kind == "play":
        tri = QPainterPath()
        tri.moveTo(QPointF(s * 0.30, s * 0.17))
        tri.lineTo(QPointF(s * 0.82, s * 0.50))
        tri.lineTo(QPointF(s * 0.30, s * 0.83))
        tri.closeSubpath()
        p.setBrush(QColor(color))
        p.setPen(Qt.NoPen)
        p.drawPath(tri)

    elif kind == "pause":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(s * 0.24, s * 0.18, s * 0.18, s * 0.64), 2.0, 2.0)
        p.drawRoundedRect(QRectF(s * 0.58, s * 0.18, s * 0.18, s * 0.64), 2.0, 2.0)

    elif kind == "film":
        p.drawRoundedRect(QRectF(s * 0.10, s * 0.18, s * 0.80, s * 0.64), s * 0.10, s * 0.10)
        tri = QPainterPath()
        tri.moveTo(QPointF(s * 0.42, s * 0.36))
        tri.lineTo(QPointF(s * 0.64, s * 0.50))
        tri.lineTo(QPointF(s * 0.42, s * 0.64))
        tri.closeSubpath()
        p.setBrush(QColor(color))
        p.setPen(Qt.NoPen)
        p.drawPath(tri)

    elif kind == "user":
        p.drawEllipse(QPointF(s * 0.5, s * 0.34), s * 0.16, s * 0.16)
        path = QPainterPath()
        path.moveTo(s * 0.16, s * 0.86)
        path.cubicTo(s * 0.18, s * 0.62, s * 0.32, s * 0.56, s * 0.5, s * 0.56)
        path.cubicTo(s * 0.68, s * 0.56, s * 0.82, s * 0.62, s * 0.84, s * 0.86)
        p.drawPath(path)

    elif kind == "users":
        # 两个错开的人像（成员）
        p.drawEllipse(QPointF(s * 0.36, s * 0.36), s * 0.15, s * 0.15)
        p.drawArc(QRectF(s * 0.08, s * 0.52, s * 0.56, s * 0.56), 0, 180 * 16)
        p.drawEllipse(QPointF(s * 0.68, s * 0.40), s * 0.12, s * 0.12)
        p.drawArc(QRectF(s * 0.44, s * 0.58, s * 0.48, s * 0.48), 0, 180 * 16)

    elif kind == "palette":
        p.drawEllipse(QRectF(s * 0.12, s * 0.16, s * 0.76, s * 0.68))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        for px, py in ((0.36, 0.36), (0.56, 0.30), (0.68, 0.47)):
            p.drawEllipse(QPointF(s * px, s * py), s * 0.05, s * 0.05)

    elif kind == "external":
        path = QPainterPath()
        path.moveTo(s * 0.44, s * 0.20)
        path.lineTo(s * 0.80, s * 0.20)
        path.lineTo(s * 0.80, s * 0.56)
        path.moveTo(s * 0.80, s * 0.20)
        path.lineTo(s * 0.44, s * 0.56)
        path.moveTo(s * 0.20, s * 0.44)
        path.lineTo(s * 0.20, s * 0.82)
        path.lineTo(s * 0.56, s * 0.82)
        path.lineTo(s * 0.56, s * 0.64)
        p.drawPath(path)

    elif kind == "info":
        p.drawEllipse(QRectF(s * 0.14, s * 0.14, s * 0.72, s * 0.72))
        p.drawLine(QPointF(s * 0.50, s * 0.46), QPointF(s * 0.50, s * 0.70))
        p.setBrush(QColor(color))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(s * 0.50, s * 0.32), s * 0.045, s * 0.045)

    elif kind == "shortcut":
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.28, s * 0.68, s * 0.56), s * 0.08, s * 0.08)
        path = QPainterPath()
        path.moveTo(s * 0.40, s * 0.58)
        path.lineTo(s * 0.68, s * 0.30)
        path.moveTo(s * 0.48, s * 0.30)
        path.lineTo(s * 0.68, s * 0.30)
        path.lineTo(s * 0.68, s * 0.50)
        p.drawPath(path)

    p.end()
    return pm


def icon(kind: str, color: str, active_color: str = None, size: int = 18) -> QIcon:
    """侧边导航 / 按钮用：普通态 color，选中态 active_color。"""
    ic = QIcon()
    ic.addPixmap(pixmap(kind, color, size), QIcon.Normal, QIcon.Off)
    ic.addPixmap(pixmap(kind, color, size), QIcon.Active, QIcon.Off)
    active = active_color or color
    ic.addPixmap(pixmap(kind, active, size), QIcon.Normal, QIcon.On)
    ic.addPixmap(pixmap(kind, active, size), QIcon.Active, QIcon.On)
    return ic


def logo(size: int = 28, accent: str = "#0067c0") -> QPixmap:
    """圆角方块 + 字母 P 的应用图标（旧版）。"""
    pm, ratio = _canvas(size)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor(accent).lighter(118))
    grad.setColorAt(1.0, QColor(accent).darker(112))
    p.setPen(Qt.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(QRectF(0.5, 0.5, size - 1, size - 1), size * 0.26, size * 0.26)

    font = QFont("Segoe UI Variable Display", int(size * 0.52))
    font.setWeight(QFont.DemiBold)
    p.setFont(font)
    p.setPen(QColor("#ffffff"))
    p.drawText(QRectF(0, -size * 0.02, size, size), Qt.AlignCenter, "P")
    p.end()
    return pm
