// The in-page half of ui-gate.mjs, which installs it before the app's own scripts. Exposes window.__uiGate.
(() => {
  if (window.__uiGate) return;

  const shifts = [];
  const record = (entries) => { for (const e of entries) if (!e.hadRecentInput) shifts.push({ value: e.value, time: e.startTime }); };
  const observer = new PerformanceObserver((list) => record(list.getEntries()));
  observer.observe({ type: 'layout-shift', buffered: true });

  const CONTROLS = 'a[href], button, input:not([type=hidden]), select, textarea, summary, [tabindex]:not([tabindex^="-"]):not([role]), ' +
    '[role=button], [role=link], [role=tab], [role=switch], [role=checkbox], [role=radio], [role=menuitem], [role=menuitemcheckbox], [role=menuitemradio], [role=option]';
  const NATIVE = 'a, button, input, select, textarea, summary';
  const TOGGLES = 'input[type=checkbox], input[type=radio], input[type=file], [role=checkbox], [role=radio], [role=switch]';
  const DISABLED = ':disabled, [aria-disabled=true]';
  const OVERLAYS = 'dialog, [role=dialog], [role=alertdialog], [role=menu], [role=listbox], [role=tooltip], [aria-modal=true], [popover]';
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
  // The open dialog, menu or popover `el` belongs to, if it floats above the page.
  const overlayOf = (el) => {
    const overlay = el && near(el, OVERLAYS);
    if (!overlay) return null;
    for (const a of chain(overlay)) if (a.matches(':modal, :popover-open') || ['fixed', 'absolute'].includes(css(a).position)) return overlay;
    return null;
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

  // WCAG's inline exception: a text link in a sentence. A link alone in its block, or in a footer or nav, is standalone.
  const inSentence = (el) => {
    const block = el.matches('a') && css(el).display === 'inline' && near(el, 'p, li, blockquote, dd, figcaption, label');
    if (!block || near(el, 'footer, nav, [role=contentinfo], [role=navigation]')) return false;
    const copy = block.cloneNode(true);
    copy.querySelectorAll('a, button').forEach((a) => a.remove());
    return (copy.textContent.match(/\p{L}{2,}/gu) ?? []).length >= 2;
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
    const boundsOf = (el) => {
      if (cache.has(el)) return cache.get(el);
      const cut = { left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity, by: null };
      let escaped = false, freeX = false, freeY = false;
      for (const a of chain(el)) {
        const s = css(a), root = a === document.body || a === page();
        if (escaped && s.position === 'static' && s.transform === 'none') continue; // absolute children escape static clips
        const b = a.getBoundingClientRect();
        // Scroll areas, ellipses and line clamps cut text on purpose.
        if (/auto|scroll/.test(s.overflowX) || s.textOverflow !== 'clip') freeX = true;
        if (/auto|scroll/.test(s.overflowY) || s.webkitLineClamp !== 'none') freeY = true;
        if (s.display !== 'inline' && s.overflowX !== 'visible' && !freeX) {
          cut.left = Math.max(cut.left, root ? 0 : b.left);
          cut.right = Math.min(cut.right, root ? page().clientWidth : b.right);
          cut.by ??= a;
        }
        if (s.display !== 'inline' && s.overflowY !== 'visible' && !freeY && !root) {
          cut.top = Math.max(cut.top, b.top);
          cut.bottom = Math.min(cut.bottom, b.bottom);
          cut.by ??= a;
        }
        if (s.position === 'fixed') break;
        escaped = s.position === 'absolute';
      }
      cache.set(el, { cut, bar: barOf(el), overlay: overlayOf(el) });
      return cache.get(el);
    };
    for (const root of roots()) {
      const walker = document.createTreeWalker(root === document ? document.body : root, NodeFilter.SHOW_TEXT);
      for (let node; (node = walker.nextNode());) {
        const el = parentOf(node);
        if (!node.data.trim() || !el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
        const style = css(el);
        if (alpha(style.color) === 0 && style.webkitBackgroundClip !== 'text') continue;
        const { cut, bar, overlay } = boundsOf(el);
        if (cut.right - cut.left <= 1 || cut.bottom - cut.top <= 1) continue; // for screen readers only, or collapsed
        linesOf(node).forEach((r, index) => {
          if (r.width < 1 || r.height < 1) return;
          const g = glyphs(r);
          lines.push({
            node, index, el, bar, overlay, by: cut.by, ...g,
            lost: Math.max(cut.left - g.left, g.right - cut.right, cut.top - g.top, g.bottom - cut.bottom),
            painted: Math.min(g.right, cut.right) - Math.max(g.left, cut.left) > 1 && Math.min(g.bottom, cut.bottom) - Math.max(g.top, cut.top) > 1,
          });
        });
      }
    }
    return lines;
  };

  // Text partly shown and partly cut away. Text hidden as a whole, like a closed panel, is not a defect.
  const slicedText = (lines) => [...Map.groupBy(lines, (l) => l.node).values()]
    .filter((group) => group.some((l) => l.painted) && group.some((l) => l.lost > 1.5)).map((group) => group[0]);

  const opaque = (el) => { const s = css(el); return s.opacity === '1' && (alpha(s.backgroundColor) > 0.95 || s.backgroundImage !== 'none' || el.matches('img, video, canvas')); };
  const meet = (a, b) => {
    const m = { left: Math.max(a.left, b.left), right: Math.min(a.right, b.right), top: Math.max(a.top, b.top), bottom: Math.min(a.bottom, b.bottom) };
    return m.right - m.left > 2 && m.bottom - m.top > 2 ? m : null;
  };
  // Pairs of unrelated text that collide. Layout suggests a pair; scrolling to it and hit-testing confirms both are painted there.
  const collisions = (lines) => {
    const shown = lines.filter((l) => l.painted).sort((a, b) => a.top - b.top), found = [], seen = new Map();
    const force = document.createElement('style');
    force.textContent = '* { pointer-events: auto !important; }'; // or elementsFromPoint misses some of what is painted
    document.head.append(force);
    for (let i = 0; i < shown.length && found.length < 30; i += 1) {
      const a = shown[i];
      for (let j = i + 1; j < shown.length && shown[j].top < a.bottom - 2; j += 1) {
        const b = shown[j];
        if (!meet(a, b) || a.bar !== b.bar || a.overlay !== b.overlay || within(a.el, b.el) || within(b.el, a.el) || seen.get(a.el)?.has(b.el)) continue;
        b.el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
        const m = meet(glyphs(linesOf(a.node)[a.index]), glyphs(linesOf(b.node)[b.index]));
        if (!m) continue;
        const stack = document.elementsFromPoint((m.left + m.right) / 2, (m.top + m.bottom) / 2);
        const depth = (el) => stack.findIndex((s) => s === el || (s.shadowRoot && within(s, el)));
        const da = depth(a.el), db = depth(b.el);
        if (da < 0 || db < 0) continue;
        const [upper, lower] = da <= db ? [a.el, b.el] : [b.el, a.el];
        const lid = stack.slice(0, Math.max(da, db)).some((s) => opaque(s) && !within(s, lower));
        seen.set(a.el, (seen.get(a.el) ?? new Set()).add(b.el));
        found.push([lid ? 'hides' : 'overlaps', upper, lower]);
      }
    }
    force.remove();
    return found;
  };

  // Indexes of the waivers whose rule and selector match. ui-gate.mjs checks their state.
  const matching = (waivers, rule, ...els) => waivers.flatMap((w, i) => (w.rule === rule && w.selector && els.some((el) => el && near(el, w.selector)) ? [i] : []));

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
      } else if (sliced.some((l) => within(el, l.el))) fail('fold', `${describe(el)} is sliced`, el);
      else if (lid) fail('fold', `${describe(el)}: ${lid.text}`, el, lid.by);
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
    for (const { el, box } of targets) {
      if (el.matches(DISABLED)) continue;
      box.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
      const lid = covered(el, box);
      if (lid) { fail('hit', `${describe(el)}: ${lid.text}`, el, lid.by); struck.add(el); }
    }
    for (const [verb, upper, lower] of collisions(lines)) fail('overlap', `${describe(upper)} ${verb} ${describe(lower)}`, upper, lower);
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
    el.scrollIntoView({ block: 'center', behavior: 'instant' });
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
