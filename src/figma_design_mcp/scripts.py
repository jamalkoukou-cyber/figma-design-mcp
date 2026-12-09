"""JavaScript run inside the Figma tab through the Plugin API (window.figma).

Each script is an async arrow function taking one JSON argument and returning
plain JSON; images come back base64 (PNG) or as SVG strings. Anything that can
fail in a known way returns {"error": "CODE"} instead of throwing.
"""

# Shared helpers pasted into the read scripts.
_PRELUDE = r"""
  const MIXED = (v) => (typeof v === 'symbol' ? 'MIXED' : v);
  const hex = (c) => '#' + [c.r, c.g, c.b].map((x) => Math.round(x * 255).toString(16).padStart(2, '0')).join('').toUpperCase();
  const solidFill = (fills) => {
    if (!Array.isArray(fills)) return MIXED(fills);
    const f = fills.find((p) => p.type === 'SOLID' && p.visible !== false);
    if (f) return { color: hex(f.color), opacity: f.opacity === undefined ? 1 : f.opacity };
    const g = fills.find((p) => p.visible !== false);
    return g ? { type: g.type } : null;
  };
  const toPNG = async (node, scale) => {
    const data = await node.exportAsync({ format: 'PNG', constraint: { type: 'SCALE', value: scale } });
    let bin = '';
    for (let i = 0; i < data.length; i += 0x8000) bin += String.fromCharCode.apply(null, data.subarray(i, i + 0x8000));
    return btoa(bin);
  };
"""

PROBE_JS = r"""async (id) => {
  if (typeof window.figma === 'undefined') return { error: 'NO_API' };
  const node = id ? await figma.getNodeByIdAsync(id) : null;
  return {
    api: true, file: figma.root.name, page: figma.currentPage.name,
    found: !!node, name: node ? node.name : null, type: node ? node.type : null,
    editable: typeof figma.createFrame === 'function',
  };
}"""

EXPORT_JS = r"""async ({ id, scale, format }) => {
  if (typeof window.figma === 'undefined') return { error: 'NO_API' };
  const node = await figma.getNodeByIdAsync(id);
  if (!node) return { error: 'NODE_NOT_FOUND', id };
  if (node.type === 'PAGE' || node.type === 'DOCUMENT') return { error: 'NOT_A_FRAME', type: node.type };
  if (typeof node.exportAsync !== 'function') return { error: 'NOT_EXPORTABLE', type: node.type };
  if (format === 'SVG') {
    const svg = await node.exportAsync({ format: 'SVG_STRING' });
    return { svg, name: node.name, type: node.type, width: node.width, height: node.height };
  }
  const data = await node.exportAsync({ format: 'PNG', constraint: { type: 'SCALE', value: scale } });
  let bin = '';
  for (let i = 0; i < data.length; i += 0x8000) bin += String.fromCharCode.apply(null, data.subarray(i, i + 0x8000));
  return { b64: btoa(bin), name: node.name, type: node.type, width: node.width, height: node.height };
}"""

