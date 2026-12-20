"""Per-device shortcut storage and temporary HID++ button diversion."""

import json
import logging
import os
import re
import struct
import tempfile
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread

from evdev import UInput, ecodes
from gi.repository import Gio, GLib

import backend
from native_devices import FEATURE_KEYS


LOG = logging.getLogger(__name__)
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "logi-kontrol" / "shortcuts.json"
RING_CONFIG = CONFIG.with_name("ring.json")
RING_APPS_CONFIG = CONFIG.with_name("ring-apps.json")
DEFAULT_RING = ("Ctrl+C", "Ctrl+V", "PrintScreen", "Mute", "PlayPause", "PrevTrack", "NextTrack", "Alt+Tab")
KEY_NAMES = {
    "CTRL": "LEFTCTRL", "SHIFT": "LEFTSHIFT", "ALT": "LEFTALT", "META": "LEFTMETA",
    "WIN": "LEFTMETA", "SUPER": "LEFTMETA", "ESC": "ESC", "RETURN": "ENTER",
    "VOLUMEUP": "VOLUMEUP", "VOLUMEDOWN": "VOLUMEDOWN", "MUTE": "MUTE",
    "PLAYPAUSE": "PLAYPAUSE", "NEXTTRACK": "NEXTSONG", "PREVTRACK": "PREVIOUSSONG",
    "PRINTSCREEN": "SYSRQ", "BRIGHTNESSUP": "BRIGHTNESSUP", "BRIGHTNESSDOWN": "BRIGHTNESSDOWN",
}
MOUSE_BUTTONS = {
    "left": ecodes.BTN_LEFT, "right": ecodes.BTN_RIGHT, "middle": ecodes.BTN_MIDDLE,
    "back": ecodes.BTN_SIDE, "forward": ecodes.BTN_EXTRA,
}
PRESETS = {
    "Kopyala": "Ctrl+C", "Kes": "Ctrl+X", "Yapıştır": "Ctrl+V",
    "Geri al": "Ctrl+Z", "Yinele": "Ctrl+Shift+Z", "Tümünü seç": "Ctrl+A",
    "Ara": "Ctrl+F", "Pencere değiştir": "Alt+Tab", "Pencereyi kapat": "Alt+F4",
    "Ekran görüntüsü": "PrintScreen", "Oturumu kilitle (KDE)": "Meta+L",
    "Oynat / duraklat": "PlayPause", "Önceki parça": "PrevTrack", "Sonraki parça": "NextTrack",
    "Sesi kapat / aç": "Mute", "Sesi artır": "VolumeUp", "Sesi azalt": "VolumeDown",
    "Parlaklığı artır": "BrightnessUp", "Parlaklığı azalt": "BrightnessDown",
    "Orta tıklama": "mouse:middle", "Sağ tıklama": "mouse:right",
    "Fare geri": "mouse:back", "Fare ileri": "mouse:forward",
    "Yukarı kaydır": "scroll:up", "Aşağı kaydır": "scroll:down", "Eylem halkasını aç": "ring",
    "Devre dışı bırak": "disabled",
}
ACTION_LABELS = {value: name for name, value in PRESETS.items()}


@dataclass(frozen=True)
class Action:
    kind: str
    value: tuple | int | str | None


def desktop_app(app_id):
    if re.fullmatch(r"[\w.-]+\.desktop", app_id):
        try:
            return Gio.DesktopAppInfo.new(app_id)
        except TypeError:
            return None
    return None


def parse_action(text):
    text = text.strip()
    if len(text) > 250:
        raise ValueError("Kısayol çok uzun.")
    parts = text.split(";")
    if len(parts) > 12:
        raise ValueError("Bir kısayolda en fazla 12 adım kullanılabilir.")
    actions = tuple(parse_step(part.strip()) for part in parts)
    if sum(action.value for action in actions if action.kind == "wait") > 2000:
        raise ValueError("Bir kısayolun toplam bekleme süresi en fazla 2000 ms olabilir.")
    return actions[0] if len(actions) == 1 else Action("sequence", actions)


def parse_step(text):
    if text == "ring":
        return Action("ring", None)
    if text == "disabled":
        return Action("disabled", None)
    if re.fullmatch(r"wait:\d{1,4}", text):
        return Action("wait", int(text[5:]))
    if text.startswith("app:"):
        app_id = text[4:]
        if desktop_app(app_id) is None:
            raise ValueError("Uygulama bulunamadı. Listeden kurulu bir uygulama seç.")
        return Action("app", app_id)
    if text.startswith("mouse:") and text[6:] in MOUSE_BUTTONS:
        return Action("mouse", MOUSE_BUTTONS[text[6:]])
    if text in ("scroll:up", "scroll:down"):
        return Action("scroll", 1 if text.endswith(":up") else -1)

    codes = []
    for part in text.split("+"):
        name = part.strip().upper()
        code = ecodes.ecodes.get(f"KEY_{KEY_NAMES.get(name, name)}")
        if not isinstance(code, int) or code <= 0:
            raise ValueError(f"Tuş tanınmadı: {part.strip() or 'boş'}. Örnek: Ctrl+Shift+S")
        codes.append(code)
    if len(codes) > 6 or len(codes) != len(set(codes)):
        raise ValueError("Her adım en fazla altı farklı tuştan oluşabilir.")
    return Action("keys", tuple(codes))


