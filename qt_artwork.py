"""Qt rendering for the same local product catalog and POP key coordinates."""

import math
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QImageReader, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QWidget

import product_art


class Photos(QObject):
    ready = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="linogi-qt-photos")
        self.pending = set()
        self.ready.connect(lambda digest, _path: self.pending.discard(digest))

    def request(self, item):
        if item.sha256 in self.pending:
            return
        self.pending.add(item.sha256)
        task = self.pool.submit(product_art.fetch, item)

        def complete(result):
            try:
                path = str(result.result())
            except (OSError, ValueError):
                path = ""
            try:
                self.ready.emit(item.sha256, path)
            except RuntimeError:
                pass

        task.add_done_callback(complete)

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)


@lru_cache(maxsize=32)
def read_photo(path):
    reader = QImageReader(path)
    size = reader.size()
    if size.width() > 920 or size.height() > 540:
        size.scale(920, 540, Qt.AspectRatioMode.KeepAspectRatio)
        reader.setScaledSize(size)
    photo = reader.read()
    if photo.isNull() or not photo.hasAlphaChannel():
        return photo
    image = photo.convertToFormat(QImage.Format.Format_RGBA8888)
    width, height = image.width(), image.height()
    pixels = image.constBits()
    left, top, right, bottom = width, height, 0, 0
    for y in range(height):
        start = image.bytesPerLine() * y
        alpha = bytes(pixels[start + 3:start + width * 4:4])
        if alpha.strip(b"\0"):
            left = min(left, width - len(alpha.lstrip(b"\0")))
            right = max(right, len(alpha.rstrip(b"\0")))
            top = min(top, y)
            bottom = y + 1
    return image.copy(left, top, right - left, bottom - top) if left < right and top < bottom else photo


def device_icon(kind):
    return {
        "mouse": "input-mouse", "trackball": "input-mouse", "keyboard": "input-keyboard",
        "numpad": "input-keyboard", "headset": "audio-headphones", "webcam": "camera-web",
    }.get(kind, "drive-removable-media")


class DeviceArt(QWidget):
    chosen = Signal(int)

    def __init__(self, photos, device=None, height=184, keys=(), product=None):
        super().__init__()
        self.image = QImage()
        self.selected = None
        self.kind = product_art.pop_kind(device) if device else None
        self.names = dict(keys)
        self.icon = QIcon.fromTheme(device_icon(device.kind if device else product.kind.casefold()))
        self.item = product or product_art.find(device.name, device.model_ids)
        self.setMouseTracking(bool(self.names and self.kind))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(height)
        local = product_art.ASSETS / product_art.POP_FILENAMES[self.kind] if self.kind else None
        if local is not None and local.is_file():
            self.image = read_photo(str(local))
        elif self.item is not None:
            path = product_art.cached_path(self.item)
            if path.is_file():
                self.image = read_photo(str(path))
            if self.image.isNull():
                photos.ready.connect(self.photo_ready)
                photos.request(self.item)

    def photo_ready(self, digest, path):
        if self.item and self.item.sha256 == digest and path:
            self.image = read_photo(path)
            self.update()

    def image_rect(self):
        if self.image.isNull():
            return QRectF()
        width, height = self.image.width(), self.image.height()
        ratio = max(0, min((self.width() - 12) / width, (self.height() - 12) / height))
        return QRectF((self.width() - width * ratio) / 2, (self.height() - height * ratio) / 2,
                      width * ratio, height * ratio)

    def points(self, rect):
        if self.kind:
            base_w, base_h = product_art.POP_SIZES[self.kind]
            for code, (x, y) in product_art.POP_POSITIONS[self.kind].items():
                if code in self.names:
                    yield code, rect.left() + rect.width() * x / base_w, rect.top() + rect.height() * y / base_h

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = self.image_rect()
        if rect.isEmpty():
            size = min(54, self.height(), self.width())
            self.icon.paint(painter, (self.width() - size) // 2, (self.height() - size) // 2, size, size)
            return
        shade = QRadialGradient(rect.center().x(), rect.bottom() - 5, max(rect.width(), rect.height()) / 2)
        shade.setColorAt(0, QColor(25, 20, 35, 85))
        shade.setColorAt(1, QColor(25, 20, 35, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shade)
        painter.drawEllipse(QRectF(rect.x() - 4, rect.bottom() - 32, rect.width() + 14, 45))
        painter.drawImage(rect, self.image)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        radius = max(3, rect.height() * 0.045)
        for code, x, y in self.points(rect):
            painter.setPen(QPen(QColor("#7948f4") if code == self.selected else QColor("white"), 2))
            painter.drawEllipse(QRectF(x - radius, y - radius, radius * 2, radius * 2))

    def hit(self, position):
        rect = self.image_rect()
        if rect.isEmpty():
            return None
        radius = max(6, rect.height() * 0.062)
        closest = None
        for code, x, y in self.points(rect):
            distance = math.hypot(position.x() - x, position.y() - y)
            if distance < radius:
                closest, radius = code, distance
        return closest

    def mouseMoveEvent(self, event):
        code = self.hit(event.position())
        self.setToolTip(self.names.get(code, ""))
        self.setCursor(Qt.CursorShape.PointingHandCursor if code is not None else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, event):
        code = self.hit(event.position())
        if event.button() == Qt.MouseButton.LeftButton and code is not None:
            self.selected = code
            self.update()
            self.chosen.emit(code)
        else:
            super().mouseReleaseEvent(event)
