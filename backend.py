"""Read device capabilities and change settings through Solaar's HID++ driver."""

import logging
import os
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import native_devices
from hidpp_transport import NATIVE_RECEIVERS, NativeTransport


LOG = logging.getLogger(__name__)
PRIMARY_BUTTONS = {0x50, 0x51}
SETTINGS = {
    "dpi": ("İşaretçi ve kaydırma", "İşaretçi hassasiyeti", "DPI"),
    "dpi-old": ("İşaretçi ve kaydırma", "İşaretçi hassasiyeti", "DPI"),
    "dpi_extended": ("İşaretçi ve kaydırma", "İşaretçi hassasiyeti", ""),
    "pointer_speed": ("İşaretçi ve kaydırma", "İşaretçi hızı", ""),
    "hires-smooth-invert": ("İşaretçi ve kaydırma", "Ters kaydırma", ""),
    "hires-smooth-resolution": ("İşaretçi ve kaydırma", "Yüksek çözünürlüklü kaydırma", ""),
    "hi-res-scroll": ("İşaretçi ve kaydırma", "Yüksek çözünürlüklü kaydırma", ""),
    "smooth-scroll": ("İşaretçi ve kaydırma", "Akıcı kaydırma", ""),
    "side-scroll": ("İşaretçi ve kaydırma", "Yatay kaydırma", ""),
    "scroll-ratchet": ("İşaretçi ve kaydırma", "Tekerlek modu", ""),
    "smart-shift": ("İşaretçi ve kaydırma", "SmartShift hassasiyeti", ""),
    "reprogrammable-keys": ("Tuşlar ve düğmeler", "", ""),
    "persistent-remappable-keys": ("Tuşlar ve düğmeler", "", ""),
    "fn-swap": ("Klavye", "F1–F12 tuşlarını varsayılan yap", ""),
    "backlight": ("Klavye", "Arka aydınlatma", ""),
    "backlight-qualitative": ("Klavye", "Arka aydınlatma", ""),
    "backlight_level": ("Klavye", "Aydınlatma seviyesi", ""),
}
APPROXIMATE_LEVELS = {
    "EMPTY": "Boş", "CRITICAL": "Kritik", "LOW": "Düşük", "GOOD": "İyi", "FULL": "Dolu",
}


@dataclass(frozen=True)
class Device:
    path: str
    slot: int
    identity: str
    name: str
    kind: str
    transport: str
    online: bool
    battery: str | None = None
    model_ids: tuple[str, ...] = ()
    managed: bool = True


@dataclass(frozen=True)
class Control:
    name: str
    group: str
    title: str
    description: str
    value: int | bool
    key: int | None = None
    options: tuple[tuple[int, str], ...] = ()
    limits: tuple[int, int] | None = None
    step: int = 1


@dataclass(frozen=True)
class Details:
    battery: str
    controls: tuple[Control, ...]
    unreadable: int
    shortcut_keys: tuple[tuple[int, str], ...] = ()
    host_slots: tuple[tuple[int, bool, bool | None], ...] = ()
    shortcut_defaults: tuple[tuple[int, str], ...] = ()


@contextmanager
def connections(path=None, selected_slot=None):
    with ExitStack() as opened:
        native, complete, blocked = native_devices.discover(path, selected_slot, opened)
        entries = [
            (Device(endpoint.path, dev.number, dev.id, dev.name, dev.kind, transport, dev.online), dev)
            for endpoint, dev, transport in native
        ]
        occupied = {(item.path, item.slot) for item, _dev in entries}
        if path not in complete:
            add_compatibility_devices(path, selected_slot, opened, entries, occupied, complete, blocked)
        if not entries and blocked:
            raise PermissionError("Logitech aygıtlarına erişim izni yok. Udev kurallarını yükleyip alıcıyı yeniden tak.")
        yield entries


def add_compatibility_devices(path, selected_slot, opened, entries, occupied, complete, blocked):
    try:
        from logitech_receiver import base, device, receiver
    except ModuleNotFoundError as error:
        LOG.debug("İsteğe bağlı Solaar uyumluluğu kullanılamıyor: %s", error)
        return
    for info in base.receivers_and_devices():
        if info.path in complete or (path is not None and info.path != path):
            continue
        if not os.access(info.path, os.R_OK | os.W_OK):
            blocked.append(info.path)
            continue
        try:
            driver = NativeTransport(base) if str(info.product_id).casefold() in NATIVE_RECEIVERS else base
            endpoint = (device.create_device(driver, info) if info.isDevice
                        else receiver.create_receiver(driver, info))
            if endpoint is None:
                continue
            opened.callback(endpoint.close)
            transport = ("Bluetooth" if info.bus_id == 5 else "USB") if info.isDevice else endpoint.name
            devices = (endpoint,) if info.isDevice else endpoint
            for dev in devices:
                if (info.path, dev.number) in occupied:
                    continue
                selected = selected_slot is None or dev.number == selected_slot
                online = selected and bool(dev.online if info.isDevice else dev.ping())
                identity = (dev.id or "") if selected else ""
                item = Device(info.path, dev.number, identity, dev.name, str(dev.kind), transport, online)
                entries.append((item, dev))
        except OSError:
            LOG.exception("Cihaz açılamadı: %s", info.path)
            if not os.path.exists(info.path):
                continue
            raise


