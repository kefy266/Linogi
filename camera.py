"""Linux UVC camera controls, queried and written through v4l2-ctl."""

import os
import re
import shutil
import subprocess
from pathlib import Path


PREFIX = "v4l2:"
LINE = re.compile(r"^\s*(\w+)\s+0x[0-9a-f]+ \((int|bool|(?:int)?menu)\)\s*:\s*(.*)$", re.MULTILINE)
CHOICE = re.compile(r"^\s+(\d+):\s*(.+)$", re.MULTILINE)
FIELDS = re.compile(r"\b(min|max|step|value)=(-?\d+)")
TITLES = {
    "brightness": "Parlaklık", "contrast": "Kontrast", "saturation": "Doygunluk",
    "sharpness": "Keskinlik", "gain": "Kazanç", "power_line_frequency": "Titreşim azaltma",
    "white_balance_automatic": "Otomatik beyaz dengesi", "white_balance_temperature": "Renk sıcaklığı",
    "backlight_compensation": "Arka ışık telafisi", "auto_exposure": "Pozlama modu",
    "exposure_time_absolute": "Pozlama süresi", "exposure_dynamic_framerate": "Dinamik kare hızı",
}


def command(node, *options):
    tool = shutil.which("v4l2-ctl")
    if tool is None:
        raise RuntimeError("Kamera ayarları için v4l-utils kurulmalı.")
    try:
        process = subprocess.run([tool, "--device", str(node), *options], capture_output=True, text=True,
                                 timeout=4, env={**os.environ, "LC_ALL": "C"}, check=False)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Kamera yanıt vermedi.") from error
    if process.returncode:
        raise RuntimeError(process.stderr.strip() or "Kamera ayarları okunamadı.")
    return process.stdout


def parse_controls(text):
    from backend import Control

    matches = list(LINE.finditer(text))
    settings = []
    for i, match in enumerate(matches):
        name, kind, attributes = match.groups()
        if re.search(r"flags=.*(?:read-only|inactive|disabled|grabbed)", attributes):
            continue
        numeric = {key: int(value) for key, value in FIELDS.findall(attributes)}
        if "value" not in numeric:
            continue
        choices = ()
        limits = None
        value = numeric["value"]
        if kind.endswith("menu"):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            choices = tuple((int(key), title) for key, title in CHOICE.findall(text[match.end():end]))
            if not choices:
                continue
        elif kind == "bool":
            value = bool(value)
        elif "min" in numeric and "max" in numeric:
            limits = numeric["min"], numeric["max"]
        else:
            continue
        settings.append(Control(PREFIX + name, "Görüntü", TITLES.get(name, name.replace("_", " ").capitalize()),
                                "", value, options=choices, limits=limits, step=numeric.get("step", 1)))
    return tuple(settings)


def controls(device):
    root = Path(device.path).resolve(strict=True)
    for item in sorted(Path("/sys/class/video4linux").glob("video*/device")):
        if root not in item.resolve().parents:
            continue
        node = Path("/dev") / item.parent.name
        settings = parse_controls(command(node, "--list-ctrls-menus"))
        if settings:
            return node, settings
    raise RuntimeError("Sürücü bu kamera için görüntü ayarı sunmuyor.")


def write(device, control, value):
    node, available = controls(device)
    current = next((item for item in available if item.name == control.name), None)
    if current is None or current.value != control.value:
        raise RuntimeError("Kamera ayarı değişti. Sayfayı yenile ve tekrar dene.")
    if current.options and value not in {key for key, _label in current.options}:
        raise ValueError("Seçilen kamera modu desteklenmiyor.")
    if current.limits:
        lower, upper = current.limits
        if not lower <= value <= upper or (value - lower) % current.step:
            raise ValueError("Değer kameranın desteklediği aralıkta değil.")
    if isinstance(current.value, bool) and not isinstance(value, bool):
        raise ValueError("Bir açık/kapalı değeri gerekli.")
    name = current.name.removeprefix(PREFIX)
    command(node, f"--set-ctrl={name}={int(value)}")
    return value
