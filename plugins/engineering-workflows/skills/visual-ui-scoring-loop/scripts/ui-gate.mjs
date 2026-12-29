#!/usr/bin/env node
// Captures every UI state and runs the pre-judge browser gate. Run it from a repo that has `@axe-core/playwright` and
// `playwright` or `@playwright/test` installed, against a production build served from the commit under review:
//
//   node <skill>/scripts/ui-gate.mjs ui-gate.config.mjs
//
// export default {
//   baseURL: 'http://localhost:4173',
//   out: '.ui-scoring/round-1',          // PNGs, manifest.json and report.json; keep it git-ignored
//   api: '**/api/**',                    // every match arrives 400 ms late
//   primary: '[data-primary]',           // the main value or metric; override or set null per state
//   now: '2030-01-15T09:41:00Z',         // fixed clock, so relative times do not drift between captures
//   themes: ['light'],                   // add 'dark' where the product supports it
//   widths: [],                          // extra widths: container queries, JS breakpoints, unreadable stylesheets
//   states: {
//     // routes: glob -> a Playwright fulfill() object, or a function taking the route. Synthetic data only.
//     populated: { path: '/', ready: '[data-primary]', routes: { '**/api/summary': { json: { total: 128 } } } },
//     error: { path: '/', ready: '[role=alert]', primary: null, routes: { '**/api/summary': { status: 500 } } },
//     dialog: { path: '/', ready: 'main', act: (page) => page.getByRole('button', { name: 'Export' }).click() },
//   },
// };
//
// Exits 0 when every check passes, 1 when one fails, 2 when it could not run.
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const API_DELAY = 400, MAX_CLS = 0.1, MIN_TARGET = 48, TILE = 3000, WORKERS = 4;
const BASE_WIDTHS = [320, 390, 768, 1024, 1101, 1200, 1440];
// Mobile renders at 2x so judges can read small text.
const CAPTURES = { 390: { height: 844, scale: 2 }, 1440: { height: 900, scale: 1 } };

// Runs in the page. Every width in a media query, in px.
function readBreakpoints() {
  const found = new Set(), unread = [];
  const scan = (query) => {
    for (const m of query.matchAll(/width\s*[:<>=]+\s*([\d.]+)(px|r?em)|([\d.]+)(px|r?em)\s*[<>]=?\s*width/g)) {
      found.add(Math.round((m[1] ?? m[3]) * ((m[2] ?? m[4]) === 'px' ? 1 : 16)));
    }
  };
  const walk = (rules) => {
    for (const rule of rules) {
      if (rule instanceof CSSMediaRule || rule instanceof CSSImportRule) scan(rule.media.mediaText);
      if (rule.cssRules) walk(rule.cssRules);
      if (rule.styleSheet) walk(rule.styleSheet.cssRules);
    }
  };
  for (const sheet of document.styleSheets) {
    scan(sheet.media.mediaText);
    try { walk(sheet.cssRules); } catch { unread.push(sheet.href); }
  }
  return { found: [...found], unread };
}

