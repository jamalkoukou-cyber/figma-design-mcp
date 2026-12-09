"""MCP server: read Figma screens into a design spec, and write designs back.

Read side  — figma_read_screen gives the agent a reference PNG, the full node
tree, a slim layer tree, every icon as SVG, and a spec that already says
"this is the app bar, these are its icons, this is the bottom nav, these are
the colours and text styles".
Write side — figma_build takes a JSON screen spec and draws it with the
file's own components; figma_write is the Plugin API escape hatch. Both are
bracketed by version-history entries, so any write can be undone in Figma.
"""

from __future__ import annotations

import functools
import json
import os
from pathlib import Path
from typing import Any

try:  # MCP SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # MCP SDK 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from . import scripts
from .browser import FigmaError, SESSION, file_key_from_url, node_id_from_url, profile_dir, session_for
from .export import slug, write_assets, write_json, write_png
from .semantics import annotate, build_spec, slim_layers

mcp = _Server("figma-design")

# Figma's CDN answers 403 to headless Chromium, so a window is the default.
HEADLESS = os.environ.get("FIGMA_HEADLESS", "0") in ("1", "true", "yes")
OUT_ROOT = Path(os.environ.get("FIGMA_OUT", "figma-out")).expanduser()
SETTLE_SECONDS = float(os.environ.get("FIGMA_SETTLE_SECONDS", "8"))


def _out_dir(out_dir: str | None, name: str) -> Path:
    base = Path(out_dir).expanduser() if out_dir else OUT_ROOT / slug(name)
    base.mkdir(parents=True, exist_ok=True)
    return base


def _check_url(url: str, need_node: bool = False) -> str:
    if "figma.com/" not in url:
        raise FigmaError("BAD_URL", hint="pass a figma.com link (File > Copy link)")
    if need_node and not node_id_from_url(url):
        raise FigmaError("NO_NODE_ID_IN_URL", hint="right-click the frame in Figma > Copy link to selection")
    return url