def key_codes(action):
    if action.kind == "keys":
        yield from action.value
    elif action.kind == "sequence":
        for step in action.value:
            yield from key_codes(step)


def load():
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    def invalid():
        return ValueError(f"Kısayol dosyası geçersiz: {CONFIG}")

    if not isinstance(data, dict):
        raise invalid()
    for values in data.values():
        if not isinstance(values, dict):
            raise invalid()
        for key, value in values.items():
            if not key.isdecimal():
                raise invalid()
            if isinstance(value, str):
                values[key] = {"": value}
            elif not isinstance(value, dict) or any(not isinstance(action, str) for action in value.values()):
                raise invalid()
    return data


def for_application(bindings, app_id):
    effective = {}
    for identity, values in bindings.items():
        keys = {}
        for key, profiles in values.items():
            action = profiles.get(app_id, profiles.get(""))
            if action:
                keys[key] = action
        if keys:
            effective[identity] = keys
    return effective


def save(bindings):
    save_json(CONFIG, bindings)


def load_ring():
    try:
        slots = json.loads(RING_CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return DEFAULT_RING
    if not isinstance(slots, list) or len(slots) != len(DEFAULT_RING) or not all(isinstance(slot, str) for slot in slots):
        raise ValueError("Eylem halkası dosyası geçersiz.")
    return tuple(slots)


def load_ring_apps():
    try:
        apps = json.loads(RING_APPS_CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    if not isinstance(apps, list) or any(not isinstance(app, str) or not re.fullmatch(r"[\w.-]+\.desktop", app)
                                         for app in apps):
        raise ValueError("Action Ring uygulama listesi geçersiz.")
    return tuple(dict.fromkeys(apps))


def save_json(destination, data):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=destination.parent, delete=False, encoding="utf-8") as output:
        path = Path(output.name)
        try:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
            path.replace(destination)
        finally:
            path.unlink(missing_ok=True)


def emit_keys(output, codes):
    pressed = []
    try:
        for code in codes:
            output.write(ecodes.EV_KEY, code, 1)
            pressed.append(code)
        output.syn()
        time.sleep(0.025)
    finally:
        for code in reversed(pressed):
            output.write(ecodes.EV_KEY, code, 0)
        output.syn()


def execute(action, keyboard, pointer, show_ring=lambda: None):
    if action.kind == "keys":
        emit_keys(keyboard, action.value)
    elif action.kind == "sequence":
        for step in action.value:
            execute(step, keyboard, pointer, show_ring)
            time.sleep(0.075)
    elif action.kind == "wait":
        time.sleep(action.value / 1000)
    elif action.kind == "mouse":
        emit_keys(pointer, (action.value,))
    elif action.kind == "scroll":
        pointer.write(ecodes.EV_REL, ecodes.REL_WHEEL, action.value)
        pointer.syn()
    elif action.kind == "app":
        app = desktop_app(action.value)
        if app is not None:
            app.launch([], None)
    elif action.kind == "ring":
        show_ring()


def virtual_devices(stack, actions=(), *, extra_keys=()):
    codes = {code for code in ecodes.keys if 0 < code < ecodes.BTN_MISC}
    codes.update(code for action in actions for code in key_codes(action))
    codes.update(extra_keys)
    keyboard = stack.enter_context(UInput({ecodes.EV_KEY: sorted(codes)}, name="Linogi Klavye"))
    pointer = stack.enter_context(UInput({
        ecodes.EV_KEY: list(set(MOUSE_BUTTONS.values())),
        ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y, ecodes.REL_WHEEL],
    }, name="Linogi Fare"))
    return keyboard, pointer


class ActionRunner:
    """Keep the ring's virtual input devices ready between actions."""

    def __init__(self, show_ring):
        self.show_ring = show_ring
        self.devices = None

    def prepare(self):
        if self.devices is not None:
            return
        codes = {code for name, code in ecodes.ecodes.items() if name.startswith("KEY_") and 0 < code < ecodes.KEY_MAX}
        with ExitStack() as stack:
            self.keyboard, self.pointer = virtual_devices(stack, extra_keys=codes)
            self.devices = stack.pop_all()
        self.ready_at = time.monotonic() + 0.35

    def run(self, text):
        action = parse_action(text)
        if action.kind in ("app", "ring", "disabled", "wait"):
            execute(action, None, None, self.show_ring)
            return
        self.prepare()
        remaining = self.ready_at - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        try:
            execute(action, self.keyboard, self.pointer, self.show_ring)
        except OSError:
            self.close()
            raise

    def close(self):
        if self.devices is not None:
            self.devices.close()
            self.devices = None