def scan(on_detect=None):
    with connections() as entries:
        devices = []
        for item, dev in entries:
            values = dict.fromkeys((dev.wpid, *((dev.tid_map or {}).values() if item.online else ())))
            ids = tuple(f"{value:04x}" if isinstance(value, int) else str(value) for value in values if value)
            devices.append(replace(item, model_ids=ids))
        usb = usb_devices(devices)
        if on_detect is not None:
            on_detect(devices + usb)
        for index, (item, dev) in enumerate(entries):
            if item.online:
                try:
                    devices[index] = replace(devices[index], battery=battery_text(dev))
                except Exception:
                    LOG.debug("Pil bilgisi okunamadı: %s", item.name, exc_info=True)
        return devices + usb


def read_sysfs(path):
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def usb_devices(managed):
    """List ordinary Logitech USB peripherals without claiming HID++ controls for them."""
    managed_paths = [
        Path("/sys/class/hidraw", Path(item.path).name, "device").resolve()
        for item in managed
    ]
    devices = []
    for path in sorted(Path("/sys/bus/usb/devices").iterdir()):
        if read_sysfs(path / "idVendor") != "046d":
            continue
        name = read_sysfs(path / "product")
        product = read_sysfs(path / "idProduct")
        if not name or not product or "receiver" in name.casefold():
            continue
        root = path.resolve()
        if any(root in hid.parents for hid in managed_paths):
            continue
        interfaces = {read_sysfs(child / "bInterfaceClass") for child in path.glob(f"{path.name}:*")}
        kind = "webcam" if "0e" in interfaces else "headset" if "01" in interfaces else "usb"
        if "09" in interfaces:
            continue
        devices.append(Device(str(root), 0, "", name, kind, "USB", True, model_ids=(product,), managed=False))
    return devices


def matching_device(entries, selected):
    for item, dev in entries:
        if (item.slot, item.identity) == (selected.slot, selected.identity) and item.online:
            return dev
    raise RuntimeError("Cihaz çevrimdışı veya bağlantısı değişti. Alıcıyı ve pili kontrol edip listeyi yenile.")


def battery_text(dev):
    if getattr(dev, "native", False):
        return dev.battery_label()
    battery = dev.battery()
    if battery is None or battery.level is None:
        return "Pil bilgisi yok"
    level = APPROXIMATE_LEVELS.get(getattr(battery.level, "name", ""), f"%{battery.level}")
    charging = battery.charging() and getattr(battery.status, "name", None) != "FULL"
    return f"{level} · Şarj oluyor" if charging else level


def describe(setting, value):
    from logitech_receiver.settings import Kind

    group, title, unit = SETTINGS[setting.name]
    description = setting.description.replace("\n", " ")

    def options(values):
        return tuple((int(choice), f"{choice} {unit}".strip()) for choice in values)

    if setting.kind == Kind.MAP_CHOICE:
        for key, choices in setting.choices.items():
            if int(key) in PRIMARY_BUTTONS:
                continue
            current = value.get(int(key))
            if current is not None:
                yield Control(setting.name, group, str(key), title or setting.label, int(current),
                              key=int(key), options=options(choices))
    elif setting.kind == Kind.CHOICE:
        yield Control(setting.name, group, title, description, int(value), options=options(setting.choices))
    elif setting.kind == Kind.RANGE:
        yield Control(setting.name, group, title, description, int(value), limits=setting.range)
    elif setting.kind == Kind.TOGGLE:
        yield Control(setting.name, group, title, description, bool(value))


def get_setting(dev, name):
    from logitech_receiver.settings_templates import check_feature_setting

    setting = check_feature_setting(dev, name)
    if setting is None and dev.descriptor and dev.descriptor.settings:
        template = next((item for item in dev.descriptor.settings if item.register and item.name == name), None)
        if template is not None:
            setting = template.build(dev)
    return setting


