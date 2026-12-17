"""Scalable product photos, with click targets on the supported POP controls."""

import math
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import cairo
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

import product_art


ASSETS = Path(__file__).with_name("assets")
KEYBOARD_TOP = (110, 212, 259, 264, 266, 321, 231, 232, 233, 199, 200)
KEYBOARD_SIDE = (419, 420, 421, 422)
POSITIONS = {
    "keyboard": {
        **{code: (212 + index * 42, 54) for index, code in enumerate(KEYBOARD_TOP)},
        **{code: (674, 92 + index * 42) for index, code in enumerate(KEYBOARD_SIDE)},
    },
    "mouse": {82: (67, 58), 264: (67, 98)},
}
FILENAMES = {"keyboard": "pop-icon-keys.png", "mouse": "pop-mouse.png"}
REFERENCE_SIZES = {"keyboard": (718, 304), "mouse": (135, 234)}
DOWNLOADS = ThreadPoolExecutor(max_workers=3, thread_name_prefix="linogi-art")
PENDING = {}


@lru_cache(maxsize=2)
def picture(kind):
    return GdkPixbuf.Pixbuf.new_from_file(str(ASSETS / FILENAMES[kind]))


@lru_cache(maxsize=24)
def cropped_photo(path):
    image = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), 820, 420, True)
    if not image.get_has_alpha():
        return image
    width, height = image.get_width(), image.get_height()
    stride = image.get_rowstride()
    pixels = image.get_pixels()
    left, right, top, bottom = width, 0, height, 0
    for y in range(height):
        start = y * stride
        alpha = pixels[start + 3 : start + width * 4 : 4]
        if not alpha.strip(b"\0"):
            continue
        left = min(left, width - len(alpha.lstrip(b"\0")))
        right = max(right, len(alpha.rstrip(b"\0")))
        top = min(top, y)
        bottom = y + 1
    if left < right and top < bottom:
        return image.new_subpixbuf(left, top, right - left, bottom - top)
    return image


def photo_transform(image, width, height):
    image_width, image_height = image.get_width(), image.get_height()
    scale = max(0, min((width - 12) / image_width, (height - 12) / image_height))
    return scale, (width - image_width * scale) / 2, (height - image_height * scale) / 2


