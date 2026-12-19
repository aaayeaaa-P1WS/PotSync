#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""共享界面构件：居中页面骨架、图标底座、应用标志、按钮图标。

3.0.0 的界面重做把「页面骨架」和几种重复出现的小装饰收进这里：
- :class:`CenteredPage` —— 宽度变化时自动把内容列居中并限制最大宽度；
- :class:`ScrollPage` —— 带垂直滚动的页面（主体是 CenteredPage）；
- :class:`IconTile` —— 淡色圆角底座上的线性图标（卡片标题用）；
- :class:`AppLogo` —— 跟随强调色的应用图标；
- :func:`set_button_icon` / :func:`refresh_theme` —— 按钮图标随主题换色。
"""

from __future__ import annotations

from PyQt5.QtCore import QSize, Qt
from PyQt5.QtWidgets import (QFrame, QLabel, QScrollArea, QSizePolicy,
                             QVBoxLayout, QWidget)

import theme
from ui import icons


def repolish(widget) -> None:
    """动态属性（QSS 选择器）变化后刷新控件样式。"""
    if widget is None:
        return
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


class CenteredPage(QWidget):
    """页面主体：左右留白随宽度自适应，内容最大 max_width 并居中。"""

    def __init__(self, parent=None, max_width: int = 1000, top: int = 24,
                 bottom: int = 24, side: int = 32):
        super().__init__(parent)
        self._max_width = max_width
        self._side = side
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(side, top, side, bottom)
        self.v.setSpacing(16)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        margin = max(self._side, (self.width() - self._max_width) // 2)
        m = self.v.contentsMargins()
        if m.left() != margin:
            self.v.setContentsMargins(margin, m.top(), margin, m.bottom())


class ScrollPage(QWidget):
    """带垂直滚动条的页面；``self.body`` 是 CenteredPage，``self.v`` 是其布局。"""

    def __init__(self, parent=None, max_width: int = 1000, top: int = 24,
                 bottom: int = 24, side: int = 32):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setObjectName("pageScroll")
        outer.addWidget(self.scroll)
        self.body = CenteredPage(self.scroll, max_width, top, bottom, side)
        self.scroll.setWidget(self.body)
        self.v = self.body.v


def hline(parent=None) -> QFrame:
    """1px 分隔线（卡片内设置行之间用）。"""
    line = QFrame(parent)
    line.setObjectName("divider")
    line.setFixedHeight(1)
    line.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    return line


class ElidedLabel(QLabel):
    """单行 QLabel：放不下时在末尾省略，完整文字放进 tooltip。

    普通的 wordWrap 对「很长的文件名 / URL」不会断开词中间，QLabel 的最小
    宽度会把整页撑出窗口。这里给单行省略的版本（配合 Ignored 横向策略）。
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full_text = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setText(text or "")

    def setText(self, text: str) -> None:  # noqa: N802 - Qt API 名称
        self._full_text = str(text or "")
        self._apply_elide()

    def fullText(self) -> str:
        return self._full_text

    def _apply_elide(self) -> None:
        fm = self.fontMetrics()
        width = max(0, self.contentsRect().width() - 2)
        shown = fm.elidedText(self._full_text, Qt.ElideRight, width)
        super().setText(shown)
        self.setToolTip(self._full_text if shown != self._full_text else "")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_elide()


class IconTile(QLabel):
    """浅色圆角底座 + 线性图标（卡片标题、状态块用）。"""

    def __init__(self, kind: str, size: int = 40, icon_size: int = 20,
                 tone: str = "accent", parent=None):
        super().__init__(parent)
        self._kind = kind
        self._icon_size = icon_size
        self._tone = tone
        self.setObjectName("iconTileAccent" if tone == "accent" else "iconTile")
        self.setFixedSize(size, size)
        self.setAlignment(Qt.AlignCenter)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.refresh_palette(theme.current())

    def refresh_palette(self, pal) -> None:
        color = pal.accent_text if self._tone == "accent" else pal.text_dim
        self.setPixmap(icons.pixmap(self._kind, color, self._icon_size))


class AppLogo(QLabel):
    """应用图标（跟随系统强调色）。"""

    def __init__(self, size: int = 36, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self.setAlignment(Qt.AlignCenter)
        self.refresh_palette(theme.current())

    def refresh_palette(self, pal) -> None:
        try:
            from ui import appicon
            dpr = float(self.devicePixelRatioF() or 1.0)
            self.setPixmap(appicon.pixmap(self._size, pal.accent, dpr))
        except Exception:
            pass


def set_button_icon(button, kind: str, role: str = "text_dim", size: int = 16) -> None:
    """给按钮设置一个随主题换色的图标（role = Palette 属性名）。

    会把规格记在 ``button._ps_icon`` 上，主题切换时由 refresh_theme() 重绘。
    调用方改变按钮状态（比如 播放→暂停）时直接再调一次本函数即可。
    """
    button._ps_icon = (kind, role, size)
    pal = theme.current()
    color = getattr(pal, role, pal.text_dim)
    button.setIcon(icons.icon(kind, color, color, size))
    button.setIconSize(QSize(size, size))


def refresh_theme(root: QWidget, pal) -> None:
    """遍历 root 下带 refresh_palette / _ps_icon 的控件并更新。"""
    for widget in root.findChildren(QWidget):
        spec = getattr(widget, "_ps_icon", None)
        if spec:
            kind, role, size = spec
            color = getattr(pal, role, pal.text_dim)
            widget.setIcon(icons.icon(kind, color, color, size))
        fn = getattr(widget, "refresh_palette", None)
        if callable(fn):
            try:
                fn(pal)
            except Exception:  # noqa: BLE001 - 视觉效果失败不应影响功能
                pass