# READ_JS walks the node tree and records everything the semantic pass needs:
# geometry relative to the frame, fills, strokes, radii, effects, auto-layout,
# text styling, component/variant names, and whether a subtree is pure vector
# (what makes an icon an icon).
READ_JS = r"""async ({ id, scale, iconMax, icons, images, maxDepth }) => {
  if (typeof window.figma === 'undefined') return { error: 'NO_API' };
""" + _PRELUDE + r"""
  const VECTORS = new Set(['VECTOR', 'BOOLEAN_OPERATION', 'ELLIPSE', 'RECTANGLE', 'LINE', 'STAR', 'POLYGON']);
  const WRAPPERS = new Set(['GROUP', 'FRAME', 'INSTANCE', 'COMPONENT']);
  const hasImageFill = (n) => 'fills' in n && Array.isArray(n.fills) && n.fills.some((f) => f.type === 'IMAGE' && f.visible !== false);
  const vectorOnly = (n) => {
    if (n.visible === false) return true;
    if (hasImageFill(n)) return false;
    if (VECTORS.has(n.type)) return true;
    if (!WRAPPERS.has(n.type)) return false;
    return !('children' in n) || n.children.every(vectorOnly);
  };

  const componentInfo = async (n) => {
    let m = null;
    try { m = n.getMainComponentAsync ? await n.getMainComponentAsync() : n.mainComponent; } catch (e) {}
    if (!m) return {};
    const set = m.parent && m.parent.type === 'COMPONENT_SET' ? m.parent : null;
    const props = {};
    try {
      for (const [k, v] of Object.entries(n.componentProperties || {})) props[k.split('#')[0]] = v.value;
    } catch (e) {}
    return {
      component: set ? set.name + ' / ' + m.name : m.name,
      set: set ? set.name : null, variant: set ? m.name : null,
      key: m.key || null, props,
    };
  };

  const root = await figma.getNodeByIdAsync(id);
  if (!root) return { error: 'NODE_NOT_FOUND', id };
  if (root.type === 'PAGE' || root.type === 'DOCUMENT') return { error: 'NOT_A_FRAME', type: root.type };
  const rootBox = root.absoluteBoundingBox;
  const assets = [];

  async function walk(n, depth, parentName) {
    const o = {
      id: n.id, name: n.name, type: n.type, depth, parent: parentName,
      visible: n.visible !== false, x: n.x, y: n.y, width: n.width, height: n.height,
    };
    const ab = n.absoluteBoundingBox;
    if (ab && rootBox) {
      o.ax = Math.round((ab.x - rootBox.x) * 100) / 100;
      o.ay = Math.round((ab.y - rootBox.y) * 100) / 100;
    }
    if ('opacity' in n && n.opacity !== 1) o.opacity = n.opacity;
    if ('fills' in n) o.fill = solidFill(n.fills);
    if (hasImageFill(n)) o.imageFill = true;
    if ('strokes' in n && Array.isArray(n.strokes) && n.strokes.length) {
      const s = solidFill(n.strokes);
      if (s) o.stroke = Object.assign({}, s, { weight: MIXED(n.strokeWeight) });
    }
    if ('cornerRadius' in n && n.cornerRadius !== 0) o.radius = MIXED(n.cornerRadius);
    if ('effects' in n && Array.isArray(n.effects) && n.effects.length)
      o.effects = n.effects.filter((e) => e.visible !== false).map((e) => ({
        type: e.type, radius: e.radius, offset: e.offset, color: e.color && hex(e.color),
      }));
    if ('layoutMode' in n && n.layoutMode !== 'NONE') {
      o.layout = {
        mode: n.layoutMode.toLowerCase(),
        padding: { top: n.paddingTop, right: n.paddingRight, bottom: n.paddingBottom, left: n.paddingLeft },
        gap: n.itemSpacing, mainAxis: n.primaryAxisAlignItems, crossAxis: n.counterAxisAlignItems,
      };
    }
    if (n.type === 'TEXT') {
      const fn = MIXED(n.fontName);
      const lh = MIXED(n.lineHeight);
      o.text = {
        content: n.characters,
        font: fn === 'MIXED' ? 'MIXED' : fn.family,
        style: fn === 'MIXED' ? 'MIXED' : fn.style,
        size: MIXED(n.fontSize), weight: MIXED(n.fontWeight),
        lineHeight: lh && lh.unit === 'PIXELS' ? lh.value : lh,
        letterSpacing: MIXED(n.letterSpacing), align: n.textAlignHorizontal,
        case: MIXED(n.textCase), color: solidFill(n.fills),
      };
    }
    if (n.type === 'INSTANCE' || n.type === 'COMPONENT') {
      const ci = await componentInfo(n);
      if (ci.component) {
        o.component = ci.component; o.componentSet = ci.set; o.variant = ci.variant; o.componentKey = ci.key;
        if (ci.props && Object.keys(ci.props).length) o.componentProps = ci.props;
      }
    }
    o.vectorOnly = vectorOnly(n);
    const biggest = Math.max(n.width, n.height);
    o.iconLike = o.vectorOnly && biggest <= iconMax && biggest > 0;

    // Export the pieces an implementer cannot rebuild from numbers alone:
    // icons as SVG, raster content as PNG.
    const exportable = typeof n.exportAsync === 'function' && o.visible;
    if (exportable && icons && o.iconLike && n.type !== 'TEXT') {
      try { assets.push({ id: n.id, name: n.name, component: o.component || null, kind: 'icon', format: 'svg', width: n.width, height: n.height, ax: o.ax, ay: o.ay, svg: await n.exportAsync({ format: 'SVG_STRING' }) }); o.asset = n.id; } catch (e) { o.assetError = String(e); }
    } else if (exportable && images && (o.imageFill || (n.type === 'INSTANCE' && !o.vectorOnly && depth <= 3))) {
      try { assets.push({ id: n.id, name: n.name, component: o.component || null, kind: o.imageFill ? 'image' : 'component', format: 'png', width: n.width, height: n.height, ax: o.ax, ay: o.ay, b64: await toPNG(n, scale) }); o.asset = n.id; } catch (e) { o.assetError = String(e); }
    }

    o.children = [];
    if ('children' in n && depth < maxDepth) {
      for (const c of n.children) o.children.push(await walk(c, depth + 1, n.name));
    } else if ('children' in n && n.children.length) {
      o.truncated = n.children.length;
    }
    return o;
  }

  const tree = await walk(root, 0, null);
  return { tree, assets, page: figma.currentPage.name, file: figma.root.name };
}"""