class CatalogArtwork(Gtk.Overlay):
    def __init__(self, product, icon, height):
        super().__init__(hexpand=True)
        self.image = None
        self.points = {}
        self.canvas = Gtk.DrawingArea(content_width=66, content_height=height)
        self.canvas.set_draw_func(self.paint)
        self.set_child(self.canvas)
        self.placeholder = Gtk.Image(icon_name=icon, pixel_size=50, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.add_overlay(self.placeholder)
        if product is not None:
            self.load(product)

    def add_hotspots(self, kind, keys, activate):
        width, height = REFERENCE_SIZES[kind]
        self.points = {code: (x / width, y / height) for code, (x, y) in POSITIONS[kind].items() if code in keys}
        if not self.points or activate is None:
            return
        gesture = Gtk.GestureClick(button=1)

        def clicked(_gesture, _count, x, y):
            if self.image is None:
                return
            scale, left, top = photo_transform(self.image, self.canvas.get_width(), self.canvas.get_height())
            if not scale:
                return
            px = (x - left) / (scale * self.image.get_width())
            py = (y - top) / (scale * self.image.get_height())
            code, (cx, cy) = min(self.points.items(), key=lambda point: math.hypot(
                (px - point[1][0]) * width, (py - point[1][1]) * height))
            if math.hypot((px - cx) * width, (py - cy) * height) < (13 if kind == "mouse" else 20):
                activate(code)

        gesture.connect("released", clicked)
        self.canvas.add_controller(gesture)

    def set_content_height(self, height):
        self.canvas.set_content_height(height)
        self.placeholder.set_pixel_size(min(64, max(32, height // 2)))

    def load(self, product):
        digest = product.sha256
        if digest in PENDING:
            PENDING[digest].append(self.set_image)
            return
        path = product_art.cached_path(product)
        if path.is_file() and self.set_image(path):
            return
        PENDING[digest] = [self.set_image]
        job = DOWNLOADS.submit(product_art.fetch, product)

        def finished(result):
            try:
                path = result.result()
            except (OSError, ValueError):
                path = None
            GLib.idle_add(self.finish_load, digest, path)

        job.add_done_callback(finished)

    @staticmethod
    def finish_load(digest, path):
        callbacks = PENDING.pop(digest, [])
        if path is not None:
            for callback in callbacks:
                callback(path)
        return GLib.SOURCE_REMOVE

    def set_image(self, path):
        try:
            self.image = cropped_photo(path)
        except GLib.Error:
            return False
        self.placeholder.set_visible(False)
        self.canvas.queue_draw()
        return True

    def paint(self, _area, cr, width, height):
        if self.image is None:
            return
        scale, x, y = photo_transform(self.image, width, height)
        if scale:
            cr.translate(x, y)
            cr.scale(scale, scale)
            Gdk.cairo_set_source_pixbuf(cr, self.image, 0, 0)
            cr.paint()
            radius = self.image.get_height() * 0.045
            cr.set_source_rgba(1, 1, 1, 0.95)
            cr.set_line_width(max(1.5, radius * 0.18))
            for x, y in self.points.values():
                cr.arc(x * self.image.get_width(), y * self.image.get_height(), radius, 0, math.tau)
                cr.stroke()


class Artwork(Gtk.DrawingArea):
    def __init__(self, kind, height, keys=None, activate=None):
        self.kind = kind
        self.image = picture(kind)
        self.keys = keys or {}
        self.activate = activate
        self.targets = {code: position for code, position in POSITIONS[kind].items() if code in self.keys}
        super().__init__(content_width=66, content_height=height, hexpand=True)
        self.set_draw_func(self.paint)
        if activate:
            click = Gtk.GestureClick(button=1)
            click.connect("released", self.click)
            self.add_controller(click)
            motion = Gtk.EventControllerMotion()
            motion.connect("motion", self.hover)
            motion.connect("leave", lambda _controller: self.set_cursor(None))
            self.add_controller(motion)

    def transform(self, width, height):
        return photo_transform(self.image, width, height)

    def paint(self, _area, cr, width, height):
        scale, x, y = self.transform(width, height)
        if not scale:
            return
        image_width, image_height = self.image.get_width(), self.image.get_height()
        cr.translate(x, y)
        cr.scale(scale, scale)
        cr.save()
        cr.translate(image_width * 0.57, image_height * 0.83)
        cr.scale(image_width * 0.65, image_height * 0.27)
        shade = cairo.RadialGradient(0, 0, 0, 0, 0, 1)
        shade.add_color_stop_rgba(0, 0, 0, 0, 0.32)
        shade.add_color_stop_rgba(1, 0, 0, 0, 0)
        cr.set_source(shade)
        cr.paint()
        cr.restore()
        Gdk.cairo_set_source_pixbuf(cr, self.image, 0, 0)
        cr.paint()
        for cx, cy in self.targets.values():
            cr.set_source_rgba(1, 1, 1, 0.96)
            cr.set_line_width(2.4 if self.kind == "mouse" else 3)
            cr.arc(cx, cy, 8 if self.kind == "mouse" else 16, 0, math.tau)
            cr.stroke()

    def target(self, x, y):
        scale, left, top = self.transform(self.get_width(), self.get_height())
        if not scale or not self.targets:
            return None
        x, y = (x - left) / scale, (y - top) / scale
        code, (cx, cy) = min(self.targets.items(), key=lambda item: math.hypot(x - item[1][0], y - item[1][1]))
        radius = 13 if self.kind == "mouse" else 20
        return code if math.hypot(x - cx, y - cy) < radius else None

    def hover(self, _controller, x, y):
        code = self.target(x, y)
        self.set_cursor_from_name("pointer" if code is not None else "default")
        self.set_tooltip_text(self.keys.get(code))

    def click(self, _controller, _count, x, y):
        code = self.target(x, y)
        if code is not None:
            self.activate(code)
