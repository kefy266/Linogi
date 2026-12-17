"""KWin's per-device scroll and pointer settings, matched by sysfs ancestry."""

from pathlib import Path

from gi.repository import Gio, GLib


PREFIX = "kwin:"
BUS = "org.kde.KWin"
INTERFACE = "org.kde.KWin.InputDevice"
PROPERTIES = {
    "naturalScroll": ("Ters kaydırma", "Yönü masaüstünde tersine çevirir.", "b", None, "supportsNaturalScroll"),
    "scrollFactor": ("Kaydırma hızı (%)", "100, masaüstünün varsayılan kaydırma hızıdır.", "d", (25, 300), None),
    "pointerAcceleration": ("İşaretçi ivmesi (%)", "DPI’dan bağımsız KDE işaretçi hız ayarı.", "d",
                            (-100, 100), "supportsPointerAcceleration"),
}


def hardware_root(path):
    real = path.resolve(strict=True)
    for parent in (real, *real.parents):
        if (parent / "idVendor").is_file() and (parent / "idProduct").is_file():
            return parent
        if parent.name.startswith("0005:"):
            return parent
    return None


def find_pointer(device, entries):
    if device.kind not in ("mouse", "trackball"):
        return None
    if sum(item.kind in ("mouse", "trackball") and item.path == device.path for item, _dev in entries) != 1:
        return None
    root = hardware_root(Path(f"/sys/class/hidraw/{Path(device.path).name}/device"))
    if root is None:
        return None
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    flags = Gio.DBusProxyFlags.DO_NOT_AUTO_START
    pointers = []
    for path in Path("/sys/class/input").glob("event*/device"):
        try:
            if hardware_root(path) != root:
                continue
            # Some receiver consumer-control interfaces are also classified as pointers,
            # but only the mouse interface reports relative X and Y motion.
            relative_axes = int((path / "capabilities" / "rel").read_text().split()[-1], 16)
            if relative_axes & 0b11 != 0b11:
                continue
            proxy = Gio.DBusProxy.new_sync(
                connection, flags, None, BUS, f"/org/kde/KWin/InputDevice/{path.parent.name}", INTERFACE, None,
            )
            value = proxy.get_cached_property("pointer")
            if value is not None and value.get_boolean():
                pointers.append(proxy)
        except (FileNotFoundError, GLib.Error):
            continue
    return pointers[0] if len(pointers) == 1 else None


def read(proxy, name):
    _title, _description, signature, _limits, support = PROPERTIES[name]
    if support:
        supported = proxy.get_cached_property(support)
        if supported is None or not supported.get_boolean():
            return None
    value = proxy.get_cached_property(name)
    if value is None:
        return None
    return value.get_boolean() if signature == "b" else round(value.get_double() * 100)


def write(proxy, name, value, expected):
    _title, _description, signature, limits, _support = PROPERTIES[name]
    if read(proxy, name) != expected:
        raise RuntimeError("Masaüstü ayarı değişmiş. Sayfayı yenile ve tekrar dene.")
    if limits is not None and not limits[0] <= value <= limits[1]:
        raise ValueError("Değer KDE ayar aralığının dışında.")
    setting = GLib.Variant("b", value) if signature == "b" else GLib.Variant("d", value / 100)
    proxy.get_connection().call_sync(
        BUS, proxy.get_object_path(), "org.freedesktop.DBus.Properties", "Set",
        GLib.Variant("(ssv)", (INTERFACE, name, setting)), None, Gio.DBusCallFlags.NO_AUTO_START, 1500, None,
    )
    return value