FIND_JS = r"""async ({ query, limit, thumbs, scale }) => {
  if (typeof window.figma === 'undefined') return { error: 'NO_API' };
""" + _PRELUDE + r"""
  await figma.loadAllPagesAsync();
  const norm = (s) => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  const words = norm(query || '').split(' ').filter((w) => w.length > 1);
  const out = [];
  for (const page of figma.root.children) {
    for (const n of page.children) {
      if (!['FRAME', 'COMPONENT', 'COMPONENT_SET', 'SECTION', 'INSTANCE'].includes(n.type)) continue;
      const name = norm(n.name);
      let score = 0;
      for (const w of words) {
        if (name.split(' ').includes(w)) score += 2;
        else if (name.includes(w)) score += 1;
      }
      out.push({ id: n.id, name: n.name, page: page.name, type: n.type, width: n.width, height: n.height, score });
    }
  }
  out.sort((a, b) => b.score - a.score || a.name.localeCompare(b.name));
  const top = out.slice(0, limit);
  for (const c of top.slice(0, thumbs)) {
    try { c.b64 = await toPNG(await figma.getNodeByIdAsync(c.id), scale); } catch (e) { c.thumbError = String(e); }
  }
  return { candidates: top, total: out.length, words };
}"""

# Components and variables of the file: the design system an agent should
# reuse instead of inventing values.
LIBRARY_JS = r"""async ({ query, limit, includeVariables }) => {
  if (typeof window.figma === 'undefined') return { error: 'NO_API' };
  await figma.loadAllPagesAsync();
  const norm = (s) => String(s || '').toLowerCase();
  const q = norm(query);
  const sets = [];
  const singles = [];
  for (const page of figma.root.children) {
    for (const n of page.findAllWithCriteria({ types: ['COMPONENT_SET', 'COMPONENT'] })) {
      if (n.parent && n.parent.type === 'COMPONENT_SET') continue;
      if (q && !norm(n.name).includes(q)) continue;
      const entry = { id: n.id, name: n.name, type: n.type, page: page.name, key: n.key || null, width: n.width, height: n.height };
      if (n.type === 'COMPONENT_SET') {
        entry.variants = n.children.map((c) => c.name);
        entry.properties = {};
        try {
          for (const [k, v] of Object.entries(n.componentPropertyDefinitions || {}))
            entry.properties[k.split('#')[0]] = { type: v.type, default: v.defaultValue, options: v.variantOptions || null };
        } catch (e) {}
        sets.push(entry);
      } else {
        singles.push(entry);
      }
    }
  }
  const components = sets.concat(singles).slice(0, limit);
  const out = { components, total: sets.length + singles.length };
  if (includeVariables) {
    const vars = [];
    try {
      const collections = await figma.variables.getLocalVariableCollectionsAsync();
      for (const col of collections) {
        const modes = col.modes.map((m) => m.name);
        for (const vid of col.variableIds) {
          const v = await figma.variables.getVariableByIdAsync(vid);
          if (!v) continue;
          const values = {};
          for (const m of col.modes) {
            const raw = v.valuesByMode[m.modeId];
            values[m.name] = raw && raw.r !== undefined
              ? '#' + [raw.r, raw.g, raw.b].map((x) => Math.round(x * 255).toString(16).padStart(2, '0')).join('').toUpperCase()
              : raw;
          }
          vars.push({ collection: col.name, name: v.name, type: v.resolvedType, modes, values });
        }
      }
    } catch (e) { out.variablesError = String(e); }
    out.variables = vars;
    const styles = { text: [], color: [], effect: [] };
    try {
      for (const s of await figma.getLocalTextStylesAsync())
        styles.text.push({ name: s.name, font: s.fontName.family, style: s.fontName.style, size: s.fontSize });
      for (const s of await figma.getLocalPaintStylesAsync()) {
        const p = s.paints && s.paints[0];
        styles.color.push({ name: s.name, color: p && p.color
          ? '#' + [p.color.r, p.color.g, p.color.b].map((x) => Math.round(x * 255).toString(16).padStart(2, '0')).join('').toUpperCase()
          : (p && p.type) || null });
      }
      for (const s of await figma.getLocalEffectStylesAsync()) styles.effect.push({ name: s.name });
    } catch (e) { out.stylesError = String(e); }
    out.styles = styles;
  }
  return out;
}"""


