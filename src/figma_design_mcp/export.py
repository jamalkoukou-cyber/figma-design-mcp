"""Write what was read to disk: reference image, tree, spec, icons."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

SLUG_RE = re.compile(r"[^a-z0-9]+")


def slug(text: str, limit: int = 50) -> str:
    out = SLUG_RE.sub("-", (text or "").lower()).strip("-")[:limit]
    return out or "node"


def write_json(path: Path, data: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    return str(path)


def write_png(path: Path, b64: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base64.b64decode(b64))
    return str(path)


def write_assets(directory: Path, assets: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, Any]]:
    """Save every exported asset; return {node id -> file} and a summary.

    Icons go to icons/<name>.svg, everything else to assets/<name>.png. Names
    are de-duplicated, so two "arrow-left" icons stay two files.
    """
    files: dict[str, str] = {}
    counts = {"icons": 0, "images": 0, "failed": 0}
    used: set[str] = set()
    for asset in assets:
        label = slug(asset.get("component") or asset.get("name") or "node")
        name, n = label, 2
        while name in used:
            name, n = f"{label}-{n}", n + 1
        used.add(name)
        try:
            if asset.get("format") == "svg" and asset.get("svg"):
                path = directory / "icons" / f"{name}.svg"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(asset["svg"])
                counts["icons"] += 1
            elif asset.get("b64"):
                path = directory / "assets" / f"{name}.png"
                write_png(path, asset["b64"])
                counts["images"] += 1
            else:
                counts["failed"] += 1
                continue
        except Exception:  # noqa: BLE001 - one bad asset must not sink the read
            counts["failed"] += 1
            continue
        files[asset["id"]] = str(path)
    return files, counts