def tool(fn):
    """Register an async tool whose FigmaErrors come back as data, not stack traces."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            async with SESSION.lock:
                result = await fn(*args, **kwargs)
            return result if isinstance(result, dict) else {"ok": True, "result": result}
        except FigmaError as err:
            return err.as_dict()
        except Exception as err:  # noqa: BLE001 - never kill the server on one bad call
            return {"ok": False, "error": "UNEXPECTED", "detail": f"{type(err).__name__}: {err}"}

    return mcp.tool()(wrapper)


# ------------------------------------------------------------------ setup ---


@tool
async def figma_doctor() -> dict[str, Any]:
    """Check the setup: Chromium installed, profile present, Figma logged in."""
    report: dict[str, Any] = {"profile": str(profile_dir()), "headless": HEADLESS, "out_root": str(OUT_ROOT)}
    try:
        from playwright.async_api import async_playwright  # noqa: F401

        report["playwright"] = "installed"
    except ImportError:
        return {"ok": False, "error": "PLAYWRIGHT_MISSING", "hint": "pip install playwright && playwright install chromium", **report}

    if SESSION.open:
        report["session"] = "open"
        report["logged_in"] = await SESSION.logged_in()
    else:
        report["session"] = "closed"
        report["logged_in"] = profile_dir().joinpath("Default", "Cookies").exists()
        report["note"] = "login is confirmed on the first read; run figma_login if a call returns LOGIN_REQUIRED"
    report["ok"] = True
    return report


@tool
async def figma_login(minutes: int = 5) -> dict[str, Any]:
    """Open a visible browser so you can log into Figma once; the profile is reused afterwards."""
    await SESSION.close()
    try:
        ok = await SESSION.login(int(minutes * 60))
    finally:
        await SESSION.close()
    return {"ok": ok, "logged_in": ok, "profile": str(profile_dir()),
            "hint": None if ok else "no login was completed in the browser window"}


@tool
async def figma_close() -> dict[str, Any]:
    """Close the browser. The next call reopens it."""
    await SESSION.close()
    return {"ok": True, "closed": True}


# ------------------------------------------------------------------- read ---


@tool
async def figma_find_frame(url: str, query: str, limit: int = 10, thumbnails: int = 0,
                           out_dir: str | None = None) -> dict[str, Any]:
    """Search a Figma file for the frame you mean, by name.

    url: any link to the file. query: words from the screen name ("edit spot").
    Returns the best matches with their node ids and ready-to-use frame links.
    """
    _check_url(url)
    session = await session_for(url, HEADLESS)
    data = await session.call(scripts.FIND_JS, {"query": query, "limit": limit, "thumbs": thumbnails, "scale": 0.5})
    key = file_key_from_url(url)
    candidates = []
    for candidate in data.get("candidates", []):
        thumb = candidate.pop("b64", None)
        candidate["url"] = f"https://www.figma.com/design/{key}/?node-id={candidate['id'].replace(':', '-')}"
        if thumb and out_dir:
            candidate["thumbnail"] = write_png(_out_dir(out_dir, "frames") / f"{slug(candidate['name'])}.png", thumb)
        candidates.append(candidate)
    return {"ok": True, "matched": data.get("total"), "candidates": candidates}


@tool
async def figma_read_screen(url: str, out_dir: str | None = None, scale: float = 3.0,
                            icon_max_pt: float = 64.0, max_depth: int = 12,
                            assets: bool = True, inline_spec: bool = True) -> dict[str, Any]:
    """Read one frame into a design spec plus files on disk — the main read tool.

    Writes reference.png, tree.json (everything), layers.json (slim), spec.json
    (app bar, bottom nav, regions, icons, tokens), icons/*.svg and assets/*.png.
    Returns the spec inline so you can design or implement straight away.
    """
    _check_url(url, need_node=True)
    node_id = node_id_from_url(url)
    session = await session_for(url, HEADLESS)

    read = await session.call(scripts.READ_JS, {
        "id": node_id, "scale": scale, "iconMax": icon_max_pt,
        "icons": assets, "images": assets, "maxDepth": max_depth,
    }, timeout_s=180)
    tree = read["tree"]
    directory = _out_dir(out_dir, tree.get("name") or node_id)

    files: dict[str, str] = {}
    counts = {"icons": 0, "images": 0, "failed": 0}
    if assets:
        files, counts = write_assets(directory, read.get("assets", []))

    shot = await session.call(scripts.EXPORT_JS, {"id": node_id, "scale": scale, "format": "PNG"}, timeout_s=120)
    reference = write_png(directory / f"reference@{scale:g}x.png", shot["b64"])

    spec = build_spec(tree, files)  # annotates the tree with roles as it goes
    paths = {
        "dir": str(directory),
        "reference": reference,
        "tree": write_json(directory / "tree.json", tree),
        "layers": write_json(directory / "layers.json", slim_layers(tree)),
        "spec": write_json(directory / "spec.json", spec),
    }
    if files:
        paths["assets_index"] = write_json(directory / "assets.json", files)

    out: dict[str, Any] = {
        "ok": True, "node_id": node_id, "file": read.get("file"), "page": read.get("page"),
        "name": tree.get("name"), "files": paths, "exported": counts,
    }
    if inline_spec:
        out["spec"] = spec
    else:
        out["summary"] = {k: spec[k] for k in ("screen", "app_bar", "bottom_nav") if spec.get(k)}
    return out


@tool
async def figma_node(url: str, node_id: str | None = None, depth: int = 3,
                     with_roles: bool = True) -> dict[str, Any]:
    """Inspect one node's properties inline (no files written) — a quick look.

    Use it to drill into a layer found in layers.json without re-reading the
    whole screen.
    """
    _check_url(url)
    target = node_id or node_id_from_url(url)
    if not target:
        raise FigmaError("NO_NODE_ID_IN_URL", hint="pass node_id, or a link to the selection")
    session = await session_for(url, HEADLESS)
    read = await session.call(scripts.READ_JS, {
        "id": target, "scale": 1, "iconMax": 64, "icons": False, "images": False, "maxDepth": depth,
    }, timeout_s=120)
    tree = read["tree"]
    if with_roles:
        annotate(tree)
    return {"ok": True, "node": tree}


@tool
async def figma_export(url: str, node_id: str | None = None, out_path: str | None = None,
                       scale: float = 3.0, fmt: str = "PNG") -> dict[str, Any]:
    """Export a node as PNG (any scale) or SVG to a file."""
    _check_url(url)
    target = node_id or node_id_from_url(url)
    if not target:
        raise FigmaError("NO_NODE_ID_IN_URL")
    session = await session_for(url, HEADLESS)
    data = await session.call(scripts.EXPORT_JS, {"id": target, "scale": scale, "format": fmt.upper()}, timeout_s=120)
    name = slug(data.get("name") or target)
    if fmt.upper() == "SVG":
        path = Path(out_path).expanduser() if out_path else _out_dir(None, name) / f"{name}.svg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data["svg"])
    else:
        path = Path(out_path).expanduser() if out_path else _out_dir(None, name) / f"{name}@{scale:g}x.png"
        write_png(path, data["b64"])
    return {"ok": True, "file": str(path), "name": data.get("name"), "type": data.get("type"),
            "width": data.get("width"), "height": data.get("height")}


@tool
async def figma_library(url: str, query: str = "", limit: int = 100,
                        variables: bool = True, out_dir: str | None = None) -> dict[str, Any]:
    """List the file's design system: components, variants and their properties,
    plus variables and text/colour styles. Read this before building anything,
    so a new screen reuses the system instead of inventing values."""
    _check_url(url)
    session = await session_for(url, HEADLESS)
    data = await session.call(scripts.LIBRARY_JS, {"query": query, "limit": limit, "includeVariables": variables},
                              timeout_s=180)
    data["ok"] = True
    if out_dir:
        data["file"] = write_json(_out_dir(out_dir, "library") / "library.json", data)
    return data


# ------------------------------------------------------------------ write ---


@tool
async def figma_build(url: str, spec: Any, page: str | None = None, target_id: str | None = None,
                      label: str = "figma-design-mcp build", checkpoint: bool = True) -> dict[str, Any]:
    """Draw a screen in Figma from a JSON spec — the main write tool.

    spec is one node or a list of nodes:
      {"type": "frame", "name": "Login", "width": 375, "height": 812,
       "fill": "#FFFFFF", "radius": 0,
       "layout": {"mode": "vertical", "gap": 16, "padding": 24,
                  "main": "MIN", "cross": "CENTER"},
       "children": [
         {"type": "text", "text": "Sign in",
          "font": {"family": "Inter", "style": "Semi Bold", "size": 24, "color": "#111111"}},
         {"type": "instance", "component": "Button / Primary", "props": {"Label": "Continue"}},
         {"type": "icon", "svg": "<svg ...>", "size": 24, "color": "#2F6BFF"},
         {"type": "rect", "width": 343, "height": 1, "fill": "#E5E5E5"}
       ]}
    Also: "ellipse", "spacer"; "fillWidth"/"fillHeight" stretch a child in an
    auto-layout parent; "absolute" with x/y pins it. target_id appends into an
    existing frame instead of the page. A restore point is saved first.
    """
    _check_url(url)
    if isinstance(spec, str):
        spec = json.loads(spec)
    session = await session_for(url, HEADLESS)
    result = await session.call(scripts.BUILD_JS, {
        "pageName": page, "label": label, "checkpoint": checkpoint, "spec": spec, "target": target_id,
    }, timeout_s=300)
    await session.page.wait_for_timeout(int(SETTLE_SECONDS * 1000))  # let Figma sync the edit
    key = file_key_from_url(url)
    nodes = result.get("result") or []
    for node in nodes if isinstance(nodes, list) else []:
        if isinstance(node, dict) and node.get("id"):
            node["url"] = f"https://www.figma.com/design/{key}/?node-id={node['id'].replace(':', '-')}"
    return {"ok": True, "created": nodes, "nodes_made": len(result.get("created") or []),
            "page": result.get("page"), "version_saved": result.get("saved"),
            "restore_point": result.get("checkpoint")}


@tool
async def figma_write(url: str, script: str, page: str | None = None,
                      label: str = "figma-design-mcp write", checkpoint: bool = True) -> dict[str, Any]:
    """Run Plugin API JavaScript in the file — the escape hatch for anything
    figma_build cannot express (editing existing nodes, variables, components).

    `script` is the body of an async function with `figma` and the helper `h`
    in scope; whatever it returns comes back as `result`. Helpers: h.frame,
    h.text, h.rect, h.ellipse, h.icon(svg), h.instance(name, {props}),
    h.fill(hex), h.fillW/h.fillH, h.rightOf(page), h.byId(id), h.loadFont.
    A restore point is saved in version history before the script runs.
    """
    _check_url(url)
    if not script.strip():
        raise FigmaError("EMPTY_SCRIPT")
    session = await session_for(url, HEADLESS)
    result = await session.call(scripts.apply_js(script), {
        "pageName": page, "label": label, "checkpoint": checkpoint, "spec": None, "target": None,
    }, timeout_s=300)
    await session.page.wait_for_timeout(int(SETTLE_SECONDS * 1000))
    return {"ok": True, "result": result.get("result"), "created": result.get("created"),
            "page": result.get("page"), "version_saved": result.get("saved"),
            "restore_point": result.get("checkpoint")}


def run() -> None:
    mcp.run()