# ---------------------------------------------------------------- writing ---

# Helpers in scope for every write: colours, frames, text, shapes, icons and
# design-system instances. They exist so an agent can build a screen without
# knowing the Plugin API's traps (fonts must be loaded, FIXED axes clip, ...).
_WRITE_HELPERS = r"""
  const hex2rgb = (value) => {
    const s = String(value).replace('#', '').trim();
    const n = s.length === 3 ? s.split('').map((c) => c + c).join('') : s.slice(0, 6);
    return { r: parseInt(n.slice(0, 2), 16) / 255, g: parseInt(n.slice(2, 4), 16) / 255, b: parseInt(n.slice(4, 6), 16) / 255 };
  };
  const created = [];
  const track = (n) => { created.push({ id: n.id, name: n.name, type: n.type }); return n; };
  const pad = (v) => (typeof v === 'number' ? { top: v, right: v, bottom: v, left: v } : (v || {}));

  const h = {
    rgb: hex2rgb,
    fill: (color, opacity) => [{ type: 'SOLID', color: hex2rgb(color), opacity: opacity === undefined ? 1 : opacity }],
    loadFont: async (family, style) => { await figma.loadFontAsync({ family, style }); return { family, style }; },
    frame: (o) => {
      o = o || {};
      const f = figma.createFrame();
      if (o.name) f.name = o.name;
      if (o.layout) {
        const l = o.layout;
        f.layoutMode = String(l.mode || 'vertical').toUpperCase();
        const p = pad(l.padding);
        if (p.top !== undefined) f.paddingTop = p.top;
        if (p.right !== undefined) f.paddingRight = p.right;
        if (p.bottom !== undefined) f.paddingBottom = p.bottom;
        if (p.left !== undefined) f.paddingLeft = p.left;
        if (l.gap !== undefined) f.itemSpacing = l.gap;
        if (l.main) f.primaryAxisAlignItems = l.main;
        if (l.cross) f.counterAxisAlignItems = l.cross;
        if (l.wrap) f.layoutWrap = 'WRAP';
        // Hug on both axes unless a size was given: a FIXED axis with no size
        // keeps Figma's default 100px and clips the content.
        const vertical = f.layoutMode === 'VERTICAL';
        f.primaryAxisSizingMode = 'AUTO';
        f.counterAxisSizingMode = 'AUTO';
        if (l.hug === false) f.primaryAxisSizingMode = 'FIXED';
        if (l.hugCross === false) f.counterAxisSizingMode = 'FIXED';
        if (o.width !== undefined) f[vertical ? 'counterAxisSizingMode' : 'primaryAxisSizingMode'] = 'FIXED';
        if (o.height !== undefined) f[vertical ? 'primaryAxisSizingMode' : 'counterAxisSizingMode'] = 'FIXED';
      }
      if (o.width !== undefined || o.height !== undefined) f.resize(o.width || f.width, o.height || f.height);
      if (o.fill) f.fills = h.fill(o.fill, o.fillOpacity);
      if (o.fill === null) f.fills = [];
      if (o.stroke) { f.strokes = h.fill(o.stroke); f.strokeWeight = o.strokeWeight === undefined ? 1 : o.strokeWeight; }
      if (o.radius !== undefined) f.cornerRadius = o.radius;
      if (o.clip !== undefined) f.clipsContent = !!o.clip;
      if (o.shadow) f.effects = [{ type: 'DROP_SHADOW', color: Object.assign({ a: o.shadow.opacity === undefined ? 0.12 : o.shadow.opacity }, hex2rgb(o.shadow.color || '#000000')), offset: { x: o.shadow.x || 0, y: o.shadow.y === undefined ? 2 : o.shadow.y }, radius: o.shadow.blur === undefined ? 8 : o.shadow.blur, spread: o.shadow.spread || 0, visible: true, blendMode: 'NORMAL' }];
      if (o.x !== undefined) f.x = o.x;
      if (o.y !== undefined) f.y = o.y;
      if (o.parent) o.parent.appendChild(f);
      return track(f);
    },
    text: async (chars, o) => {
      o = o || {};
      const family = o.family || 'Inter';
      const style = o.style || 'Regular';
      await figma.loadFontAsync({ family, style });
      const t = figma.createText();
      t.fontName = { family, style };
      if (o.size) t.fontSize = o.size;
      t.characters = String(chars === undefined || chars === null ? '' : chars);
      if (o.name) t.name = o.name;
      if (o.color) t.fills = h.fill(o.color);
      if (o.lineHeight) t.lineHeight = { unit: 'PIXELS', value: o.lineHeight };
      if (o.letterSpacing !== undefined) t.letterSpacing = { unit: 'PERCENT', value: o.letterSpacing };
      if (o.align) t.textAlignHorizontal = o.align;
      if (o.case) t.textCase = o.case;
      if (o.width) { t.textAutoResize = 'HEIGHT'; t.resize(o.width, t.height); }
      if (o.parent) o.parent.appendChild(t);
      return track(t);
    },
    rect: (o) => {
      o = o || {};
      const r = figma.createRectangle();
      if (o.name) r.name = o.name;
      r.resize(o.width || 100, o.height || 100);
      if (o.fill) r.fills = h.fill(o.fill, o.fillOpacity); else if (o.fill === null) r.fills = [];
      if (o.stroke) { r.strokes = h.fill(o.stroke); r.strokeWeight = o.strokeWeight === undefined ? 1 : o.strokeWeight; }
      if (o.radius !== undefined) r.cornerRadius = o.radius;
      if (o.parent) o.parent.appendChild(r);
      return track(r);
    },
    ellipse: (o) => {
      o = o || {};
      const e = figma.createEllipse();
      if (o.name) e.name = o.name;
      e.resize(o.width || 24, o.height || o.width || 24);
      if (o.fill) e.fills = h.fill(o.fill, o.fillOpacity);
      if (o.parent) o.parent.appendChild(e);
      return track(e);
    },
    // h.icon('<svg .../>', {size, color, name}) -> a frame-free vector group.
    icon: (svg, o) => {
      o = o || {};
      const n = figma.createNodeFromSvg(String(svg));
      n.name = o.name || 'icon';
      if (o.size) n.resize(o.size, o.size);
      if (o.color) {
        const paint = h.fill(o.color);
        const paintAll = (x) => {
          if ('fills' in x && Array.isArray(x.fills) && x.fills.length) x.fills = paint;
          if ('strokes' in x && Array.isArray(x.strokes) && x.strokes.length) x.strokes = paint;
          if ('children' in x) x.children.forEach(paintAll);
        };
        paintAll(n);
      }
      if (o.parent) o.parent.appendChild(n);
      return track(n);
    },
    // h.instance('Button / Primary', {props:{Label:'Save'}}) -> an instance of
    // a component already in this file, by set/variant name or plain name.
    instance: async (name, o) => {
      o = o || {};
      await figma.loadAllPagesAsync();
      const wanted = String(name).split('/').map((s) => s.trim());
      const setName = wanted.length > 1 ? wanted[0] : null;
      const leaf = wanted[wanted.length - 1];
      let match = null;
      for (const page of figma.root.children) {
        for (const n of page.findAllWithCriteria({ types: ['COMPONENT_SET', 'COMPONENT'] })) {
          if (n.type === 'COMPONENT_SET' && n.name === (setName || leaf)) {
            match = setName ? (n.children.find((c) => c.name === leaf) || n.defaultVariant) : n.defaultVariant;
          } else if (n.type === 'COMPONENT' && n.name === leaf && !(n.parent && n.parent.type === 'COMPONENT_SET')) {
            match = n;
          }
          if (match) break;
        }
        if (match) break;
      }
      if (!match) throw new Error('COMPONENT_NOT_FOUND: ' + name);
      const inst = match.createInstance();
      if (o.name) inst.name = o.name;
      if (o.width || o.height) inst.resize(o.width || inst.width, o.height || inst.height);
      if (o.props) {
        const defs = inst.componentProperties || {};
        const payload = {};
        for (const [k, v] of Object.entries(o.props)) {
          const full = Object.keys(defs).find((d) => d === k || d.split('#')[0] === k);
          if (full) payload[full] = v;
        }
        if (Object.keys(payload).length) inst.setProperties(payload);
      }
      if (o.parent) o.parent.appendChild(inst);
      return track(inst);
    },
    rightOf: (page) => {
      let right = 0;
      for (const n of (page || figma.currentPage).children) right = Math.max(right, n.x + n.width);
      return right;
    },
    fillW: (n) => { if (n.type === 'TEXT') n.textAutoResize = 'HEIGHT'; n.layoutSizingHorizontal = 'FILL'; return n; },
    fillH: (n) => { n.layoutSizingVertical = 'FILL'; return n; },
    byId: (id) => figma.getNodeByIdAsync(id),
    node: (n) => track(n),
  };
"""

