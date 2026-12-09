"""Turn a Figma node tree into a design spec an implementer can code from.

Figma says FRAME / TEXT / INSTANCE; an implementer needs "app bar", "icon",
"primary button", "bottom nav". This module labels every node with a role from
its geometry, styling and name, then rolls the screen up into one spec: app
bar, bottom bar, content sections, the icon inventory, and the colours, text
styles, radii and spacing actually used.

It is pure data in, data out: no browser, so the rules are unit-testable.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Iterable

Node = dict[str, Any]

# Name hints: a designer's layer name is weak evidence, never the only test.
NAME_HINTS: list[tuple[str, str]] = [
    (r"status[\s_-]?bar|iphone.*status|statusbar", "status_bar"),
    (r"app[\s_-]?bar|navbar|nav[\s_-]?bar|top[\s_-]?bar|header|toolbar", "app_bar"),
    (r"bottom[\s_-]?(nav|bar|menu)|tab[\s_-]?bar|navigation[\s_-]?bar", "bottom_nav"),
    (r"home[\s_-]?indicator", "home_indicator"),
    (r"\bbtn\b|button|cta", "button"),
    (r"input|text[\s_-]?field|textfield|search[\s_-]?bar|form[\s_-]?field", "input"),
    (r"avatar|profile[\s_-]?pic|photo[\s_-]?profil", "avatar"),
    (r"\bcard\b|tile", "card"),
    (r"list[\s_-]?item|row\b|cell\b", "list_item"),
    (r"\bchip\b|\btag\b|\bbadge\b|pill", "badge"),
    (r"divider|separator|\bline\b|\brule\b", "divider"),
    (r"\bicon\b|\bico\b|iconly", "icon"),
    (r"\btabs?\b|segment", "tabs"),
    (r"modal|sheet|dialog|popup|drawer", "overlay"),
    (r"toggle|switch|checkbox|radio", "control"),
    (r"image|photo|picture|illustration|cover|banner", "image"),
]

ICON_WORDS = re.compile(
    r"arrow|chevron|close|cross|plus|minus|search|menu|burger|back|star|heart|trash|delete|edit|pencil|"
    r"share|filter|bell|notification|calendar|clock|home|user|profile|settings|gear|check|info|warning|"
    r"camera|photo|gallery|download|upload|lock|eye|more|dots|refresh",
    re.I,
)


def name_role(name: str) -> str | None:
    low = (name or "").lower()
    for pattern, role in NAME_HINTS:
        if re.search(pattern, low):
            return role
    return None


def walk(node: Node) -> Iterable[Node]:
    yield node
    for child in node.get("children") or []:
        yield from walk(child)


def _texts(node: Node) -> list[Node]:
    return [n for n in walk(node) if n.get("type") == "TEXT" and n.get("visible", True)]


def _box(node: Node) -> dict[str, float]:
    return {
        "x": round(node.get("ax", node.get("x", 0)) or 0, 1),
        "y": round(node.get("ay", node.get("y", 0)) or 0, 1),
        "w": round(node.get("width", 0) or 0, 1),
        "h": round(node.get("height", 0) or 0, 1),
    }


def _color(value: Any) -> str | None:
    if isinstance(value, dict):
        return value.get("color")
    return None


def classify(node: Node, root: Node) -> tuple[str, float, str]:
    """Role, confidence 0-1, and the reason — for one node."""
    kind = node.get("type")
    name = node.get("name", "")
    hint = name_role(name)
    box = _box(node)
    width, height = box["w"], box["h"]
    root_w = root.get("width") or 1
    root_h = root.get("height") or 1
    top = box["y"]
    bottom_gap = root_h - (box["y"] + height)
    full_width = width >= root_w * 0.9
    texts = _texts(node) if kind != "TEXT" else []
    icons = [n for n in walk(node) if n is not node and n.get("iconLike")]

    if kind == "TEXT":
        size = node.get("text", {}).get("size")
        size = size if isinstance(size, (int, float)) else 0
        weight = node.get("text", {}).get("weight")
        weight = weight if isinstance(weight, (int, float)) else 400
        if size >= 24:
            return "title", 0.9, f"text {size}px"
        if size >= 17 or (size >= 15 and weight >= 600):
            return "heading", 0.75, f"text {size}px w{weight}"
        if size <= 11:
            return "caption", 0.7, f"text {size}px"
        return "body", 0.6, f"text {size}px"

    if node.get("iconLike") and kind != "TEXT":
        why = "vector-only, %gx%g" % (width, height)
        confidence = 0.95 if (hint == "icon" or ICON_WORDS.search(name)) else 0.8
        return "icon", confidence, why

    # Bars: full width, pinned to an edge of the frame.
    if full_width and top <= 4 and height <= 60 and (hint == "status_bar" or height <= 50):
        if hint == "status_bar" or height <= 50:
            return "status_bar", 0.85 if hint == "status_bar" else 0.6, "full width at y=0, %gpt tall" % height
    if full_width and top <= 70 and 32 <= height <= 160 and (texts or icons):
        confidence = 0.9 if hint in ("app_bar", "header") else 0.7
        return "app_bar", confidence, "full width near the top, %gpt tall, %d text, %d icons" % (height, len(texts), len(icons))
    if full_width and bottom_gap <= 4 and height <= 24:
        return "home_indicator", 0.8, "thin strip at the bottom"
    if full_width and bottom_gap <= 40 and 40 <= height <= 120 and len(icons) >= 2:
        confidence = 0.9 if hint == "bottom_nav" else 0.75
        return "bottom_nav", confidence, "full width at the bottom with %d icons" % len(icons)

    if node.get("imageFill"):
        round_enough = isinstance(node.get("radius"), (int, float)) and node["radius"] >= min(width, height) / 2 - 1
        if round_enough or hint == "avatar":
            return "avatar", 0.8, "image fill, round"
        return "image", 0.85, "image fill"

    layout = node.get("layout") or {}
    has_background = bool(_color(node.get("fill")) or node.get("stroke"))

    if 28 <= height <= 72 and len(texts) == 1 and has_background and not node.get("children", []) == []:
        if hint == "input" or (node.get("stroke") and not _color(node.get("fill"))):
            return "input", 0.7 if hint != "input" else 0.9, "bordered single-line field"
        if hint == "button" or (node.get("radius") and width <= root_w):
            return "button", 0.85 if hint == "button" else 0.65, "filled single-label box, %gpt tall" % height
    if hint in ("button", "input", "badge", "control", "tabs", "card", "list_item", "avatar", "divider", "overlay"):
        return hint, 0.7, "layer named %r" % name
    if height <= 2 and full_width:
        return "divider", 0.8, "1pt full-width line"

    if layout and len(node.get("children") or []) >= 2:
        return "section", 0.5, "auto-layout %s with %d children" % (layout.get("mode"), len(node.get("children") or []))
    if kind in ("FRAME", "GROUP", "INSTANCE", "COMPONENT"):
        return "container", 0.3, "frame"
    return (kind or "node").lower(), 0.2, "unclassified"


def annotate(root: Node) -> Node:
    """Add role / confidence / why to every node (in place) and return root."""
    for node in walk(root):
        if node is root:
            node["role"] = "screen"
            node["roleConfidence"] = 1.0
            continue
        role, confidence, why = classify(node, root)
        node["role"] = role
        node["roleConfidence"] = round(confidence, 2)
        node["roleWhy"] = why
    return root


def _summary(node: Node) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": node.get("id"),
        "name": node.get("name"),
        "role": node.get("role"),
        "confidence": node.get("roleConfidence"),
        "box": _box(node),
    }
    if node.get("component"):
        out["component"] = node["component"]
    if node.get("componentProps"):
        out["props"] = node["componentProps"]
    fill = _color(node.get("fill"))
    if fill:
        out["fill"] = fill
    if node.get("radius") not in (None, 0):
        out["radius"] = node["radius"]
    if node.get("stroke"):
        out["stroke"] = node["stroke"]
    if node.get("layout"):
        layout = node["layout"]
        out["layout"] = {
            "mode": layout.get("mode"),
            "gap": layout.get("gap"),
            "padding": layout.get("padding"),
            "align": [layout.get("mainAxis"), layout.get("crossAxis")],
        }
    if node.get("text"):
        text = node["text"]
        out["text"] = {
            "content": text.get("content"),
            "font": f"{text.get('font')} {text.get('style')} {text.get('size')}",
            "size": text.get("size"),
            "color": _color(text.get("color")),
            "align": text.get("align"),
            "lineHeight": text.get("lineHeight"),
        }
    return out


def _bar_spec(bar: Node) -> dict[str, Any]:
    """App bar / bottom bar broken into the parts an implementer needs."""
    box = _box(bar)
    mid = box["x"] + box["w"] / 2
    titles = sorted(_texts(bar), key=lambda n: -(n.get("text", {}).get("size") or 0))
    icons = [n for n in walk(bar) if n.get("iconLike") and n is not bar]

    def side(node: Node) -> str:
        centre = _box(node)["x"] + _box(node)["w"] / 2
        if centre < mid - box["w"] * 0.2:
            return "left"
        if centre > mid + box["w"] * 0.2:
            return "right"
        return "center"

    spec: dict[str, Any] = {
        "id": bar.get("id"),
        "name": bar.get("name"),
        "height": box["h"],
        "background": _color(bar.get("fill")),
        "box": box,
        "layout": (bar.get("layout") or {}).get("mode"),
        "padding": (bar.get("layout") or {}).get("padding"),
    }
    if titles:
        title = titles[0]
        spec["title"] = {
            "content": title.get("text", {}).get("content"),
            "size": title.get("text", {}).get("size"),
            "color": _color(title.get("text", {}).get("color")),
            "align": side(title),
        }
        spec["labels"] = [t.get("text", {}).get("content") for t in titles[1:]]
    spec["icons"] = [
        {"name": i.get("name"), "component": i.get("component"), "side": side(i),
         "size": round(max(i.get("width", 0), i.get("height", 0)), 1), "asset": i.get("asset")}
        for i in icons
    ]
    if bar.get("effects"):
        spec["effects"] = bar["effects"]
    return spec


def build_spec(root: Node, asset_files: dict[str, str] | None = None) -> dict[str, Any]:
    """The screen's design spec: bars, regions, icons and the tokens used."""
    annotate(root)
    assets = asset_files or {}
    nodes = [n for n in walk(root) if n.get("visible", True)]

    def pick(role: str) -> Node | None:
        found = [n for n in nodes if n.get("role") == role]
        found.sort(key=lambda n: (-(n.get("roleConfidence") or 0), n.get("depth", 99)))
        return found[0] if found else None

    status_bar, app_bar = pick("status_bar"), pick("app_bar")
    bottom_nav = pick("bottom_nav")
    bar_ids = {n.get("id") for n in (status_bar, app_bar, bottom_nav) if n}

    # Content regions: the top-level children that are not bars.
    regions = []
    for child in root.get("children") or []:
        if child.get("id") in bar_ids or not child.get("visible", True):
            continue
        summary = _summary(child)
        summary["children"] = [_summary(g) for g in (child.get("children") or []) if g.get("visible", True)]
        regions.append(summary)

    icons: dict[str, dict[str, Any]] = {}
    for node in nodes:
        if not node.get("iconLike") or node.get("type") == "TEXT":
            continue
        key = node.get("component") or node.get("name") or node.get("id")
        entry = icons.setdefault(key, {
            "name": key, "component": node.get("component"),
            "size": round(max(node.get("width", 0), node.get("height", 0)), 1),
            "color": _color(node.get("fill")), "count": 0, "file": None, "where": [],
        })
        entry["count"] += 1
        entry["where"].append(_box(node))
        if entry["file"] is None and node.get("asset"):
            entry["file"] = assets.get(node["asset"])

    colors: Counter[str] = Counter()
    radii: Counter[Any] = Counter()
    spacing: Counter[Any] = Counter()
    text_styles: Counter[tuple] = Counter()
    for node in nodes:
        fill = _color(node.get("fill"))
        if fill:
            colors[fill] += 1
        stroke = _color(node.get("stroke")) if isinstance(node.get("stroke"), dict) else None
        if stroke:
            colors[stroke] += 1
        if isinstance(node.get("radius"), (int, float)) and node["radius"]:
            radii[node["radius"]] += 1
        layout = node.get("layout") or {}
        if isinstance(layout.get("gap"), (int, float)):
            spacing[layout["gap"]] += 1
        for value in (layout.get("padding") or {}).values():
            if isinstance(value, (int, float)) and value:
                spacing[value] += 1
        text = node.get("text")
        if text:
            if _color(text.get("color")):
                colors[_color(text["color"])] += 1
            text_styles[(text.get("font"), text.get("style"), text.get("size"), text.get("lineHeight"))] += 1

    return {
        "screen": {
            "id": root.get("id"),
            "name": root.get("name"),
            "width": root.get("width"),
            "height": root.get("height"),
            "background": _color(root.get("fill")),
            "layout": root.get("layout"),
            "layers": len(nodes),
        },
        "status_bar": _bar_spec(status_bar) if status_bar else None,
        "app_bar": _bar_spec(app_bar) if app_bar else None,
        "bottom_nav": _bar_spec(bottom_nav) if bottom_nav else None,
        "regions": regions,
        "icons": sorted(icons.values(), key=lambda i: -i["count"]),
        "tokens": {
            "colors": [{"hex": c, "uses": n} for c, n in colors.most_common(24)],
            "text_styles": [
                {"font": f, "style": s, "size": size, "lineHeight": lh, "uses": n}
                for (f, s, size, lh), n in text_styles.most_common(16)
            ],
            "radii": [{"value": r, "uses": n} for r, n in radii.most_common(8)],
            "spacing": [{"value": v, "uses": n} for v, n in spacing.most_common(12)],
        },
        "roles": Counter(n.get("role") for n in nodes).most_common(),
    }


def slim_layers(node: Node) -> dict[str, Any]:
    """The tree without styling: names, types, roles, boxes."""
    out = {
        "id": node.get("id"), "name": node.get("name"), "type": node.get("type"),
        "role": node.get("role"), "box": _box(node), "visible": node.get("visible", True),
    }
    if node.get("component"):
        out["component"] = node["component"]
    if node.get("text"):
        out["content"] = node["text"].get("content")
    children = [slim_layers(c) for c in (node.get("children") or [])]
    if children:
        out["children"] = children
    return out
