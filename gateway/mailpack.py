# Libre Thinker Agent gateway - Thunderbird add-on packaging
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the Libre Thinker Mail add-on (.xpi) for one PC.

The add-on source lives in thunderbird/. Each download gets the gateway's
address as its only host permission, and a config.json with the device's
token and model, so nothing has to be typed on the PC.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "thunderbird")
ICONS = {"icons/logo_32.png": "brand/logo_32.png", "icons/logo_64.png": "brand/logo_64.png"}
ADDON_ID = "mail@librethinkeragent.org"
# Fixed timestamp: the same inputs give the same bytes.
_STAMP = (2024, 1, 1, 0, 0, 0)


def _origin(base: str) -> str:
    parts = urlsplit(base)
    return f"{parts.scheme}://{parts.hostname}" + (f":{parts.port}" if parts.port else "")


def build_xpi(base: str, token: str = "", model: str = "") -> bytes:
    """The add-on for gateway *base*; with *token*, ready to use without setup."""
    files: dict[str, bytes] = {}
    for root, _dirs, names in os.walk(SRC):
        for name in sorted(names):
            path = os.path.join(root, name)
            files[os.path.relpath(path, SRC).replace(os.sep, "/")] = open(path, "rb").read()
    for target, source in ICONS.items():
        files[target] = open(os.path.join(HERE, source), "rb").read()

    manifest = json.loads(files["manifest.json"])
    manifest["permissions"] = [
        p.replace("__GATEWAY_ORIGIN__", _origin(base)) for p in manifest["permissions"]
    ]
    files["manifest.json"] = json.dumps(manifest, indent=2).encode()

    if token:
        config = {"gateway": base, "token": token, "model": model}
        # Changes when anything in it changes, so the add-on re-reads it.
        config["serial"] = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:16]
        files["config.json"] = json.dumps(config).encode()

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        # manifest first: some tools look for it at the start of the archive.
        for name in ["manifest.json"] + sorted(n for n in files if n != "manifest.json"):
            info = zipfile.ZipInfo(name, _STAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, files[name])
    return out.getvalue()