_WRITE_OPEN = r"""async ({ pageName, label, checkpoint, spec, target }) => {
  if (typeof window.figma === 'undefined') return { error: 'NO_API' };
""" + _WRITE_HELPERS + r"""
  let page = figma.currentPage;
  if (pageName) {
    await figma.loadAllPagesAsync();
    page = figma.root.children.find((p) => p.name === pageName);
    if (!page) { page = figma.createPage(); page.name = pageName; }
    await figma.setCurrentPageAsync(page);
  }
  // Restore point taken BEFORE anything is touched: a bad write is always one
  // "restore this version" away from being undone.
  let checkpointSaved = false;
  if (checkpoint) {
    try { await figma.saveVersionHistoryAsync('before: ' + label); checkpointSaved = true; } catch (e) {}
  }
  let result = null;
  try {
    result = await (async () => {
"""

_WRITE_CLOSE = r"""
    })();
  } catch (e) {
    return { error: 'SCRIPT_FAILED', detail: String((e && e.stack) || e), created, page: page.name, checkpoint: checkpointSaved };
  }
  let saved = true;
  try { await figma.saveVersionHistoryAsync(label); } catch (e) { saved = false; }
  if (result === undefined) result = null;
  return { result, created, page: page.name, saved, checkpoint: checkpointSaved };
}"""


