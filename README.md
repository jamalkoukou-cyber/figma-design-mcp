# figma-design-mcp

An MCP server that lets a coding agent **read a Figma screen as a design spec**
and **write designs back into Figma** — in Python, so anyone on the team can
run it with `uvx`.

It is the Python sibling of this repo's Go `figma-scraper`: same approach
(a logged-in Chromium profile driving Figma's Plugin API, no API token, no
plugin to install), plus a semantic pass that names what it sees — icons,
headers, app bars, bottom navs, buttons, inputs — so the agent designs or
implements from meaning, not from a pile of rectangles.

## What it does

**Read**
- `figma_read_screen` — one frame → `reference@3x.png`, `tree.json` (every
  property), `layers.json` (slim tree), `spec.json`, `icons/*.svg`,
  `assets/*.png`. The spec is also returned inline.
- `figma_find_frame` — find the frame by name, get its node id and link.
- `figma_node` — inspect one layer inline, no files.
- `figma_export` — any node as PNG (any scale) or SVG.
- `figma_library` — the file's components, variants and their properties, plus
  variables and text/colour styles: the design system to build with.

**Write**
- `figma_build` — draw a screen from a JSON spec, reusing the file's own
  components.
- `figma_write` — Plugin API JavaScript with ready-made helpers, for anything
  the spec cannot express.

**Setup**
- `figma_doctor`, `figma_login`, `figma_close`.

Every write saves a version-history restore point *before* it touches the file,
so any edit can be undone from Figma's version history.

## What the semantic pass detects

`spec.json` is the point of this server. From the raw tree it works out:

| Field | What it holds |
| --- | --- |
| `screen` | name, size, background, layer count |
| `status_bar` | the system strip at `y=0`, if the frame has one |
| `app_bar` | height, background, title text + size + colour, and each icon with its **side** (left / center / right) |
| `bottom_nav` | the bottom bar, its icons and labels |
| `regions` | the content sections between the bars, one level deep, with layout, padding, gap and fills |
| `icons` | every icon, de-duplicated, with its size, colour, usage count and the exported `.svg` file |
| `tokens` | the colours, text styles, radii and spacing values actually used, by frequency |
| `roles` | a census of what was found |

Roles come from geometry first and layer names second: an **app bar** is a
full-width frame near the top, 32–160 pt tall, holding text or icons; an
**icon** is a small subtree made only of vector shapes (no text, no image
fill); a **bottom nav** is a full-width frame at the bottom with two or more
icons. Each labelled node carries `role`, `confidence` and `roleWhy`, so a
wrong guess is visible instead of silent.

## Before you start: your Figma file

This server works through **your own Figma account**, in a real browser. It
never uses an API token, so it can only do what your account can do.

1. **Create a Figma design file you own**, or get added to one — in Figma:
   *New design file* inside a team/project you have access to. FigJam and
   Slides files are not supported; it must be a **Design** file.
2. **Give yourself (or the account you will log in with) `can edit` rights on
   that file.** Read-only or view-only access is not enough: a viewer tab has
   no Plugin API at all, so even the read tools come back `LOGIN_REQUIRED`.
   If you are opening someone else's file, ask them to share it with you as
   **Editor**, not Viewer.
3. For writing (`figma_build`, `figma_write`), use a file you are happy to
   have edited. Every write saves a version-history restore point first, but
   the safest habit is a **sandbox page** (or a copy of the design file) for
   anything generated.
4. Copy the link you will pass to the tools:
   - the **file** link (*Share → Copy link*) for `figma_find_frame` and
     `figma_library`;
   - a **frame** link (right-click the frame → *Copy link to selection*) for
     `figma_read_screen` — it carries the `node-id=` the server needs.

A quick check once it is installed: `figma_doctor`, then
`figma_find_frame(url=<your file link>, query="")`. If that lists frames, the
account, the file and the rights are all fine.

## Install

```bash
cd figma-design-mcp
uv venv && uv pip install -e .
uv run playwright install chromium
```

Register it with Claude Code (or any MCP client):

```bash
claude mcp add figma-design -- uv --directory /ABSOLUTE/PATH/figma-design-mcp run figma-design-mcp
```

Or in `.mcp.json` / `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "figma-design": {
      "command": "uv",
      "args": ["--directory", "/ABSOLUTE/PATH/figma-design-mcp", "run", "figma-design-mcp"],
      "env": { "FIGMA_OUT": "figma-out" }
    }
  }
}
```

Then, once per machine:

```
figma_login          # a browser window opens; log into Figma; it closes itself
figma_doctor         # should report logged_in: true
```

