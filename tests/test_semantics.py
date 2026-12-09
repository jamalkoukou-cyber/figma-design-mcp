"""Role detection and spec building, on a hand-built tree: no browser needed."""

from figma_design_mcp.semantics import annotate, build_spec, classify, slim_layers


def node(**kw):
    base = {"id": kw.pop("id", "1:1"), "type": "FRAME", "visible": True, "children": [],
            "width": 0, "height": 0, "ax": 0, "ay": 0, "name": "node"}
    base.update(kw)
    return base


def text(content, size=14, **kw):
    return node(type="TEXT", name=kw.pop("name", content), width=kw.pop("width", 80),
                height=kw.pop("height", 20),
                text={"content": content, "size": size, "font": "Inter", "style": "Regular",
                      "weight": kw.pop("weight", 400), "color": {"color": kw.pop("color", "#111111")},
                      "align": "LEFT", "lineHeight": 20},
                **kw)


def icon(name, size=24, **kw):
    return node(type="INSTANCE", name=name, width=size, height=size, vectorOnly=True,
                iconLike=True, component=kw.pop("component", None), **kw)


def screen():
    return node(id="0:1", name="Edit spot", width=375, height=812, fill={"color": "#FFFFFF"}, children=[
        node(id="1:0", name="Status bar", width=375, height=44, ay=0,
             children=[text("9:41", 15, id="1:1", ay=12)]),
        node(id="2:0", name="App bar", width=375, height=56, ay=44, fill={"color": "#FFFFFF"},
             layout={"mode": "horizontal", "gap": 8, "padding": {"top": 8, "right": 16, "bottom": 8, "left": 16},
                     "mainAxis": "SPACE_BETWEEN", "crossAxis": "CENTER"},
             children=[
                 icon("arrow-left", id="2:1", ax=16, ay=60, component="Iconly / Arrow Left"),
                 text("Edit spot", 18, id="2:2", ax=150, ay=58, weight=600, width=90),
                 icon("trash", id="2:3", ax=335, ay=60, component="Trash / Linear"),
             ]),
        node(id="3:0", name="Content", width=375, height=600, ay=100,
             layout={"mode": "vertical", "gap": 16, "padding": {"top": 16, "right": 16, "bottom": 16, "left": 16},
                     "mainAxis": "MIN", "crossAxis": "CENTER"},
             children=[
                 node(id="3:1", name="Cover", width=343, height=180, ay=116, imageFill=True, radius=12),
                 node(id="3:2", name="Save button", width=343, height=48, ay=312, radius=12,
                      fill={"color": "#2F6BFF"},
                      children=[text("Save", 16, id="3:3", color="#FFFFFF", ax=170, ay=326)]),
             ]),
        node(id="4:0", name="Bottom nav", width=375, height=72, ay=740, fill={"color": "#FFFFFF"},
             children=[icon("home", id="4:1", ax=40, ay=756), icon("profile", id="4:2", ax=300, ay=756)]),
    ])


def test_roles():
    root = annotate(screen())
    by_id = {n["id"]: n for n in _walk(root)}
    assert by_id["1:0"]["role"] == "status_bar"
    assert by_id["2:0"]["role"] == "app_bar"
    assert by_id["4:0"]["role"] == "bottom_nav"
    assert by_id["2:1"]["role"] == "icon"
    assert by_id["3:1"]["role"] == "image"
    assert by_id["2:2"]["role"] == "heading"
    assert by_id["3:2"]["role"] == "button"


def test_app_bar_spec():
    spec = build_spec(screen())
    bar = spec["app_bar"]
    assert bar["height"] == 56
    assert bar["title"]["content"] == "Edit spot"
    assert {i["side"] for i in bar["icons"]} == {"left", "right"}
    assert bar["background"] == "#FFFFFF"
    assert spec["bottom_nav"]["name"] == "Bottom nav"
    assert spec["screen"]["width"] == 375


def test_icons_and_tokens():
    spec = build_spec(screen(), {"2:1": "icons/arrow-left.svg"})
    names = {i["name"] for i in spec["icons"]}
    assert "Iconly / Arrow Left" in names and "home" in names
    assert spec["icons"][0]["count"] >= 1
    colours = {c["hex"] for c in spec["tokens"]["colors"]}
    assert "#2F6BFF" in colours and "#FFFFFF" in colours
    assert 12 in [r["value"] for r in spec["tokens"]["radii"]]
    assert 16 in [s["value"] for s in spec["tokens"]["spacing"]]


def test_regions_exclude_bars():
    spec = build_spec(screen())
    assert [r["name"] for r in spec["regions"]] == ["Content"]
    assert spec["regions"][0]["layout"]["gap"] == 16


def test_text_sizes():
    root = screen()
    assert classify(text("Title", 28), root)[0] == "title"
    assert classify(text("Label", 10), root)[0] == "caption"
    assert classify(text("Body", 14), root)[0] == "body"


def test_slim_layers():
    slim = slim_layers(annotate(screen()))
    assert slim["children"][1]["role"] == "app_bar"
    assert "fill" not in slim


def _walk(n):
    yield n
    for c in n.get("children") or []:
        yield from _walk(c)
