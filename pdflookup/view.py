from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from math import ceil

# Qt has to load before MuPDF. On Windows the two ship overlapping DLLs,
# and importing MuPDF first crashes the process.
import PySide6  # noqa: F401
import pymupdf as fitz
from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QStyledItemDelegate,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from pdflookup.style import LIGHT, Theme

from pdflookup.model import Document

RENDER_BOOST = 2.0
_CACHE_LIMIT = 8
_CACHE_BYTES = 96 * 1024 * 1024
_PAGE_MARGIN = 28
_PAGE_TOP = 22
_PAGE_GAP = 18


@dataclass(frozen=True, slots=True)
class PagePlacement:
    left: int
    top: int
    width: int
    height: int
    scale: float


def make_logo(size: int = 32, *, on_dark: bool = False) -> QPixmap:
    """Black squircle and a white corner. Inverted on a dark bar so it stays visible."""
    background = QColor("#f2f2f2" if on_dark else "#141414")
    foreground = QColor("#141414" if on_dark else "#ffffff")
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    painter.setBrush(background)
    radius = max(2.0, size * 0.22)
    painter.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
    arm = max(2.0, round(size * 0.16))
    span = max(arm * 2.2, round(size * 0.44))
    left = (size - span) / 2
    top = (size - span) / 2
    painter.setBrush(foreground)
    painter.drawRect(QRectF(left, top, arm, span))
    painter.drawRect(QRectF(left, top + span - arm, span, arm))
    painter.end()
    return pixmap


def empty_html(theme: Theme) -> str:
    return f"""
<div style="text-align:center; font-family:'Segoe UI',sans-serif;">
<p style="color:{theme.empty_title}; font-size:22px;">Drop PDFs here</p>
<p style="color:{theme.muted}; font-size:14px;">Textbook and slides. Search starts as soon as they index.</p>
<p style="color:{theme.muted}; font-size:13px;">
In search, ↑ ↓ move through hits<br>
Click the PDF to scroll with ↑ ↓ or flip single pages with ← →<br>
Ctrl+O adds PDFs<br>
Ctrl+B switches Exact and Broad<br>
Ctrl+F focuses search
</p>
</div>
"""


def merge_hit_rects(rects: list[tuple[float, float, float, float]]):
    if not rects:
        return []
    ordered = sorted(rects, key=lambda rect: (round(rect[1], 1), rect[0]))
    merged = [list(ordered[0])]
    for x0, y0, x1, y1 in ordered[1:]:
        px0, py0, px1, py1 = merged[-1]
        same_line = abs(y0 - py0) < 3 and abs((y1 - y0) - (py1 - py0)) < 4
        close = x0 <= px1 + 8
        if same_line and close:
            merged[-1] = [min(px0, x0), min(py0, y0), max(px1, x1), max(py1, y1)]
        else:
            merged.append([x0, y0, x1, y1])
    return [tuple(rect) for rect in merged]


class ResultList(QListWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.doItemsLayout()


class ResultDelegate(QStyledItemDelegate):
    def __init__(self, view: QListWidget):
        super().__init__(view)
        self.view = view
        self.theme = LIGHT

    def set_theme(self, theme: Theme):
        self.theme = theme
        self.view.viewport().update()

    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        rect = option.rect.adjusted(4, 2, -4, -2)
        if option.state & QStyle.State_Selected:
            painter.setBrush(QColor(self.theme.select))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 8, 8)
        elif option.state & QStyle.State_MouseOver:
            painter.setBrush(QColor(self.theme.hover))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 8, 8)
        title = index.data(Qt.UserRole + 1) or ""
        snippet = index.data(Qt.UserRole + 2) or ""
        text_rect = rect.adjusted(10, 8, -10, -8)
        title_font = QFont(painter.font())
        title_font.setPointSizeF(9)
        painter.setFont(title_font)
        painter.setPen(QColor(self.theme.title))
        painter.drawText(QRect(text_rect.left(), text_rect.top(), text_rect.width(), 16), Qt.AlignLeft | Qt.AlignVCenter, title)
        body_font = QFont(painter.font())
        body_font.setPointSizeF(10.5)
        painter.setFont(body_font)
        painter.setPen(QColor(self.theme.body))
        snippet_rect = QRect(text_rect.left(), text_rect.top() + 18, text_rect.width(), max(16, text_rect.height() - 18))
        painter.drawText(snippet_rect, Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop, snippet)
        painter.restore()

    def sizeHint(self, option, index):
        snippet = index.data(Qt.UserRole + 2) or ""
        width = max(80, self.view.viewport().width() - 36)
        body = QFont(option.font)
        body.setPointSizeF(10.5)
        bounds = QFontMetrics(body).boundingRect(QRect(0, 0, width, 2000), Qt.TextWordWrap, snippet)
        return QSize(width, 18 + 16 + bounds.height() + 14)