class ShortcutService:
    def __init__(self, report, show_ring=lambda: None):
        self.report = report
        self.show_ring = show_ring
        self.bindings = {}
        self.changed = Event()
        self.stopped = Event()
        self.thread = Thread(target=self.run, daemon=True, name="logi-shortcuts")
        self.thread.start()

    def replace(self, bindings):
        if self.bindings != bindings:
            self.bindings = bindings
            self.changed.set()

    def close(self):
        self.stopped.set()
        self.changed.set()
        self.thread.join(timeout=5)

    def run(self):
        while not self.stopped.is_set():
            self.changed.clear()
            bindings = self.bindings
            if not bindings:
                self.report("Atanan kısayollar uygulama açıkken çalışır.")
                self.changed.wait()
                continue
            try:
                self.listen(bindings)
            except Exception as error:
                LOG.warning("Kısayollar etkinleştirilemedi", exc_info=True)
                self.report(f"Kısayollar beklemede: {error}")
            if not self.changed.is_set():
                self.changed.wait(5)

    def listen(self, bindings):
        actions = {
            identity: {int(key): parse_action(text) for key, text in values.items()}
            for identity, values in bindings.items()
        }
        with backend.connections() as entries, ExitStack() as active:
            targets = [(item, dev) for item, dev in entries if item.online and item.identity in actions]
            if not targets:
                self.report("Kısayollar beklemede · Cihaz şu anda bağlı değil.")
                return
            keyboard, pointer = virtual_devices(active, (action for group in actions.values() for action in group.values()))
            handles = {}
            active_actions = {}
            count = 0
            for item, dev in targets:
                if self.changed.is_set():
                    return
                setting, supported = backend.shortcut_keys(dev)
                native = getattr(dev, "native", False)
                if not native and setting is None:
                    continue
                current = {} if native else (setting.read(cached=False) or {})
                assigned = {}
                for key, action in actions[item.identity].items():
                    if key not in supported:
                        continue
                    if native:
                        key_info = dev.keys[key]
                        mapping = key_info.mapping()
                        diverted = bool(mapping[0] & 1) if mapping is not None else None
                    else:
                        key_info = dev.keys[dev.keys.index(key)]
                        diverted = current.get(key)
                    if diverted is None:
                        continue
                    if not diverted:
                        active.callback(self.restore, key_info, item.path)
                        key_info.set_diverted(True)
                    assigned[key] = action
                if assigned:
                    endpoint = dev.receiver if dev.receiver is not None else dev
                    handles[item.path] = (endpoint.low_level, endpoint.handle)
                    slot = None if dev.receiver is None else item.slot
                    index = dev.feature(FEATURE_KEYS) if native else dev.features[FEATURE_KEYS]
                    active_actions[item.path, slot] = (index, assigned)
                    count += len(assigned)

            total = sum(map(len, bindings.values()))
            self.report(f"{count}/{total} kısayol etkin · Linogi açık kaldığı sürece çalışır.")
            if not handles:
                return
            pressed = {}
            retry = time.monotonic() + 5 if count < total else float("inf")
            while not self.changed.is_set() and time.monotonic() < retry:
                for path, (driver, handle) in handles.items():
                    packet = driver.read(handle, timeout=0.08)
                    if not packet:
                        continue
                    report, slot, data = packet
                    if len(data) < 2:
                        continue
                    feature, address = data[:2]
                    if report != 0x20 and feature == 0x41 and (path, slot) in active_actions:
                        return  # Reapply temporary diversion after a wireless device reconnects.
                    if report != 0x11 or address or len(data) < 10:
                        continue
                    source = path, slot
                    target = active_actions.get(source) or active_actions.get((path, None))
                    if target is None or feature != target[0]:
                        continue
                    down = set(struct.unpack_from("!4H", data, 2)) - {0}
                    for key in sorted(down - pressed.get(source, set())):
                        action = target[1].get(key)
                        if action is not None:
                            try:
                                execute(action, keyboard, pointer, self.show_ring)
                            except (OSError, GLib.Error):
                                LOG.exception("Kısayol çalıştırılamadı")
                    pressed[source] = down

    @staticmethod
    def restore(key, path):
        if os.path.exists(path):
            try:
                key.set_diverted(False)
            except Exception:
                LOG.warning("Tuş varsayılana döndürülemedi", exc_info=True)