On macOS the first launch asks for Keychain access ("Chromium wants to use
your confidential information"): **allow it**, or Chromium cannot decrypt its
own cookie store and every call comes back `LOGIN_REQUIRED`. The server does
not trust the cookie jar alone — it confirms the file is really open by
checking that Figma's Plugin API (`window.figma`) appeared in the tab.

The login lives in a Chromium profile at `~/.figma-design-mcp/profile`
(override with `FIGMA_PROFILE`). Nothing else is stored, and no Figma API
token is needed — the server sees exactly the files your own account can open.

| Env var | Default | Meaning |
| --- | --- | --- |
| `FIGMA_PROFILE` | `~/.figma-design-mcp/profile` | Chromium profile holding the Figma login |
| `FIGMA_OUT` | `figma-out` | where reads are written when no `out_dir` is given |
| `FIGMA_HEADLESS` | `0` | a window is shown by default: Figma's CDN answers 403 to headless Chromium |
| `FIGMA_SETTLE_SECONDS` | `8` | how long to let Figma sync after a write |

## How it works

1. `browser.py` launches one persistent Chromium profile and keeps a single
   Figma tab open across tool calls (opening a file costs several seconds, so
   the session is reused until `figma_close`). Login is checked by cookie,
   not by guessing at redirects.
2. `scripts.py` holds the JavaScript that runs *inside* the Figma tab against
   `window.figma`, the Plugin API. Reads walk the node tree and export icons
   as SVG and raster content as PNG; writes get a helper object `h` that hides
   the API's traps (fonts must be loaded before setting text, a FIXED
   auto-layout axis with no size silently clips).
3. `semantics.py` takes the tree — plain data, no browser — and labels every
   node, then rolls the screen up into `spec.json`. Being pure data in / data
   out, the rules are testable: `tests/test_semantics.py` runs without Figma.
4. `export.py` writes the files; `server.py` is the MCP surface and turns every
   known failure into `{"ok": false, "error": "CODE", "hint": ...}` rather than
   a stack trace — `LOGIN_REQUIRED`, `PROFILE_IN_USE`, `NODE_NOT_FOUND`,
   `NOT_A_FRAME`, `ACCESS_DENIED`, `SCRIPT_FAILED`.

## Typical agent flow

```
figma_find_frame(url, "edit spot")        → node id + link
figma_read_screen(frame_url)              → spec.json + icons/*.svg
   … implement the screen from spec.json, using the exported SVGs …
figma_library(url, "button")              → components to reuse
figma_build(url, spec={...})              → the new screen, drawn in Figma
```

## Writing a screen

```json
{
  "type": "frame", "name": "Login", "width": 375, "height": 812,
  "fill": "#FFFFFF",
  "layout": {"mode": "vertical", "gap": 16, "padding": 24, "cross": "CENTER"},
  "children": [
    {"type": "text", "text": "Sign in",
     "font": {"family": "Inter", "style": "Semi Bold", "size": 24, "color": "#111111"}},
    {"type": "frame", "name": "Email", "height": 48, "radius": 12,
     "stroke": "#E5E5E5", "fillWidth": true,
     "layout": {"mode": "horizontal", "padding": 12, "cross": "CENTER", "gap": 8},
     "children": [{"type": "text", "text": "you@example.com",
                   "font": {"size": 15, "color": "#9A9A9A"}}]},
    {"type": "instance", "component": "Button / Primary", "props": {"Label": "Continue"}}
  ]
}
```

Node types: `frame`, `text`, `rect`, `ellipse`, `icon` (from an SVG string),
`instance` (a component already in the file, by `"Set / Variant"` or plain
name), `spacer`. `fillWidth` / `fillHeight` stretch a child inside auto-layout;
`absolute` with `x`/`y` pins it.

## Limits

- It drives the real Figma web app, so it needs a desktop session and is as
  fast as Figma is — a big screen takes tens of seconds, not milliseconds.
- One browser profile at a time: close the login window before a read
  (`PROFILE_IN_USE`).
- The window is visible on purpose. Figma's CDN answers **403** to headless
  Chromium, so `FIGMA_HEADLESS=1` is for experiments only.
- Role detection is heuristic. It reports `confidence` and `roleWhy`; check
  them before trusting an app bar on an unusual layout.
- `figma_write` runs arbitrary JavaScript in your Figma file. It always saves a
  restore point first, but treat it like any other write tool.

## Putting it on GitHub

The folder is a self-contained repository: `pyproject.toml`, `src/`, `tests/`,
`LICENSE` (MIT), `.gitignore`, `mcp.example.json` and a GitHub Actions workflow
that runs the browser-free tests on every push.

```bash
cd figma-design-mcp
git init && git add . && git commit -m "figma-design-mcp: read Figma as a design spec, write designs back"
gh repo create <org>/figma-design-mcp --private --source=. --push
```

The `.gitignore` deliberately keeps three things out of the repo:

- `figma-profile/` and `profile/` — the Chromium profile holds **your Figma
  login cookies**. Committing it would hand your Figma account to anyone who
  can read the repo.
- `figma-out/`, `out/` — reads can contain client designs; keep them out of
  source control unless you mean to share them.
- `.venv/`, `__pycache__/`, `.pytest_cache/` — local build junk.

Teammates then need three things: `uv`, `uv run playwright install chromium`,
and their own `figma_login`. Point them at `mcp.example.json` for the client
config, and change the `LICENSE` copyright line if the repo belongs to a
company rather than to you.


## Tests

```bash
uv run pytest        # semantics only: no browser, no Figma account needed
```