class PageView(QWidget):
    navigated = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("viewerPanel")
        self.path = ""
        self.page = 0
        self.page_count = 0
        self.page_sizes: list[tuple[float, float]] = []
        self._rects: list[tuple[float, float, float, float]] = []
        self._highlight_page: int | None = None
        self.continuous = True
        self.fit = True
        self.user_scale = 1.35
        self._render_scale = 1.35
        self._layout_key = None
        self._first_page = 0
        self._placements: list[PagePlacement] = []
        self._page_tops: list[int] = []
        self._page_images: dict[int, tuple[QLabel, tuple]] = {}
        self._positioning = False
        self._cache: OrderedDict = OrderedDict()
        self._docs: dict = {}

        self._theme = LIGHT
        self.empty = QLabel()
        self.empty.setObjectName("empty")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setTextFormat(Qt.RichText)
        self.empty.setText(empty_html(self._theme))
        self.empty.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self.holder = QWidget()
        self.holder.setObjectName("viewerPanel")
        self.holder.setCursor(Qt.OpenHandCursor)

        self.scroll = QScrollArea()
        self.scroll.installEventFilter(self)
        self.scroll.setObjectName("pageScroll")
        self.scroll.setWidgetResizable(False)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.scroll.setWidget(self.holder)
        self._pan = None
        for widget in (self.scroll.viewport(), self.holder):
            widget.installEventFilter(self)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.scroll)
        self.stack.setObjectName("viewerPanel")

        self.footer = QFrame()
        self.footer.setObjectName("footer")
        self.footer.setFixedHeight(40)
        footer = QHBoxLayout(self.footer)
        footer.setContentsMargins(10, 0, 10, 0)
        footer.setSpacing(4)
        self.prev_btn = self._tool("‹", "Previous page")
        self.next_btn = self._tool("›", "Next page")
        self.page_label = QLabel("No page")
        self.page_label.setObjectName("pageLabel")
        self.zoom_out_btn = self._tool("−", "Zoom out")
        self.fit_btn = self._tool("Fit", "Fit width")
        self.fit_btn.setCheckable(True)
        self.fit_btn.setChecked(True)
        self.zoom_in_btn = self._tool("+", "Zoom in")
        footer.addWidget(self.prev_btn)
        footer.addWidget(self.page_label)
        footer.addWidget(self.next_btn)
        footer.addStretch(1)
        footer.addWidget(self.zoom_out_btn)
        footer.addWidget(self.fit_btn)
        footer.addWidget(self.zoom_in_btn)

        self.prev_btn.clicked.connect(lambda: self._step(-1))
        self.next_btn.clicked.connect(lambda: self._step(1))
        self.zoom_out_btn.clicked.connect(self.zoom_out)
        self.zoom_in_btn.clicked.connect(self.zoom_in)
        self.fit_btn.clicked.connect(self.fit_width)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.stack, 1)
        root.addWidget(self.footer)

        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._reflow)
        self._draw_timer = QTimer(self)
        self._draw_timer.setSingleShot(True)
        self._draw_timer.timeout.connect(self._draw_visible_pages)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._update_footer()

    @property
    def canvas(self) -> QLabel | None:
        image = self._page_images.get(self.page)
        return image[0] if image else None

    def _tool(self, text: str, tip: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("tool")
        button.setFocusPolicy(Qt.NoFocus)
        button.setToolTip(tip)
        button.setCursor(Qt.PointingHandCursor)
        button.setFixedHeight(28)
        if len(text) <= 1:
            button.setFixedWidth(28)
        return button

    def set_theme(self, theme: Theme):
        self._theme = theme
        if not self.path:
            self.empty.setText(empty_html(theme))

    def show_message(self, text: str):
        self._clear_document()
        safe = (
            "<div style='text-align:center; font-family:Segoe UI,sans-serif;'>"
            f"<p style='color:{self._theme.soft}; font-size:15px;'>{_escape(text)}</p></div>"
        )
        self.empty.setText(safe)
        self.stack.setCurrentWidget(self.empty)
        self._update_footer()

    def show_empty(self):
        self._clear_document()
        self.empty.setText(empty_html(self._theme))
        self.stack.setCurrentWidget(self.empty)
        self._update_footer()

    def _clear_document(self):
        self.path = ""
        self.page = 0
        self.page_count = 0
        self.page_sizes = []
        self._rects = []
        self._highlight_page = None
        self._layout_key = None
        self._placements.clear()
        self._page_tops.clear()
        self._discard_pages()

    def show_document(self, doc: Document, page: int, rects, scroll: bool):
        if doc.page_count <= 0:
            self.show_message(doc.error or "Couldn't open this PDF.")
            return
        same_document = self.path == doc.path
        page = max(0, min(page, doc.page_count - 1))
        offset = self._page_offset() if same_document and page == self.page else 0.0
        self.path = doc.path
        if not same_document or self.page_sizes != doc.page_sizes:
            self.page_sizes = list(doc.page_sizes)
            self._layout_key = None
        self.page_count = doc.page_count
        self._rects = merge_hit_rects(list(rects))
        self._highlight_page = page if self._rects else None
        self.stack.setCurrentWidget(self.scroll)
        self._position_page(page, offset, hit=bool(scroll and self._rects), reset_x=not same_document)

    def clear_highlights(self):
        self._rects = []
        self._highlight_page = None
        self._draw_visible_pages()

    def close_path(self, path: str):
        source = self._docs.pop(path, None)
        if source is not None:
            source.close()
        self._cache = OrderedDict(item for item in self._cache.items() if item[0][0] != path)
        if self.path == path:
            self.show_empty()

    def close_all(self):
        self._clear_document()
        for source in self._docs.values():
            source.close()
        self._docs.clear()
        self._cache.clear()

    def zoom_in(self):
        self._set_user_scale(self._render_scale * 1.12)

    def zoom_out(self):
        self._set_user_scale(self._render_scale / 1.12)

    def fit_width(self):
        self.fit = True
        self.fit_btn.setChecked(True)
        self._reflow()

    def _set_user_scale(self, scale: float):
        self.fit = False
        self.fit_btn.setChecked(False)
        self.user_scale = min(3.2, max(0.45, scale))
        self._reflow()

    def set_continuous(self, continuous: bool):
        if self.continuous == continuous:
            return
        offset = self._page_offset()
        self.continuous = continuous
        if self.path:
            self._position_page(self.page, offset)

    def _step(self, delta: int):
        if not self.page_count:
            return
        self.scroll.setFocus()
        target = min(self.page_count - 1, max(0, self.page + delta))
        if target != self.page:
            self.navigated.emit(target)

    def eventFilter(self, obj, event):
        if obj is self.scroll:
            if (event.type() == QEvent.KeyPress and not self.continuous
                    and event.modifiers() == Qt.NoModifier and event.key() in (Qt.Key_Left, Qt.Key_Right)):
                self._step(1 if event.key() == Qt.Key_Right else -1)
                return True
            return False
        if event.type() == QEvent.Resize and obj is self.scroll.viewport() and self.path:
            self._fit_timer.start(30)
        if event.type() == QEvent.Wheel:
            delta = event.pixelDelta() if not event.pixelDelta().isNull() else event.angleDelta()
            if event.modifiers() & Qt.ControlModifier:
                if delta.y() > 0:
                    self.zoom_in()
                elif delta.y() < 0:
                    self.zoom_out()
                return True
            self._scroll_by(delta.x(), delta.y(), bool(event.modifiers() & Qt.ShiftModifier))
            return True
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self.scroll.setFocus(Qt.MouseFocusReason)
            self._pan = (
                event.globalPosition().toPoint(),
                self.scroll.verticalScrollBar().value(),
                self.scroll.horizontalScrollBar().value(),
            )
            self.holder.setCursor(Qt.ClosedHandCursor)
            return True
        if event.type() == QEvent.MouseMove and self._pan is not None:
            origin, vertical, horizontal = self._pan
            delta = event.globalPosition().toPoint() - origin
            self.scroll.verticalScrollBar().setValue(vertical - delta.y())
            self.scroll.horizontalScrollBar().setValue(horizontal - delta.x())
            return True
        if event.type() == QEvent.MouseButtonRelease and self._pan is not None:
            self._pan = None
            self.holder.setCursor(Qt.OpenHandCursor)
            return True
        return super().eventFilter(obj, event)

    def _scroll_by(self, dx: int, dy: int, shift: bool):
        if shift and dy and not dx:
            dx, dy = dy, 0
        if dy:
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.value() - dy)
        if dx:
            bar = self.scroll.horizontalScrollBar()
            bar.setValue(bar.value() - dx)

    def _layout_pages(self, page: int):
        viewport = self.scroll.viewport().size()
        first_page = 0 if self.continuous else page
        key = (self.path, self.continuous, first_page, viewport, self.fit, self.user_scale)
        if key == self._layout_key:
            return

        sizes = self.page_sizes if self.continuous else self.page_sizes[page:page + 1]
        available = max(240, viewport.width() - 2 * _PAGE_MARGIN)
        dimensions = []
        for width, height in sizes:
            scale = available / max(1.0, width) if self.fit else self.user_scale
            scale = min(3.2, max(0.45, scale))
            dimensions.append((max(1, ceil(width * scale)), max(1, ceil(height * scale)), scale))

        content_width = max(viewport.width(), max(width for width, _, _ in dimensions) + 2 * _PAGE_MARGIN)
        top = _PAGE_TOP
        placements = []
        for width, height, scale in dimensions:
            placements.append(PagePlacement((content_width - width) // 2, top, width, height, scale))
            top += height + _PAGE_GAP

        last = placements[-1]
        content_height = last.top + last.height + _PAGE_MARGIN
        if self.continuous:
            content_height = max(content_height, last.top - _PAGE_TOP + viewport.height())
        self._first_page = first_page
        self._placements = placements
        self._page_tops = [placement.top for placement in placements]
        self._layout_key = key
        self.holder.resize(content_width, max(viewport.height(), content_height))

    def _page_offset(self) -> float:
        if not self._placements:
            return 0.0
        placement = self._placements[self.page - self._first_page]
        value = self.scroll.verticalScrollBar().value()
        # Save the position in PDF points so resizing or zooming keeps the same passage in view.
        return max(0.0, (value - placement.top + _PAGE_TOP) / placement.scale)

    def _reflow(self):
        if self.path and self.page_sizes:
            self._position_page(self.page, self._page_offset())

    def _position_page(self, page: int, offset: float, *, hit: bool = False, reset_x: bool = False):
        self._positioning = True
        try:
            self.page = page
            show_scrollbar = self.continuous and self.page_count > 1
            policy = Qt.ScrollBarAlwaysOn if show_scrollbar else Qt.ScrollBarAsNeeded
            self.scroll.setVerticalScrollBarPolicy(policy)
            self._layout_pages(page)
            placement = self._placements[page - self._first_page]
            self._render_scale = placement.scale
            start = placement.top - _PAGE_TOP
            y = start + offset * placement.scale
            if hit:
                x0, y0, _, _ = self._rects[0]
                y = max(start, placement.top + y0 * placement.scale - self.scroll.viewport().height() * 0.22)
                self.scroll.horizontalScrollBar().setValue(round(placement.left + x0 * placement.scale - 40))
            elif reset_x:
                self.scroll.horizontalScrollBar().setValue(0)
            self.scroll.verticalScrollBar().setValue(round(y))
        finally:
            self._positioning = False
        self._update_footer()
        self._draw_visible_pages()

    def _on_scroll(self, top: int):
        if self._positioning or not self._page_tops or not self.continuous:
            return
        reading_line = top + min(64, max(_PAGE_TOP, self.scroll.viewport().height() // 6))
        index = max(0, bisect_right(self._page_tops, reading_line) - 1)
        self.page = index
        self._render_scale = self._placements[index].scale
        self._update_footer()
        self._draw_timer.start(0)

    def _discard_pages(self, keep=()):
        for page in self._page_images.keys() - keep:
            label, _ = self._page_images.pop(page)
            label.hide()
            label.deleteLater()

    def _draw_visible_pages(self):
        if not self.path or not self._page_tops:
            return
        top = self.scroll.verticalScrollBar().value()
        bottom = top + self.scroll.viewport().height()
        # The holder spans the document, while only its visible pages own pixmaps.
        first = max(0, bisect_right(self._page_tops, top) - 1)
        last = max(first + 1, bisect_left(self._page_tops, bottom))
        pages = range(self._first_page + first, self._first_page + last)
        self._discard_pages(pages)
        for page in pages:
            placement = self._placements[page - self._first_page]
            entry = self._page_images.get(page)
            if entry is None:
                label = QLabel(self.holder)
                label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
                label.setAttribute(Qt.WA_TransparentForMouseEvents)
            else:
                label, _ = entry
            label.setGeometry(placement.left, placement.top, placement.width, placement.height)
            rects = tuple(self._rects) if page == self._highlight_page else ()
            key = (self.path, placement.scale, rects)
            if entry is None or entry[1] != key:
                try:
                    base = self._base_image(self.path, page, placement.scale)
                    if base.isNull():
                        raise ValueError("Empty page image")
                    image = self._paint_highlights(base, rects, placement.scale)
                    label.setPixmap(QPixmap.fromImage(image))
                    label.setToolTip("")
                except Exception as exc:
                    label.setText("Couldn't draw this page.")
                    label.setToolTip(str(exc))
                self._page_images[page] = (label, key)
            label.show()

    def _base_image(self, path: str, page: int, scale: float) -> QImage:
        key = (path, page, round(scale, 3))
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        source = self._docs.get(path)
        if source is None:
            source = fitz.open(path)
            self._docs[path] = source
        pdf_page = source.load_page(page)
        matrix = fitz.Matrix(scale * RENDER_BOOST, scale * RENDER_BOOST)
        pix = pdf_page.get_pixmap(matrix=matrix, alpha=False)
        if pix.n != 3:
            pix = fitz.Pixmap(fitz.csRGB, pix)
        if pix.width <= 0 or pix.height <= 0:
            return QImage()
        data = bytes(pix.samples)
        image = QImage(data, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
        image.setDevicePixelRatio(RENDER_BOOST)
        self._cache[key] = image
        while len(self._cache) > _CACHE_LIMIT or (
            len(self._cache) > 1 and sum(item.sizeInBytes() for item in self._cache.values()) > _CACHE_BYTES
        ):
            self._cache.popitem(last=False)
        return image

    def _paint_highlights(self, base: QImage, rects, scale: float) -> QImage:
        if not rects:
            return base
        image = base.copy()
        # QPainter uses logical pixels when a device pixel ratio is set, which
        # would push the highlight off the words. Paint in real pixels instead.
        dpr = image.devicePixelRatio() or 1
        image.setDevicePixelRatio(1)
        painter = QPainter(image)
        fill = QColor(255, 196, 70, 120)
        pen = QPen(QColor(214, 150, 30, 220))
        pen.setWidth(max(1, int(round(dpr))))
        painter.setPen(pen)
        seen = set()
        for x0, y0, x1, y1 in rects:
            rx0 = int(round(x0 * scale * dpr))
            ry0 = int(round(y0 * scale * dpr))
            rx1 = int(round(x1 * scale * dpr))
            ry1 = int(round(y1 * scale * dpr))
            key = (rx0, ry0, rx1, ry1)
            if key in seen:
                continue
            seen.add(key)
            rect = QRect(rx0, ry0, max(1, rx1 - rx0), max(1, ry1 - ry0))
            painter.fillRect(rect, fill)
            painter.drawRect(rect)
        painter.end()
        image.setDevicePixelRatio(dpr)
        return image

    def _update_footer(self):
        has_page = bool(self.path and self.page_count)
        for button in (self.prev_btn, self.next_btn, self.zoom_in_btn, self.zoom_out_btn, self.fit_btn):
            button.setEnabled(has_page)
        if not has_page:
            self.page_label.setText("No page")
            return
        self.page_label.setText(f"{self.page + 1}  /  {self.page_count}")
        self.prev_btn.setEnabled(self.page > 0)
        self.next_btn.setEnabled(self.page < self.page_count - 1)


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br>")
    )