// Runs in the page. Returns [check, detail] pairs.
function audit({ primary, minTarget }) {
  const fails = [], root = document.documentElement;
  const describe = (el) => {
    const label = (el.getAttribute('aria-label') || el.innerText || el.name || '').trim().replace(/\s+/g, ' ').slice(0, 40);
    return `<${el.tagName.toLowerCase()}${el.id ? `#${el.id}` : ''}>${label && ` "${label}"`}`;
  };
  const rectOf = (el) => (getComputedStyle(el).display === 'inline' ? el.getClientRects()[0] : null) ?? el.getBoundingClientRect();
  const parked = (r) => r.width <= 1 || r.height <= 1 || r.right <= 0 || r.bottom + scrollY <= 0;
  // The corners and edge midpoints of `box` that belong to something else. Rounded corners pull the point inward.
  const covered = (el, box) => {
    const r = rectOf(box), css = getComputedStyle(box), half = Math.min(r.width, r.height) / 2;
    const radius = Math.max(...['TopLeft', 'TopRight', 'BottomLeft', 'BottomRight'].map((c) => {
      const v = css[`border${c}Radius`];
      return Math.min(half, v.includes('%') ? (parseFloat(v) / 50) * half : parseFloat(v) || 0);
    }));
    const inset = Math.min(half, 2 + radius * 0.3), edge = Math.min(half, 2), midX = r.left + r.width / 2, midY = r.top + r.height / 2;
    const points = {
      'top left': [r.left + inset, r.top + inset], 'top right': [r.right - inset, r.top + inset],
      'bottom left': [r.left + inset, r.bottom - inset], 'bottom right': [r.right - inset, r.bottom - inset],
      top: [midX, r.top + edge], bottom: [midX, r.bottom - edge], left: [r.left + edge, midY], right: [r.right - edge, midY],
    };
    for (const [where, [x, y]] of Object.entries(points)) {
      if (r.height > innerHeight && (y < 0 || y > innerHeight)) continue; // taller than the screen
      const hit = document.elementFromPoint(x, y);
      if (!hit) return `${where} is off-screen`;
      if (!box.contains(hit) && !el.contains(hit) && hit.closest('label')?.control !== el) return `${where} is covered by ${describe(hit)}`;
    }
    return null;
  };
  // Only a link inside a sentence is exempt from the target size. Metadata, footers, nav and tables are not prose.
  const inProse = (el) => {
    const block = el.matches('a') && getComputedStyle(el).display === 'inline' && el.closest('p, li, blockquote, figcaption');
    if (!block || el.closest('footer, nav, header, dl, table')) return false;
    const links = [...block.querySelectorAll('a')].reduce((n, a) => n + a.textContent.trim().length, 0);
    return block.textContent.trim().length - links >= 25;
  };

  if (root.scrollWidth > root.clientWidth) {
    const wide = [...document.body.querySelectorAll('*')].filter((el) => el.getBoundingClientRect().right > root.clientWidth + 1);
    fails.push(['overflow', `${root.scrollWidth}px of content in ${root.clientWidth}px: ${wide.slice(-3).map(describe).join(', ')}`]);
  }

  if (primary) {
    scrollTo({ top: 0, behavior: 'instant' });
    const el = document.querySelector(primary), r = el?.getBoundingClientRect();
    if (!el) fails.push(['fold', `no element matches ${primary}`]);
    else if (r.height === 0 || r.top < 0 || r.bottom > innerHeight) fails.push(['fold', `${describe(el)} spans ${Math.round(r.top)}-${Math.round(r.bottom)}px of ${innerHeight}px`]);
    else if (el.clientWidth && el.scrollWidth > el.clientWidth + 1) fails.push(['fold', `${describe(el)} is cut off sideways`]);
    else if (covered(el, el)) fails.push(['fold', `${describe(el)}: ${covered(el, el)}`]);
  }

  // An open modal takes over: what is behind it is meant to be unreachable.
  const modal = [...document.querySelectorAll('dialog:modal, [aria-modal=true]')].filter((el) => el.checkVisibility()).pop();
  const controls = [...(modal ?? document).querySelectorAll(
    'a[href], button, input:not([type=hidden]), select, textarea, summary, [tabindex]:not([tabindex^="-"]), ' +
    '[role=button], [role=link], [role=tab], [role=switch], [role=checkbox], [role=radio], [role=menuitem], [role=option]',
  )].filter((el) => el.checkVisibility({ visibilityProperty: true }) && !el.closest('[inert]'));
  const focusable = [];
  for (const el of controls) {
    // A checkbox or radio is as large as the label that toggles it.
    const box = [el, ...(/^(checkbox|radio|file)$/.test(el.type) ? el.labels : [])]
      .map((b) => [b, rectOf(b)]).sort((a, b) => Math.min(b[1].width, b[1].height) - Math.min(a[1].width, a[1].height))[0][0];
    const hidden = parked(rectOf(box));
    if (hidden && el.tabIndex < 0) continue;
    if (hidden) el.focus(); // a skip link gets its real size on focus
    const r = rectOf(box);
    if (parked(r)) { fails.push(['focus', `${describe(el)} takes focus but never becomes visible`]); continue; }
    if (!inProse(el) && (r.width < minTarget - 0.5 || r.height < minTarget - 0.5)) {
      fails.push(['target', `${describe(el)} is ${Math.round(r.width)}x${Math.round(r.height)}px`]);
    }
    if (el.matches(':disabled, [aria-disabled=true]')) continue;
    if (!hidden) box.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
    const problem = covered(el, box);
    if (hidden) el.blur(); // or it stays open over the next control
    if (problem) fails.push(['hit', `${describe(el)}: ${problem}`]);
    else if (el.tabIndex >= 0) focusable.push([el, box]);
  }

  // Focus scrolls just far enough to reveal a control, which is how it lands under a sticky bar.
  const hiddenOnFocus = new Map();
  for (const order of [focusable, [...focusable].reverse()]) {
    scrollTo({ top: order === focusable ? 0 : root.scrollHeight, behavior: 'instant' });
    for (const [el, box] of order) {
      el.focus();
      const problem = covered(el, box);
      if (problem) hiddenOnFocus.set(el, problem);
    }
  }
  for (const [el, problem] of hiddenOnFocus) fails.push(['focus', `${describe(el)}: when focused, ${problem}`]);
  return fails;
}

