// The in-page half of ui-gate.mjs, which installs it before the app's own scripts. Exposes window.__uiGate.
(() => {
  if (window.__uiGate) return;

  const shifts = [];
  // `hadRecentInput` is ignored: it is only read before `act`, when there was no input, and phone emulation sets it anyway.
  const record = (entries) => { for (const e of entries) shifts.push({ value: e.value, time: e.startTime }); };
  const observer = new PerformanceObserver((list) => record(list.getEntries()));
  observer.observe({ type: 'layout-shift', buffered: true });

  const CONTROLS = 'a[href], button, input:not([type=hidden]), select, textarea, summary, [tabindex]:not([tabindex^="-"]):not([role]), ' +
    '[role=button], [role=link], [role=tab], [role=switch], [role=checkbox], [role=radio], [role=menuitem], [role=menuitemcheckbox], [role=menuitemradio], [role=option], ' +
    '[role=slider], [role=spinbutton], [role=combobox], [role=listbox]';
  const NATIVE = 'a, button, input, select, textarea, summary';
  const TOGGLES = 'input[type=checkbox], input[type=radio], input[type=file], [role=checkbox], [role=radio], [role=switch]';
  const DISABLED = ':disabled, [aria-disabled=true]';
  const DIALOGS = 'dialog, [role=dialog], [role=alertdialog]';
  const COMPOSITES = '[role=tablist], [role=menu], [role=menubar], [role=listbox], [role=radiogroup], [role=grid], [role=treegrid], [role=tree], [role=toolbar], [role=group]';
  // These keep document.activeElement while Tab moves between their inner parts.
  const COMPOUND = 'iframe, embed, object, video, audio, input';

  // Tree helpers that cross open shadow roots.
  const parentOf = (n) => n.assignedSlot ?? n.parentElement ?? (n.getRootNode() instanceof ShadowRoot ? n.getRootNode().host : null);
  function* chain(n) { for (; n; n = parentOf(n)) yield n; }
  const near = (el, selector) => { for (const a of chain(el)) if (a.matches(selector)) return a; return null; };
  const within = (outer, inner) => { for (const a of chain(inner)) if (a === outer) return true; return false; };
  const roots = () => {
    const found = [document];
    for (let i = 0; i < found.length; i += 1) for (const el of found[i].querySelectorAll('*')) if (el.shadowRoot) found.push(el.shadowRoot);
    return found;
  };
  const all = (selector) => roots().flatMap((root) => [...root.querySelectorAll(selector)]);
  const hitAt = (x, y) => {
    let hit = document.elementFromPoint(x, y);
    for (let inner; hit?.shadowRoot && (inner = hit.shadowRoot.elementFromPoint(x, y)) && inner !== hit;) hit = inner;
    return hit;
  };
  const active = () => { let el = document.activeElement; while (el?.shadowRoot?.activeElement) el = el.shadowRoot.activeElement; return el; };

  const page = () => document.documentElement;
  const css = (el, pseudo) => getComputedStyle(el, pseudo);
  const visible = (el) => el.checkVisibility({ visibilityProperty: true });
  const alpha = (color) => (color === 'transparent' ? 0 : Number(color.match(/^rgba\(.*,\s*([\d.]+)\)$/)?.[1] ?? color.match(/\/\s*([\d.]+)\s*\)$/)?.[1] ?? 1));
  const describe = (el) => {
    const label = (el.getAttribute('aria-label') || el.innerText || el.textContent || el.name || '').trim().replace(/\s+/g, ' ').slice(0, 40);
    const mark = el.id ? `#${el.id}` : el.classList?.[0] ? `.${el.classList[0]}` : '';
    return `<${el.localName}${mark}>${label && ` "${label}"`}`;
  };
  // The sticky or fixed bar `el` belongs to. Page content is meant to pass under it.
  const barOf = (el) => { for (const a of chain(el)) if (['fixed', 'sticky'].includes(css(a).position)) return a; return null; };
  // Everything outside `el` is hidden from the user, as dialog libraries do instead of setting aria-modal.
  const alone = (el) => {
    const others = [...document.body.children].filter((c) => !within(c, el) && visible(c) && c.offsetWidth > 1 && c.offsetHeight > 1);
    return others.length > 0 && others.every((c) => c.matches('[aria-hidden=true], [inert]'));
  };
  // The open modal, menu or popover `el` belongs to. A dialog that leaves the page usable, like a cookie banner, is not
  // one unless an expanded button opened it.
  const overlayOf = (el) => {
    for (const a of el ? chain(el) : []) {
      if (a.matches(':modal, :popover-open')) return a;
      const kind = a.matches('[role=menu], [role=listbox], [role=tooltip], [aria-modal=true]') ||
        (a.matches(DIALOGS) && ((a.id && all('[aria-expanded=true][aria-controls]').some((b) => b.getAttribute('aria-controls') === a.id)) || alone(a)));
      if (kind) for (const p of chain(a)) if (['fixed', 'absolute'].includes(css(p).position)) return a;
    }
    return null;
  };

  // Centers `el` by scrolling only what a user can scroll. scrollIntoView also moves overflow: hidden boxes, which then
  // stay shifted for every later check.
  const reveal = (el) => {
    for (const a of chain(parentOf(el))) {
      if (a === document.body || a === page() || !/auto|scroll/.test(css(a).overflow)) continue;
      const r = el.getBoundingClientRect(), b = a.getBoundingClientRect();
      a.scrollTo({ left: a.scrollLeft + r.left + r.width / 2 - b.left - b.width / 2, top: a.scrollTop + r.top + r.height / 2 - b.top - b.height / 2, behavior: 'instant' });
    }
    const r = el.getBoundingClientRect();
    scrollBy({ top: r.top + r.height / 2 - page().clientHeight / 2, behavior: 'instant' });
  };

  // A wrapped inline link is judged on its first line; an inline link around an image is as big as the image.
  const rectOf = (el) => {
    const box = el.getBoundingClientRect();
    if (css(el).display !== 'inline') return box;
    const parts = [...el.querySelectorAll('*')].filter((c) => c.matches('img, svg, picture, video, canvas') || !css(c).display.startsWith('inline'));
    const rects = [el.getClientRects()[0] ?? box, ...parts.map((c) => c.getBoundingClientRect())];
    const left = Math.min(...rects.map((r) => r.left)), top = Math.min(...rects.map((r) => r.top));
    return new DOMRect(left, top, Math.max(...rects.map((r) => r.right)) - left, Math.max(...rects.map((r) => r.bottom)) - top);
  };
  // Focusable but not on screen, like a skip link before it gets focus.
  const parked = (el, r = rectOf(el)) => {
    if (r.width <= 1 || r.height <= 1) return true;
    const fixed = [...chain(el)].some((a) => css(a).position === 'fixed');
    const x = fixed ? 0 : scrollX, y = fixed ? 0 : scrollY;
    return r.right + x <= 0 || r.bottom + y <= 0 || (fixed && (r.left >= page().clientWidth || r.top >= page().clientHeight));
  };
  // Libraries place empty focusable sentinels around dialogs to loop Tab.
  const focusGuard = (el) => !el.matches(NATIVE) && !(el.innerText ?? '').trim() && !el.getAttribute('aria-label') && (css(el).opacity === '0' || parked(el));
  // A focusable scroll area or a wrapper around other controls is a region, not something to press.
  const region = (el) => !el.matches(NATIVE) && !el.hasAttribute('role') &&
    (el.querySelector(CONTROLS) || ((el.scrollWidth > el.clientWidth || el.scrollHeight > el.clientHeight) && /auto|scroll/.test(css(el).overflow)));

  // Controls a person can use right now: nothing hidden, inert or behind an open modal.
  const controls = () => {
    // Closed modals often stay in the page, transparent or moved off-screen.
    const shown = (el) => { const r = el.getBoundingClientRect(); return el.checkVisibility({ visibilityProperty: true, opacityProperty: true }) && !(r.width > 1 && r.height > 1 && parked(el, r)); };
    const modal = all('dialog, [aria-modal=true]').filter((el) => (el.matches(':modal') || el.getAttribute('aria-modal') === 'true') && shown(el)).pop();
    const above = (el) => { const o = overlayOf(el); return o && modal.compareDocumentPosition(o) & Node.DOCUMENT_POSITION_FOLLOWING; };
    const usable = (el) => visible(el) && (el.tabIndex >= 0 || el.checkVisibility({ opacityProperty: true })); // seen or focusable
    return all(CONTROLS).filter((el) => usable(el) && !near(el, '[aria-hidden=true], [inert]') && !focusGuard(el) && !region(el) && (!modal || within(modal, el) || above(el)));
  };
  const inMenu = () => !!near(active() ?? document.body, '[role=menu], [role=listbox]');
  // An open menu or modal has taken over: nothing outside it can be used.
  const overlaid = () => { const usable = controls(); return inMenu() || (usable.length > 0 && usable.every(overlayOf)); };
  // A checkbox or radio is as large as the label that toggles it.
  const targetOf = (el) => [el, ...(el.matches(TOGGLES) ? el.labels ?? [] : [])]
    .map((box) => ({ box, r: rectOf(box) })).sort((a, b) => Math.min(b.r.width, b.r.height) - Math.min(a.r.width, a.r.height))[0].box;

  // WCAG's inline exception: a text link in a sentence, in any script. A link alone in its block, or in a footer or nav, is standalone.
  const inSentence = (el) => {
    const block = el.matches('a') && css(el).display === 'inline' && near(el, 'p, li, blockquote, dd, figcaption, label');
    if (!block || near(el, 'footer, nav, [role=contentinfo], [role=navigation]')) return false;
    const copy = block.cloneNode(true);
    copy.querySelectorAll('a, button').forEach((a) => a.remove());
    const words = [...new Intl.Segmenter(undefined, { granularity: 'word' }).segment(copy.textContent)].filter((w) => w.isWordLike && /\p{L}/u.test(w.segment)).length;
    return words >= 2 || (words === 1 && /[.!?…。！？]["'”’)]*$/u.test(block.textContent.trim())); // "See details."
  };

  // The first corner or edge midpoint of `box` that belongs to something else. Rounded corners pull the point inward.
  // `focusing` accepts a control that is only partly scrolled into view, which is the browser's doing. `overlays` counts
  // open menus and dialogs as covering too.
  const covered = (el, box = el, { focusing = false, overlays = false } = {}) => {
    const r = rectOf(box), style = css(box), half = Math.min(r.width, r.height) / 2;
    const radius = Math.max(...['TopLeft', 'TopRight', 'BottomLeft', 'BottomRight'].map((c) => {
      const v = style[`border${c}Radius`];
      return Math.min(half, v.includes('%') ? (parseFloat(v) / 50) * half : parseFloat(v) || 0);
    }));
    const inset = Math.min(half, 2 + radius * 0.3), edge = Math.min(half, 2), midX = r.left + r.width / 2, midY = r.top + r.height / 2;
    const points = {
      'top left': [r.left + inset, r.top + inset], 'top right': [r.right - inset, r.top + inset],
      'bottom left': [r.left + inset, r.bottom - inset], 'bottom right': [r.right - inset, r.bottom - inset],
      top: [midX, r.top + edge], bottom: [midX, r.bottom - edge], left: [r.left + edge, midY], right: [r.right - edge, midY],
    };
    for (const [where, [x, y]] of Object.entries(points)) {
      if (r.height > page().clientHeight && (y < 0 || y > page().clientHeight)) continue; // taller than the screen
      const hit = hitAt(x, y);
      if (!hit && focusing) continue;
      if (!hit) return { by: null, text: `${where} is off-screen` };
      if (within(box, hit) || within(el, hit) || near(hit, 'label')?.control === el) continue;
      const overlay = overlayOf(hit);
      if (overlay && !overlays && !within(overlay, el)) continue; // an open menu or dialog is meant to cover controls
      const other = near(hit, CONTROLS), o = other && rectOf(other);
      if (o && o.left >= r.left && o.right <= r.right && o.top >= r.top && o.bottom <= r.bottom && o.width * o.height < (r.width * r.height) / 2) continue; // a button inside a card link
      return { by: hit, text: `${where} is covered by ${describe(hit)}` };
    }
    return null;
  };

  const linesOf = (node) => { const range = document.createRange(); range.selectNodeContents(node); return [...range.getClientRects()]; };
  // Glyphs fill about the middle 60% of a line box, so a tight line height alone never counts as a collision or a cut.
  const glyphs = (r) => ({ left: r.left, right: r.right, top: r.top + r.height * 0.2, bottom: r.bottom - r.height * 0.2 });

  // Every line of text, measured from the top of the page, and how much of it an ancestor hides for good.
  const textLines = () => {
    const cache = new Map(), lines = [];
    const narrow = ([a, b], [c, d]) => [Math.max(a, c), Math.min(b, d)];
    // Per axis: the boxes that hide text, how far scroll areas inside them can still move it, and where an ellipsis or
    // line clamp ends it on purpose.
    const boundsOf = (el) => {
      if (cache.has(el)) return cache.get(el);
      const axis = () => ({ limits: [], back: 0, ahead: 0, port: [-Infinity, Infinity], trim: [-Infinity, Infinity] });
      const x = axis(), y = axis();
      let escaped = false;
      for (const a of chain(el)) {
        const s = css(a), b = a.getBoundingClientRect();
        if (escaped && s.position === 'static' && s.transform === 'none') continue; // absolute children escape static clips
        const visit = (ax, overflow, soft, box, scrolled, room) => {
          if (/auto|scroll/.test(overflow)) { ax.back += scrolled; ax.ahead += room - scrolled; ax.port = box; }
          else if (overflow !== 'visible' && soft) ax.trim = narrow(ax.trim, box);
          else if (overflow !== 'visible') ax.limits.push({ span: narrow(ax.port, box), back: ax.back, ahead: ax.ahead, trim: ax.trim, by: a });
        };
        if (a === document.body || a === page()) {
          if (/hidden|clip/.test(s.overflowX)) visit(x, s.overflowX, false, [0, page().clientWidth], 0, 0);
        } else if (s.display !== 'inline') {
          const roomX = a.scrollWidth - a.clientWidth;
          visit(x, s.overflowX, s.textOverflow !== 'clip', [b.left, b.right], a.scrollLeft + (s.direction === 'rtl' ? roomX : 0), roomX);
          visit(y, s.overflowY, s.webkitLineClamp !== 'none', [b.top, b.bottom], a.scrollTop, a.scrollHeight - a.clientHeight);
        }
        if (s.position === 'fixed') break;
        escaped = s.position === 'absolute';
      }
      const gone = [...x.limits, ...y.limits].some(({ span }) => span[1] - span[0] <= 1); // for screen readers only, or collapsed
      cache.set(el, { x, y, gone, bar: barOf(el), overlay: overlayOf(el) });
      return cache.get(el);
    };
    // How much of start-end stays hidden however far the user scrolls, by which box, and whether any of it shows.
    const measure = ({ limits, trim }, start, end) => {
      let lost = 0, by = null;
      for (const l of limits) {
        const from = Math.max(start, l.trim[0]), to = Math.min(end, l.trim[1]), [lo, hi] = l.span;
        const out = to <= from ? 0 : Math.max(to - l.ahead - hi, lo - from - l.back, to - from - (hi - lo));
        if (out > lost) { lost = out; by = l.by; }
      }
      return { lost, by, shows: Math.min(end, trim[1]) - Math.max(start, trim[0]) - lost > 1 };
    };
    for (const root of roots()) {
      const walker = document.createTreeWalker(root === document ? document.body : root, NodeFilter.SHOW_TEXT);
      for (let node; (node = walker.nextNode());) {
        const el = parentOf(node);
        if (!node.data.trim() || !el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
        const style = css(el);
        if (alpha(style.color) === 0 && style.webkitBackgroundClip !== 'text') continue;
        const { x, y, gone, bar, overlay } = boundsOf(el);
        if (gone) continue;
        linesOf(node).forEach((r, index) => {
          if (r.width < 1 || r.height < 1) return;
          const g = glyphs(r), across = measure(x, g.left, g.right), down = measure(y, g.top, g.bottom), worst = across.lost > down.lost ? across : down;
          lines.push({ node, index, el, bar, overlay, ...g, lost: worst.lost, by: worst.by, painted: across.shows && down.shows });
        });
      }
    }
    return lines;
  };

  // Text partly shown and partly cut away. Text hidden as a whole, like a closed panel, is not a defect.
  const slicedText = (lines) => [...Map.groupBy(lines, (l) => l.node).values()]
    .filter((group) => group.some((l) => l.painted)).flatMap((group) => group.find((l) => l.lost > 1.5) ?? []);

  const contains = (el, x, y) => { const r = el.getBoundingClientRect(); return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom; };
  // No scroll area or clip hides what `el` paints at this point.
  const unclipped = (el, x, y) => {
    let escaped = false;
    for (const a of chain(el)) {
      const s = css(a);
      if (escaped && s.position === 'static' && s.transform === 'none') continue;
      const r = a.getBoundingClientRect(), root = a === document.body || a === page();
      if (!root && s.display !== 'inline' && ((s.overflowX !== 'visible' && (x < r.left || x > r.right)) || (s.overflowY !== 'visible' && (y < r.top || y > r.bottom)))) return false;
      if (s.clipPath !== 'none' && !contains(a, x, y)) return false;
      if (s.position === 'fixed') break;
      escaped = s.position === 'absolute';
    }
    return true;
  };
  const opaque = (el) => { const s = css(el); return s.opacity === '1' && (alpha(s.backgroundColor) > 0.95 || s.backgroundImage !== 'none' || el.matches('img, video, canvas')); };
  const meet = (a, b) => {
    const m = { left: Math.max(a.left, b.left), right: Math.min(a.right, b.right), top: Math.max(a.top, b.top), bottom: Math.min(a.bottom, b.bottom) };
    return m.right - m.left > 2 && m.bottom - m.top > 2 ? m : null;
  };
  // Pairs of unrelated text that collide. Layout suggests a pair; scrolling to it and hit-testing confirms both are painted there.
  const collisions = (lines) => {
    const shown = lines.filter((l) => l.painted).sort((a, b) => a.top - b.top), found = [], seen = new Map();
    for (let i = 0; i < shown.length && found.length < 30; i += 1) {
      const a = shown[i];
      for (let j = i + 1; j < shown.length && shown[j].top < a.bottom - 2; j += 1) {
        const b = shown[j];
        if (!meet(a, b) || a.bar !== b.bar || a.overlay !== b.overlay || within(a.el, b.el) || within(b.el, a.el) || seen.get(a.el)?.has(b.el)) continue;
        reveal(b.el);
        const m = meet(glyphs(linesOf(a.node)[a.index]), glyphs(linesOf(b.node)[b.index]));
        if (!m) continue;
        const x = (m.left + m.right) / 2, y = (m.top + m.bottom) / 2, stack = document.elementsFromPoint(x, y);
        // Text that spills out of its own box is painted but never listed, so it takes the place of its closest listed parent.
        const depth = (el) => {
          const own = stack.findIndex((s) => s === el || (s.shadowRoot && within(s, el)));
          return own >= 0 || contains(el, x, y) || !unclipped(el, x, y) ? own : stack.findIndex((s) => within(s, el));
        };
        const da = depth(a.el), db = depth(b.el);
        if (da < 0 || db < 0) continue;
        const [upper, lower] = da <= db ? [a.el, b.el] : [b.el, a.el];
        const lid = stack.slice(0, Math.max(da, db)).some((s) => opaque(s) && !within(s, lower));
        seen.set(a.el, (seen.get(a.el) ?? new Set()).add(b.el));
        found.push([lid ? 'hides' : 'overlaps', upper, lower]);
      }
    }
    return found;
  };
  // Text under a fixed or sticky bar that no scrolling can bring out: behind the top bar with the page scrolled up, or
  // behind the bottom bar with it scrolled down.
  const buried = (lines) => {
    if (overlaid()) return [];
    const found = new Map(), body = lines.filter((l) => l.painted && !l.bar && !l.overlay), bars = lines.filter((l) => l.painted && l.bar && !l.overlay);
    const { clientWidth: w, clientHeight: h } = page();
    const panes = all('body *').filter((el) => el.scrollHeight > el.clientHeight && /auto|scroll/.test(css(el).overflowY));
    for (const end of ['bottom', 'top']) {
      for (const pane of [...panes, window]) pane.scrollTo({ top: end === 'top' ? 0 : 1e7, behavior: 'instant' });
      const rectNow = (l) => linesOf(l.node)[l.index], barLines = bars.map((l) => ({ ...l, now: rectNow(l) })).filter((l) => l.now);
      for (const l of body) {
        const r = found.has(l.el) ? null : rectNow(l), y = r && r.top + r.height / 2;
        if (!r || y < 0 || y > h) continue;
        let bar = barLines.find((b) => meet(glyphs(b.now), glyphs(r)))?.bar;
        for (const x of [r.left + 2, r.left + r.width / 2, r.right - 2]) {
          const stack = document.elementsFromPoint(x, y), own = stack.findIndex((s) => within(s, l.el));
          bar ??= stack.slice(0, Math.max(own, 0)).filter((s) => { const c = css(s); return Number(c.opacity) >= 0.5 && (alpha(c.backgroundColor) >= 0.5 || c.backgroundImage !== 'none' || s.matches('img, video, canvas')); })
            .map(barOf).find((b) => b && !within(b, l.el) && !overlayOf(b));
        }
        const b = bar?.getBoundingClientRect();
        if (!b || (b.width > w * 0.95 && b.height > h * 0.95)) continue; // a full-screen layer is a texture or backdrop
        if ((end === 'top' ? b.top : h - b.bottom) < r.height) found.set(l.el, bar);
      }
    }
    return [...found].map(([el, bar]) => ['hides', bar, el]);
  };

  // Indexes of the waivers whose rule and selector match. ui-gate.mjs checks their state.
  const matching = (waivers, rule, ...els) => waivers.flatMap((w, i) => (w.rule === rule && w.selector && els.some((el) => el && near(el, w.selector)) ? [i] : []));

  // Controls people reach another way than Tab: arrow keys inside a composite widget, a button that ARIA ties to a combobox
  // or number field, or a second link to the same place.
  const managed = (el, targets) => {
    if (el.matches('[role=option], [role^=menuitem], [role=treeitem], [role=gridcell]')) return true;
    // The wrapper of a custom field, or the list a combobox opens: focus goes to a part of it, or stays in the field.
    if (el.matches('[role=combobox], [role=listbox], [role=spinbutton], [role=slider]') &&
      (overlayOf(el) || [...el.querySelectorAll('*')].some((c) => c.tabIndex >= 0 && visible(c)))) return true;
    const widget = parentOf(el) && near(parentOf(el), COMPOSITES);
    if (widget && (widget.tabIndex >= 0 || within(widget, active() ?? document.body) || [...widget.querySelectorAll('[tabindex="0"]')].some(visible))) return true;
    const ids = (el.getAttribute('aria-controls') ?? '').split(/\s+/).filter(Boolean);
    const serves = (field) => ids.includes(field.id) || ids.includes(field.getAttribute('aria-controls')) ||
      (field.matches('[role=combobox]') && el.hasAttribute('aria-haspopup') && parentOf(el) && within(parentOf(el), field));
    if (!(el.form && el.type === 'submit') && all('[role=combobox], [role=spinbutton], input[type=number]').some((f) => f.tabIndex >= 0 && serves(f))) return true;
    return el.matches('a') && targets.some((t) => t.el !== el && t.el.tabIndex >= 0 && t.el.href === el.href);
  };

  const struck = new Set(); // controls already reported as covered, so the keyboard walk does not repeat them

  const audit = async ({ primary, touch, width, minTarget, waivers }) => {
    const fails = [], root = page();
    const fail = (rule, detail, ...els) => fails.push({ rule, detail, waived: matching(waivers, rule, ...els) });
    scrollTo({ top: 0, left: 0, behavior: 'instant' });

    if (touch && root.clientWidth > width) fail('overflow', `the page lays out at ${root.clientWidth}px on a ${width}px phone; add a viewport meta tag`, root);
    if (root.scrollWidth > root.clientWidth) {
      const wide = all('body *').filter((el) => visible(el) && el.getBoundingClientRect().right > root.clientWidth + 1);
      fail('overflow', `content is ${root.scrollWidth}px wide and does not fit: ${wide.slice(-3).map(describe).join(', ')}`, ...wide);
    }

    const lines = textLines(), sliced = slicedText(lines);
    for (const [by, group] of Map.groupBy(sliced, (l) => l.by)) {
      fail('clip', `${describe(group[0].el)}${group.length > 1 ? ` and ${group.length - 1} more` : ''} cut off by <${by.localName}${by.classList[0] ? `.${by.classList[0]}` : ''}>`, ...group.map((l) => l.el));
    }
    if (primary) {
      const el = all(primary).find(visible), r = el?.getBoundingClientRect();
      const lid = el && covered(el, el, { overlays: true });
      if (!el) fail('fold', `nothing visible matches ${primary}`);
      else if (r.height === 0 || r.top < 0 || r.bottom > root.clientHeight || r.left < 0 || r.right > root.clientWidth) {
        fail('fold', `${describe(el)} spans ${Math.round(r.top)}-${Math.round(r.bottom)}px down and ${Math.round(r.left)}-${Math.round(r.right)}px across a ${root.clientWidth}x${root.clientHeight}px screen`, el);
      } else if (sliced.some((l) => within(el, l.el)) || (el.textContent.trim() && !lines.some((l) => l.painted && within(el, l.el)))) {
        fail('fold', `${describe(el)} is sliced or hidden by its box`, el);
      } else if ([el, ...el.querySelectorAll('*')].some((n) => n.clientWidth > 1 && n.scrollWidth > n.clientWidth + 1 && (n === el || css(n).overflowX !== 'visible'))) {
        fail('fold', `${describe(el)} is too wide for its box, so part of it is missing`, el);
      } else if (lid) fail('fold', `${describe(el)}: ${lid.text}`, el, lid.by);
    }

    for (const img of all('img')) {
      if (!visible(img) || !(img.getAttribute('src') || img.srcset) || !img.complete || img.naturalWidth) continue;
      if (await img.decode().then(() => false, () => true)) fail('image', `broken image ${(img.currentSrc || img.src).slice(0, 120)}`, img);
    }

    const targets = controls().map((el) => ({ el, box: targetOf(el) })).filter(({ box }) => !parked(box))
      .map((t) => { const r = rectOf(t.box); return { ...t, r, small: r.width < minTarget - 0.5 || r.height < minTarget - 0.5, x: r.left + r.width / 2, y: r.top + r.height / 2 }; });
    // WCAG 2.5.8: a smaller target passes when a 24px circle on its center touches no other target or its circle.
    const spaced = (t) => !touch && minTarget === 24 && targets.every((o) => {
      if (o === t || within(t.box, o.box) || within(o.box, t.box)) return true;
      if (o.small) return Math.hypot(o.x - t.x, o.y - t.y) >= 24;
      return Math.hypot(Math.max(o.r.left - t.x, 0, t.x - o.r.right), Math.max(o.r.top - t.y, 0, t.y - o.r.bottom)) >= 12;
    });
    for (const t of targets) {
      if (t.small && !inSentence(t.el) && !spaced(t)) fail('target', `${describe(t.el)} is ${Math.round(t.r.width)}x${Math.round(t.r.height)}px, needs ${minTarget}px`, t.el);
    }
    for (const { el } of targets) {
      if (el.tabIndex < 0 && !el.matches(DISABLED) && !managed(el, targets)) fail('keyboard', `${describe(el)} is left out of the Tab order`, el);
    }
    for (const { el, box } of targets) {
      if (el.matches(DISABLED)) continue;
      reveal(box);
      const now = rectOf(box);
      if (!unclipped(box, now.left + now.width / 2, now.top + now.height / 2)) continue; // a slide or panel not shown yet
      const lid = covered(el, box);
      if (lid) { fail('hit', `${describe(el)}: ${lid.text}`, el, lid.by); struck.add(el); }
    }
    const force = document.createElement('style');
    force.textContent = '* { pointer-events: auto !important; }'; // or elementsFromPoint misses some of what is painted
    document.head.append(force);
    const clashes = [...collisions(lines), ...buried(lines)];
    force.remove();
    for (const [verb, upper, lower] of clashes) fail('overlap', `${describe(upper)} ${verb} ${describe(lower)}`, upper, lower);
    scrollTo({ top: 0, left: 0, behavior: 'instant' });
    return fails;
  };

  // Keyboard walk. ui-gate.mjs presses the real keys and calls step() after each one.
  let walk;
  const look = (el) => JSON.stringify([el, targetOf(el), parentOf(el), el.nextElementSibling].filter(Boolean).flatMap((n) => [null, '::before', '::after'].map((p) => {
    const s = css(n, p);
    return [s.outlineStyle, s.outlineWidth, s.outlineColor, s.boxShadow, s.borderColor, s.borderWidth, s.backgroundColor, s.backgroundImage, s.color, s.textDecorationLine, s.opacity, s.transform];
  })));
  // A text field shows its caret, which is a visible focus indicator.
  const caret = (el) => el.matches('textarea, [contenteditable], input:not([type=checkbox], [type=radio], [type=button], [type=submit], [type=reset], [type=file], [type=range], [type=color], [type=image])');
  const begin = () => {
    const expected = controls().filter((el) => el.tabIndex >= 0 && !el.matches(':disabled'));
    walk = { stops: [], last: null, lastLook: null, problems: new Map(), plain: walk?.plain ?? new Set(), expected, latent: new Set(expected.filter((el) => parked(targetOf(el)))) };
    return { expected: walk.expected.length, menu: inMenu() };
  };
  const unseen = () => {
    const radio = (el) => el.matches('input[type=radio]') && el.name && walk.stops.some((s) => s.matches('input[type=radio]') && s.name === el.name && s.form === el.form);
    return walk.expected.filter((el) => !walk.stops.includes(el) && !radio(el) && el.isConnected && visible(el));
  };
  const step = ({ minTarget }) => {
    const el = active(), away = !el || el === document.body || el === page();
    if (walk.last && walk.last !== el && !caret(walk.last) && look(walk.last) === walk.lastLook) walk.plain.add(walk.last);
    walk.last = away ? null : el;
    if (away) return { id: -1, left: unseen().length };
    walk.lastLook = look(el);
    let id = walk.stops.indexOf(el);
    const fresh = id < 0;
    if (fresh) {
      id = walk.stops.push(el) - 1;
      const box = targetOf(el), r = rectOf(box);
      if (!focusGuard(el) && !near(el, '[aria-hidden=true]')) {
        if (parked(box, r)) walk.problems.set(el, ['focus', `${describe(el)} takes focus but stays off-screen`]);
        else if (r.height <= page().clientHeight / 2 && !struck.has(el)) {
          const lid = covered(el, box, { focusing: true });
          if (lid) walk.problems.set(el, ['focus', `${describe(el)}: when focused, ${lid.text}`]);
          // A skip link has its real size only while focused.
          else if (walk.latent.has(el) && Math.min(r.width, r.height) < minTarget - 0.5) {
            walk.problems.set(el, ['target', `${describe(el)} is ${Math.round(r.width)}x${Math.round(r.height)}px when focused, needs ${minTarget}px`]);
          }
        }
      }
    }
    return { id, left: unseen().length, compound: el.matches(COMPOUND), name: describe(el) };
  };
  const finish = ({ waivers, complete }) => {
    const matched = (rule, el) => matching(waivers, rule, el);
    const fails = [...walk.problems].map(([el, [rule, detail]]) => ({ rule, detail, waived: matched(rule, el) }));
    if (complete) for (const el of unseen()) fails.push({ rule: 'keyboard', detail: `${describe(el)} cannot be reached with Tab`, waived: matched('keyboard', el) });
    return fails;
  };
  // Controls whose styles did not change on focus. The caller compares pixels before reporting one.
  const plain = () => [...walk.plain].filter((el) => el.isConnected && visible(el) && !focusGuard(el) && !near(el, '[aria-hidden=true]'));
  const aim = ({ index, waivers }) => {
    const el = plain()[index];
    if (!el) return null;
    reveal(el);
    el.focus({ focusVisible: true, preventScroll: true });
    const r = rectOf(targetOf(el)), x = Math.max(0, r.left - 8), y = Math.max(0, r.top - 8);
    return { name: describe(el), focused: active() === el, waived: matching(waivers, 'focus', el), clip: { x, y, width: Math.min(page().clientWidth - x, r.width + 16), height: Math.min(page().clientHeight - y, r.height + 16) } };
  };

  // How tall the page would be if its main scroll area, as in an app shell, were fully open.
  const fullHeight = () => {
    const { clientWidth: w, clientHeight: h, scrollHeight } = page();
    const inner = all('body *').filter((el) => /auto|scroll/.test(css(el).overflowY) && el.clientWidth > w / 2 && el.clientHeight > h / 2).map((el) => h + el.scrollHeight - el.clientHeight);
    return { document: scrollHeight, full: Math.max(scrollHeight, ...inner) };
  };

  // Every media query the page can react to, plus what could not be read.
  const styles = () => {
    const queries = new Set(), unread = new Set();
    let containers = 0;
    const read = (sheet) => {
      if (sheet.media?.mediaText) queries.add(sheet.media.mediaText);
      try { visit(sheet.cssRules); } catch { unread.add(sheet.href ?? 'inline <style>'); }
    };
    const visit = (rules) => {
      for (const rule of rules) {
        if (rule instanceof CSSMediaRule) queries.add(rule.media.mediaText);
        if (rule instanceof CSSContainerRule) containers += 1;
        if (rule instanceof CSSImportRule) { queries.add(rule.media.mediaText); if (rule.styleSheet) read(rule.styleSheet); else unread.add(rule.href); }
        else if (rule.cssRules) visit(rule.cssRules);
      }
    };
    for (const root of roots()) for (const sheet of [...root.styleSheets, ...root.adoptedStyleSheets]) read(sheet);
    return { queries: [...queries], unread: [...unread], containers, frames: all('iframe').filter(visible).map((f) => f.src || 'inline frame') };
  };

  // Names animations that move things, and pauses the ones that only fade or recolor.
  const moving = () => {
    const calm = /^(offset|computedOffset|easing|composite|opacity|visibility|fill|stroke|boxShadow)$|color$/i;
    const names = new Set();
    for (const a of document.getAnimations()) {
      const frames = a.effect?.getKeyframes?.();
      if (a.playState !== 'running' || !frames) continue;
      if (frames.some((k) => Object.keys(k).some((p) => !calm.test(p)))) names.add(a.animationName ?? a.transitionProperty ?? 'script animation');
      else a.pause();
    }
    return [...names];
  };

  window.__uiGate = {
    audit, begin, step, finish, aim, styles, moving, fullHeight, overlaid,
    plain: () => plain().length,
    // Axe reports selectors; an array of them crosses frames or shadow roots and is matched on its first part.
    waivedBy: ({ waivers, rule, target }) => { const el = document.querySelector([target].flat()[0]); return el ? matching(waivers, rule, el) : []; },
    shifts: () => { record(observer.takeRecords()); return shifts; },
  };
})();