def details(selected):
    if not selected.managed:
        if not Path(selected.path).exists():
            raise RuntimeError("USB bağlantısı kesildi. Cihaz listesini yenile.")
        if selected.kind == "webcam":
            import camera

            _node, values = camera.controls(selected)
            return Details("USB ile bağlı", values, 0)
        return Details("USB ile bağlı", (), 0)

    with connections(selected.path, selected.slot) as entries:
        dev = matching_device(entries, selected)
        if getattr(dev, "native", False):
            controls = list(dev.controls(Control))
            controls.extend(desktop_controls(selected, entries, controls))
            keys = dev.shortcut_keys()
            defaults = tuple((code, dev.keys[code].default_task) for code in keys)
            return Details(selected.battery or battery_text(dev), tuple(controls), 0, tuple(keys.items()),
                           dev.hosts(), defaults)

        from logitech_receiver.exceptions import FeatureCallError

        controls = []
        unreadable = 0
        for name in SETTINGS:
            try:
                setting = get_setting(dev, name)
                if setting is None:
                    continue
                value = setting.read(cached=False)
                if value is None:
                    unreadable += 1
                else:
                    controls.extend(describe(setting, value))
            except (OSError, ValueError, IndexError, KeyError, AssertionError, FeatureCallError):
                LOG.exception("Ayar okunamadı: %s", name)
                unreadable += 1
        try:
            battery = selected.battery or battery_text(dev)
        except (OSError, ValueError, IndexError, KeyError, AssertionError, FeatureCallError):
            LOG.exception("Pil bilgisi okunamadı")
            battery = "Pil bilgisi okunamadı"
        _setting, keys = shortcut_keys(dev)
        defaults = tuple((code, str(dev.keys[dev.keys.index(code)].default_task)) for code in keys)
        controls.extend(desktop_controls(selected, entries, controls))
        try:
            hosts = read_hosts(dev)
        except (OSError, FeatureCallError):
            LOG.exception("Easy-Switch kanalları okunamadı")
            hosts = ()
        return Details(battery, tuple(controls), unreadable, tuple(keys.items()), hosts, defaults)


def desktop_controls(selected, entries, existing):
    from gi.repository import GLib

    import desktop_input

    try:
        pointer = desktop_input.find_pointer(selected, entries)
    except (OSError, GLib.Error):
        return
    if pointer is None:
        return
    for name, (title, description, _type, limits, _support) in desktop_input.PROPERTIES.items():
        if name == "naturalScroll" and any(control.name == "hires-smooth-invert" for control in existing):
            continue
        value = desktop_input.read(pointer, name)
        if value is not None:
            yield Control(desktop_input.PREFIX + name, "İşaretçi ve kaydırma", title, description, value, limits=limits)


def read_hosts(dev):
    from logitech_receiver.hidpp20_constants import SupportedFeature

    if not dev.features or SupportedFeature.CHANGE_HOST not in dev.features:
        return ()
    state = dev.feature_request(SupportedFeature.CHANGE_HOST, 0)
    if not state or len(state) < 2:
        return ()
    count, connected = state[:2]
    info = dev.feature_request(SupportedFeature.HOSTS_INFO, 0) if SupportedFeature.HOSTS_INFO in dev.features else None
    slots = []
    for index in range(min(count, 8)):
        status = dev.feature_request(SupportedFeature.HOSTS_INFO, 0x10, index) if info else None
        paired = bool(status[1]) if status and len(status) > 1 else None
        slots.append((index + 1, index == connected, paired))
    return tuple(slots)


def shortcut_keys(dev):
    if getattr(dev, "native", False):
        return None, dev.shortcut_keys()
    setting = get_setting(dev, "divert-keys")
    if setting is None:
        return None, {}
    return setting, {int(key): str(key) for key in setting.choices if int(key) not in PRIMARY_BUTTONS}


def write(selected, control, value):
    if selected.kind == "webcam" and control.name.startswith("v4l2:"):
        import camera

        return camera.write(selected, control, value)
    with connections(selected.path, selected.slot) as entries:
        dev = matching_device(entries, selected)
        if not selected.identity:
            raise RuntimeError("Cihaz kimliği doğrulanamadı.")
        if control.name.startswith("kwin:"):
            import desktop_input

            pointer = desktop_input.find_pointer(selected, entries)
            if pointer is None:
                raise RuntimeError("Masaüstü artık bu cihazı görmüyor.")
            return desktop_input.write(pointer, control.name.removeprefix(desktop_input.PREFIX), value, control.value)
        if getattr(dev, "native", False):
            current = next((item for item in dev.controls(Control)
                            if (item.name, item.key) == (control.name, control.key)), None)
            validate_change(current, control, value)
            return dev.write(current, value)
        setting = get_setting(dev, control.name)
        if setting is None:
            raise RuntimeError("Bu ayar şu anda cihazda kullanılamıyor.")
        existing = setting.read(cached=False)
        if existing is None:
            raise RuntimeError("Mevcut ayar okunamadı.")
        current = next((item for item in describe(setting, existing) if item.key == control.key), None)
        validate_change(current, control, value)
        if current.key is None:
            result = setting.write(value, save=False)
        else:
            result = setting.write_key_value(current.key, value, save=False)
        if result is None:
            raise RuntimeError("Cihaz değişikliği onaylamadı.")
        if setting.persist and dev.persister is not None:
            dev.persister[setting.name] = setting.read()
        return result


def validate_change(current, previous, value):
    if current is None or current.value != previous.value:
        raise RuntimeError("Ayar değişmiş. Sayfayı yenile ve tekrar dene.")
    if current.options and value not in {option for option, _label in current.options}:
        raise ValueError("Seçilen değer bu cihazda desteklenmiyor.")
    if current.limits and not current.limits[0] <= value <= current.limits[1]:
        raise ValueError("Değer cihazın desteklediği aralıkta değil.")
    if isinstance(current.value, bool) and not isinstance(value, bool):
        raise ValueError("Açık veya kapalı bir değer gerekli.")