async function main() {
  if (!process.argv[2]) throw new Error('usage: ui-gate.mjs <config.mjs>');
  const cfg = (await import(pathToFileURL(path.resolve(process.argv[2])))).default;
  const require = createRequire(path.resolve('package.json'));
  let chromium;
  try { ({ chromium } = require('playwright')); } catch { ({ chromium } = require('@playwright/test')); }
  const { AxeBuilder } = require('@axe-core/playwright');
  const git = (...args) => execFileSync('git', args, { encoding: 'utf8' }).trim();
  const head = git('rev-parse', 'HEAD'), dirty = git('status', '--porcelain', '--untracked-files=no') !== '';
  mkdirSync(cfg.out, { recursive: true });

  const browser = await chromium.launch();
  const failures = [], warnings = new Set(), files = [];
  if (dirty) warnings.add('uncommitted changes: these captures do not match the recorded head');

  const open = async (state, theme, width) => {
    const { height, scale } = CAPTURES[width] ?? { height: 900, scale: 1 };
    const context = await browser.newContext({
      baseURL: cfg.baseURL, viewport: { width, height }, deviceScaleFactor: scale, colorScheme: theme,
      locale: 'en-US', timezoneId: 'UTC', serviceWorkers: 'block',
    });
    context.setDefaultTimeout(15000);
    await context.addInitScript(() => {
      window.__cls = 0; // the plain sum, never below the session-window score browsers report
      new PerformanceObserver((list) => { for (const e of list.getEntries()) if (!e.hadRecentInput) window.__cls += e.value; })
        .observe({ type: 'layout-shift', buffered: true });
    });
    const page = await context.newPage(), errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    if (cfg.now) await page.clock.setFixedTime(new Date(cfg.now));
    for (const [glob, reply] of Object.entries(state.routes ?? {})) {
      await page.route(glob, (route) => (typeof reply === 'function' ? reply(route) : route.fulfill(reply)));
    }
    // The last route registered runs first, so the delay wraps the fixtures above.
    if (cfg.api) await page.route(cfg.api, async (route) => { await new Promise((r) => setTimeout(r, API_DELAY)); await route.fallback(); });
    const load = async () => {
      await page.goto(state.path);
      await (state.ready ? page.locator(state.ready).first().waitFor() : page.waitForLoadState('networkidle'));
      await state.act?.(page);
      await page.evaluate(async () => {
        await document.fonts.ready;
        const step = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
        for (let y = 0; y < document.documentElement.scrollHeight; y += innerHeight) { scrollTo({ top: y, behavior: 'instant' }); await step(); }
        scrollTo({ top: 0, behavior: 'instant' });
        await step();
      });
    };
    await load();
    return { context, page, load, errors };
  };

  const run = async ({ name, state, theme, width }) => {
    const where = `${name} ${theme} ${width}px`, fail = (check, detail) => failures.push({ check, where, detail });
    let context;
    try {
      const opened = await open(state, theme, width);
      context = opened.context;
      const { page, load, errors } = opened;
      const cls = await page.evaluate(() => window.__cls);
      if (cls >= MAX_CLS) fail('cls', cls.toFixed(3));
      if (CAPTURES[width]) {
        const { height } = CAPTURES[width], full = await page.evaluate(() => document.documentElement.scrollHeight);
        const shoot = async (kind, options) => {
          const file = `${name}-${theme}-${width}x${height}-${kind}.png`;
          const png = await page.screenshot({ path: path.join(cfg.out, file), animations: 'disabled', ...options });
          files.push({ file, sha256: createHash('sha256').update(png).digest('hex') });
        };
        await shoot('fold', {});
        // Judges' image input shrinks tall pages until text is unreadable, so split them.
        for (let y = 0, n = 1; y < full; y += TILE, n += 1) {
          await shoot(full > TILE ? `full-${n}` : 'full', { fullPage: true, clip: { x: 0, y, width, height: Math.min(TILE, full - y) } });
        }
        const axe = await new AxeBuilder({ page }).analyze();
        for (const v of axe.violations) fail('axe', `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).slice(0, 3).join(', ')}`);
        for (const v of axe.incomplete) warnings.add(`axe could not decide ${v.id} in ${name} ${theme}; check it by eye`);
      }
      await page.addStyleTag({ content: '*, ::before, ::after { transition: none !important; animation: none !important; }' });
      const primary = width === 390 ? (state.primary === undefined ? cfg.primary : state.primary) : null;
      for (const [check, detail] of await page.evaluate(audit, { primary, minTarget: MIN_TARGET })) fail(check, detail);
      if (CAPTURES[width]) {
        await page.emulateMedia({ reducedMotion: 'reduce' });
        await load();
        const moving = await page.evaluate(() => document.getAnimations()
          .filter((a) => a.playState === 'running' && a.effect.getKeyframes().some((k) => ['transform', 'translate', 'scale', 'rotate', 'left', 'top'].some((p) => p in k)))
          .map((a) => a.animationName ?? a.transitionProperty ?? 'script animation'));
        if (moving.length) fail('motion', `still moving under reduced motion: ${[...new Set(moving)].join(', ')}`);
      }
      for (const message of new Set(errors)) fail('script', message);
    } catch (error) {
      fail('run', error.message.split('\n')[0]);
    } finally {
      await context?.close();
    }
  };

  try {
    const themes = cfg.themes ?? ['light'], breakpoints = new Set();
    for (const [name, state] of Object.entries(cfg.states)) {
      const { context, page } = await open(state, themes[0], 1440).catch((error) => { throw new Error(`state ${name} did not load: ${error.message}`); });
      const { found, unread } = await page.evaluate(readBreakpoints);
      found.forEach((b) => breakpoints.add(b));
      unread.forEach((href) => warnings.add(`cannot read ${href}; add its breakpoints to widths`));
      await context.close();
    }
    // min-width flips between b-1 and b, max-width between b and b+1.
    const edges = [...BASE_WIDTHS, ...(cfg.widths ?? []), ...[...breakpoints].flatMap((b) => [b - 1, b, b + 1])];
    const widths = [...new Set(edges)].filter((w) => w >= 320).sort((a, b) => a - b);
    const jobs = Object.entries(cfg.states).flatMap(([name, state]) => themes.flatMap((theme) => widths.map((width) => ({ name, state, theme, width }))));
    await Promise.all(Array.from({ length: WORKERS }, async () => { for (let job; (job = jobs.shift());) await run(job); }));

    files.sort((a, b) => a.file.localeCompare(b.file));
    failures.sort((a, b) => a.check.localeCompare(b.check) || a.where.localeCompare(b.where));
    writeFileSync(path.join(cfg.out, 'manifest.json'), `${JSON.stringify({ head, dirty, widths, files }, null, 2)}\n`);
    writeFileSync(path.join(cfg.out, 'report.json'), `${JSON.stringify({ head, failures, warnings: [...warnings] }, null, 2)}\n`);
    for (const f of failures) console.log(`FAIL ${f.check} [${f.where}] ${f.detail}`);
    for (const w of warnings) console.log(`WARN ${w}`);
    console.log(`${failures.length} failures, ${files.length} PNGs, widths ${widths.join(' ')}, head ${head}${dirty ? ' (dirty)' : ''}`);
    process.exitCode = failures.length ? 1 : 0;
  } finally {
    await browser.close();
  }
}

main().catch((error) => { console.error(error.message); process.exitCode = 2; });
