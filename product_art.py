"""Resolve Logitech product renders by model ID, and cache verified images locally."""

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.request import Request, urlopen


ASSETS = Path(__file__).with_name("assets")
ORIGIN = "https://assets.openlogi.org/"
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "linogi" / "product-art"
USB_ID = re.compile(r"[0-9a-f]{4,5}\Z")
GENERIC_WORDS = {"logitech", "logi", "wireless", "cordless", "touch", "bluetooth", "keyboard", "mouse"}
POP_FILENAMES = {"keyboard": "pop-icon-keys.png", "mouse": "pop-mouse.png"}
POP_SIZES = {"keyboard": (718, 304), "mouse": (135, 234)}
POP_TOP_KEYS = (110, 212, 259, 264, 266, 321, 231, 232, 233, 199, 200)
POP_SIDE_KEYS = (419, 420, 421, 422)
POP_POSITIONS = {
    "keyboard": {
        **{code: (212 + index * 42, 54) for index, code in enumerate(POP_TOP_KEYS)},
        **{code: (674, 92 + index * 42) for index, code in enumerate(POP_SIDE_KEYS)},
    },
    "mouse": {82: (67, 58), 264: (67, 98)},
}


def pop_kind(device):
    name = device.name.casefold()
    if device.kind == "mouse" and "pop mouse" in name:
        return "mouse"
    if device.kind == "keyboard" and "pop icon keys" in name:
        return "keyboard"
    return None


@dataclass(frozen=True)
class Product:
    name: str
    kind: str
    ids: tuple[str, ...]
    file: str
    sha256: str
    bytes: int


@lru_cache(maxsize=1)
def catalog():
    data = json.loads((ASSETS / "device-catalog.json").read_text(encoding="utf-8"))
    return tuple(Product(**{**item, "ids": tuple(item["ids"])}) for item in data)


def name_key(name):
    words = re.findall(r"\w+", name.casefold())
    return " ".join(word for word in words if word not in GENERIC_WORDS)


def find(name, product_ids=()):
    key = name_key(name)
    names = [item for item in catalog() if name_key(item.name) == key]
    ids = {value.casefold() for value in product_ids if value and USB_ID.fullmatch(value.casefold())}
    if ids:
        for matches in (
            [item for item in catalog() if ids.intersection(item.ids)],
            [item for item in catalog() if any(code[-4:] in ids for code in item.ids)],
        ):
            if len(matches) == 1:
                return matches[0]
            best = [item for item in matches if item in names]
            if len(best) == 1:
                return best[0]
    return names[0] if len(names) == 1 else None


def cached_path(product):
    return CACHE / f"{product.sha256}.png"


def fetch(product):
    destination = cached_path(product)
    if destination.is_file():
        data = destination.read_bytes()
        if len(data) == product.bytes and hashlib.sha256(data).hexdigest() == product.sha256:
            return destination
    if not re.fullmatch(r"v[0-9]+/devices/[\w.-]+/[\w.-]+\.png", product.file):
        raise ValueError("Geçersiz ürün görseli yolu.")
    request = Request(ORIGIN + product.file, headers={"User-Agent": "Linogi/1.0", "Accept": "image/png"})
    with urlopen(request, timeout=8) as response:
        data = response.read(product.bytes + 1)
    if len(data) != product.bytes or hashlib.sha256(data).hexdigest() != product.sha256:
        raise ValueError("Ürün görseli katalogla eşleşmiyor.")
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.flush()
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    return destination