def apply_js(code: str) -> str:
    """Wrap caller JS so `figma` and the `h` helpers are in scope."""
    return _WRITE_OPEN + code + _WRITE_CLOSE


# The declarative builder: the same helpers, driven by a JSON spec so an agent
# can describe a screen instead of writing JavaScript.
_BUILD_BODY = r"""
      const build = async (node, parent) => {
        if (!node) return null;
        const t = String(node.type || 'frame').toLowerCase();
        const common = Object.assign({}, node, { parent });
        let made;
        if (t === 'text') {
          made = await h.text(node.text === undefined ? node.characters : node.text, Object.assign({}, node.font || {}, {
            name: node.name, color: node.color, align: node.align, width: node.width, parent,
          }));
        } else if (t === 'rect' || t === 'rectangle') {
          made = h.rect(common);
        } else if (t === 'ellipse' || t === 'circle') {
          made = h.ellipse(common);
        } else if (t === 'icon' || t === 'svg') {
          made = h.icon(node.svg, { name: node.name, size: node.size || node.width, color: node.color, parent });
        } else if (t === 'instance' || t === 'component') {
          made = await h.instance(node.component || node.name, { name: node.name, props: node.props, width: node.width, height: node.height, parent });
        } else if (t === 'spacer') {
          made = h.frame({ name: node.name || 'spacer', width: node.width || 1, height: node.height || 1, fill: null, parent });
        } else {
          made = h.frame(common);
          for (const child of node.children || []) await build(child, made);
        }
        if (node.grow === true || node.fillWidth) h.fillW(made);
        if (node.fillHeight) h.fillH(made);
        if (node.absolute && parent) { made.layoutPositioning = 'ABSOLUTE'; if (node.x !== undefined) made.x = node.x; if (node.y !== undefined) made.y = node.y; }
        if (node.opacity !== undefined) made.opacity = node.opacity;
        return made;
      };

      let parent = null;
      if (target) {
        parent = await figma.getNodeByIdAsync(target);
        if (!parent) throw new Error('TARGET_NOT_FOUND: ' + target);
      }
      const roots = Array.isArray(spec) ? spec : [spec];
      const out = [];
      let x = parent ? 0 : (spec.x !== undefined ? spec.x : h.rightOf(page) + 200);
      for (const r of roots) {
        const node = await build(r, parent);
        if (!parent) { node.x = x; node.y = r.y === undefined ? 0 : r.y; x += node.width + 80; }
        out.push({ id: node.id, name: node.name, type: node.type, width: node.width, height: node.height });
      }
      figma.currentPage.selection = [];
      return out;
"""

BUILD_JS = _WRITE_OPEN + _BUILD_BODY + _WRITE_CLOSE
