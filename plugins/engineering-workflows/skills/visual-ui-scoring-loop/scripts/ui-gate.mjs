#!/usr/bin/env node
// Captures every UI state and runs the pre-judge browser gate against a production build of the current commit:
//
//   node <skill>/scripts/ui-gate.mjs ui-gate.config.mjs [--allow-dirty]
//
// Exits 0 when every check passes, 1 when the UI fails one, 2 when the run itself is not valid (bad config, missing
// dependency, uncommitted files, a state that never loads, an API call with no fixture). `--allow-dirty` is for local
// debugging only, never for captures a judge will see. Setup and recipes: ../references/execution.md
//
// export default {
//   baseURL: 'http://localhost:4173',
//   out: '.ui-scoring/a1',               // git-ignored; new or written by an earlier run
//   api: '**/api/**',                    // each match arrives 400 ms late; null if there is no API. Every fetch or XHR
//                                        // needs a fixture, whether it matches or not
//   primary: '[data-primary]',           // the main value; a state can override it, or set null when it shows none
//   now: '2030-01-15T09:41:00Z',         // fixed clock, so times do not drift between captures
//   states: {
//     // `ready` must match only once this state's own data is on screen: never a shell, heading or spinner.
//     // `routes` maps a glob to a Playwright fulfill() object, or a function given the route and { call }, which counts
//     // that page's calls from 1: ({ call }) lets a refresh fail after a good load. Synthetic data only.
//     populated: { path: '/', ready: '[data-primary]:not(:empty)', routes: { '**/api/summary': { json: { total: 128 } } } },
//     error: { path: '/', ready: '[role=alert]', primary: null, routes: { '**/api/summary': { status: 500 } } },
//     // `act` runs after `ready` and waits for what it opens. The dialog covers the main value, so `primary` is null.
//     dialog: {
//       path: '/', ready: '[data-primary]:not(:empty)', primary: null, routes: { '**/api/summary': { json: { total: 128 } } },
//       act: async (page) => { await page.getByRole('button', { name: 'Export' }).click(); await page.getByRole('dialog').waitFor(); },
//     },
//   },
//   // Optional:
//   // themes: ['light', 'dark'],         // default ['light']
//   // widths: [905],                     // extra widths to check, e.g. for container queries or JS breakpoints
//   // captureWidths: [768],              // extra widths to capture, besides 390 and 1440
//   // viewports: [{ width: 390, height: 677 }], // extra width×height viewports to check and capture (e.g. short webviews)
//   // minTarget: { mobile: 48, desktop: 24 }, // mobile may go down to 44, desktop never below 24
//   // waivers: [{ rule: 'overlap', selector: '.map-label', state: 'populated', reason: 'why this is acceptable' }],
//   // deps: '../ui-gate-deps',           // where playwright and @axe-core/playwright are, relative to this file
//   // contextOptions: { storageState: 'auth.json' }, // passed to browser.newContext()
//   // setup: async ({ context, page, theme, width, state }) => {}, // before each load, e.g. grant permissions
//   // allowUnmockedApi: ['**/i18n/*.json'], // requests that may reach the server, or true for all; no user data
//   // Per state: stress: true (checked but not sent to judges), pending: true (its API never answers),
//   // verify: async ({ page }) => {}     // throws when the outcome of `act` is wrong
// };
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { availableParallelism } from 'node:os';
import path from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

export const RULES = ['axe', 'clip', 'cls', 'fold', 'focus', 'hit', 'image', 'keyboard', 'motion', 'overflow', 'overlap', 'script', 'target', 'verify'];
const BASE_WIDTHS = [320, 390, 640, 768, 1024, 1280, 1440];
const API_DELAY = 400, API_TIMEOUT = 10000, MAX_CLS = 0.1, TOUCH_BELOW = 768;
const TILE_PIXELS = 2000, MAX_TILES = 12; // judges' image input shrinks taller images until text is unreadable
const PAGE_SCRIPT = fileURLToPath(new URL('./ui-gate-page.js', import.meta.url));

// Turns a length such as `40em` or `calc(40em + 61px)` into px, or null when it depends on something else, like vw.
// Media queries measure em and rem against the browser's default 16px.
const UNITS = { px: 1, em: 16, rem: 16, in: 96, cm: 96 / 2.54, mm: 96 / 25.4, pt: 4 / 3, pc: 16 };
function toPx(length) {
  const tokens = length.replace(/\bcalc\(/g, '(').match(/\d*\.?\d+[a-z%]*|[-+*/()]|[^\s]/gi) ?? [];
  let i = 0;
  const value = () => {
    const token = tokens[i++];
    if (token === '-') return -value();
    if (token === '(') { const inner = sum(); return tokens[i++] === ')' ? inner : NaN; }
    const [, n, unit] = /^([\d.]+)([a-z%]*)$/i.exec(token ?? '') ?? [];
    return n * (unit ? UNITS[unit.toLowerCase()] ?? NaN : 1);
  };
  const chain = (next, ops) => () => { let v = next(); while (ops[tokens[i]]) v = ops[tokens[i++]](v, next()); return v; };
  const product = chain(value, { '*': (a, b) => a * b, '/': (a, b) => a / b });
  const sum = chain(product, { '+': (a, b) => a + b, '-': (a, b) => a - b });
  const px = sum();
  return i === tokens.length && Number.isFinite(px) ? Math.round(px) : null;
}

// The parts of a media query that sit in their own parentheses, like `min-width: 600px`.
function mediaFeatures(query) {
  const found = [];
  for (let i = query.indexOf('('); i >= 0; i = query.indexOf('(', i)) {
    let end = i;
    for (let depth = 0; end < query.length; end += 1) { if (query[end] === '(') depth += 1; else if (query[end] === ')' && (depth -= 1) === 0) break; }
    const inner = query.slice(i + 1, end).trim();
    if (/^(not\s*)?\(/.test(inner)) found.push(...mediaFeatures(inner)); else found.push(inner);
    i = end + 1;
  }
  return found;
}
const widthTerms = (query) => mediaFeatures(query).filter((f) => /\bwidth\b/.test(f)).flatMap((f) => f.split(/[<>]=?|=|:/)).map((t) => t.trim()).filter((t) => t && !/width$/.test(t));
const heightTerms = (query) => mediaFeatures(query).filter((f) => /\bheight\b/.test(f)).flatMap((f) => f.split(/[<>]=?|=|:/)).map((t) => t.trim()).filter((t) => t && !/height$/.test(t));

// Every width a media query mentions, in px. Both bounds of `(400px <= width <= 800px)` count.
export function parseMediaWidths(query) {
  return widthTerms(query).map(toPx).filter((px) => px !== null);
}
// The widths it mentions that have no fixed value, like `calc(10vw + 500px)`.
export const unreadableWidths = (query) => widthTerms(query).filter((term) => toPx(term) === null);

// Every height a media query mentions, in px.
export function parseMediaHeights(query) {
  return heightTerms(query).map(toPx).filter((px) => px !== null);
}
// The heights it mentions that have no fixed value, like `calc(50vh + 40px)`.
export const unreadableHeights = (query) => heightTerms(query).filter((term) => toPx(term) === null);

// Returns width bounds [min, max] from a single media-query clause, ignoring unreadable width terms.
function clauseWidthBounds(clause) {
  let min = 0, max = Infinity;
  for (const f of mediaFeatures(clause)) {
    const minM = /^min-width\s*:\s*(.+)$/i.exec(f), maxM = /^max-width\s*:\s*(.+)$/i.exec(f);
    if (minM) { const px = toPx(minM[1].trim()); if (px !== null) min = Math.max(min, px); continue; }
    if (maxM) { const px = toPx(maxM[1].trim()); if (px !== null) max = Math.min(max, px); continue; }
    if (!/\bwidth\b/i.test(f)) continue;
    const parts = f.split(/(<=|>=|<|>|=)/).map((s) => s.trim()).filter(Boolean);
    for (let i = 0; i + 2 < parts.length; i += 2) {
      const [lhs, op, rhs] = [parts[i], parts[i + 1], parts[i + 2]];
      if (/^width$/i.test(lhs)) {
        const px = toPx(rhs); if (px === null) continue;
        if (op === '>=' || op === '>') min = Math.max(min, op === '>' ? px + 1 : px);
        if (op === '<=' || op === '<') max = Math.min(max, op === '<' ? px - 1 : px);
        if (op === '=') { min = Math.max(min, px); max = Math.min(max, px); }
      } else if (/^width$/i.test(rhs)) {
        const px = toPx(lhs); if (px === null) continue;
        if (op === '<=' || op === '<') min = Math.max(min, op === '<' ? px + 1 : px);
        if (op === '>=' || op === '>') max = Math.min(max, op === '>' ? px - 1 : px);
        if (op === '=') { min = Math.max(min, px); max = Math.min(max, px); }
      }
    }
  }
  return [min, max];
}

// Warns when a CSS height breakpoint is not crossed by viewports matching that clause's width bounds.
export function uncoveredHeightWarnings(queries, viewports) {
  const out = new Set();
  for (const query of queries) {
    for (const clause of query.split(',')) {
      const heights = parseMediaHeights(clause).filter((h) => h >= 240 && h <= 2000);
      if (!heights.length) continue;
      const [minW, maxW] = clauseWidthBounds(clause);
      const matching = viewports.filter((v) => v.width >= minW && v.width <= maxW);
      const scope = minW > 0 && maxW < Infinity ? ` (width ${minW}-${maxW}px)` : minW > 0 ? ` (width >= ${minW}px)` : maxW < Infinity ? ` (width <= ${maxW}px)` : '';
      for (const h of heights) {
        if (!(matching.some((v) => v.height <= h) && matching.some((v) => v.height > h))) {
          out.add(`height breakpoint ${h}px${scope} is not crossed by tested viewports; add a { width, height } entry to viewports`);
        }
      }
    }
  }
  return [...out].sort();
}

// min-width flips between b-1 and b, max-width between b and b+1, so check all three.
export function computeWidths(breakpoints, extra = []) {
  const edges = breakpoints.filter((b) => b > 320 && b <= 2560).flatMap((b) => [b - 1, b, b + 1]);
  return [...new Set([...BASE_WIDTHS, ...extra, ...edges])].sort((a, b) => a - b);
}

// Combines standard width jobs with optional custom width×height viewports, deduped by exact size.
export function computeViewports(widths, captureWidths, extraViewports = []) {
  const out = [], seen = new Set();
  const add = (width, height, capture, explicit = false) => {
    const key = `${width}x${height}`;
    const existing = out.find((v) => v.width === width && v.height === height);
    if (existing) { existing.capture ||= capture; existing.explicit ||= explicit; return; }
    if (!seen.has(key)) { seen.add(key); out.push({ width, height, capture, explicit }); }
  };
  for (const width of widths) add(width, width < TOUCH_BELOW ? 844 : 900, captureWidths.has(width), false);
  for (const vp of extraViewports) add(vp.width, vp.height, true, true);
  return out;
}

export const safeName = (name) => name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'state';

// A size left out, undefined or null keeps its default, so it can never switch the check off.
export const targetSizes = (cfg) => ({ mobile: cfg.minTarget?.mobile ?? 48, desktop: cfg.minTarget?.desktop ?? 24 });

export function validateConfig(cfg) {
  if (!cfg || typeof cfg !== 'object') return ['the config must export a default object'];
  const problems = [], need = (ok, message) => { if (!ok) problems.push(message); };
  const widths = (list) => Array.isArray(list) && list.every((w) => Number.isInteger(w) && w >= 320);
  const viewports = (list) => Array.isArray(list) && list.every((v) => v && typeof v === 'object' && Number.isInteger(v.width) && v.width >= 320 && Number.isInteger(v.height) && v.height >= 240);
  need(typeof cfg.baseURL === 'string' && /^https?:\/\//.test(cfg.baseURL), 'baseURL must be an http(s) URL');
  need(typeof cfg.out === 'string' && cfg.out.trim(), 'out must name an output directory');
  need(cfg.api === null || (typeof cfg.api === 'string' && cfg.api) || cfg.api instanceof RegExp, 'api must be a glob or RegExp, or null when the page calls no API');
  need(cfg.themes === undefined || (Array.isArray(cfg.themes) && cfg.themes.length && cfg.themes.every((t) => t === 'light' || t === 'dark')), "themes must list 'light', 'dark' or both");
  need(cfg.widths === undefined || widths(cfg.widths), 'widths must be whole numbers of at least 320');
  need(cfg.captureWidths === undefined || widths(cfg.captureWidths), 'captureWidths must be whole numbers of at least 320');
  need(cfg.viewports === undefined || viewports(cfg.viewports), 'viewports must be { width, height } objects with whole numbers width >= 320 and height >= 240');
  for (const [device, least] of [['mobile', 44], ['desktop', 24]]) need(Number.isFinite(targetSizes(cfg)[device]) && targetSizes(cfg)[device] >= least, `minTarget.${device} must be a number of at least ${least}`);
  const states = Object.entries(cfg.states ?? {});
  need(states.length, 'states must define at least one state');
  need(new Set(states.map(([name]) => safeName(name))).size === states.length, 'state names must stay distinct as file names');
  for (const [name, state] of states) {
    need(typeof state?.path === 'string', `states.${name}.path is missing`);
    need(typeof state?.ready === 'string' && state.ready, `states.${name}.ready is missing: a selector that matches only once this state's data is on screen`);
    need((state?.primary === undefined ? cfg.primary : state.primary) !== undefined, `states.${name} has no primary: set it here or at the top, or null when the state shows no main value`);
  }
  need(!states.length || states.some(([, state]) => !state?.stress), 'judges would see nothing: leave at least one state without stress');
  need(['undefined', 'boolean'].includes(typeof cfg.allowUnmockedApi) || (Array.isArray(cfg.allowUnmockedApi) && cfg.allowUnmockedApi.every((g) => g && typeof g === 'string')), 'allowUnmockedApi must be true or a list of globs');
  need(cfg.waivers === undefined || Array.isArray(cfg.waivers), 'waivers must be a list');
  for (const [i, w] of (Array.isArray(cfg.waivers) ? cfg.waivers : []).entries()) {
    need(RULES.includes(w?.rule), `waivers[${i}].rule must be one of ${RULES.join(', ')}`);
    need(w?.selector || w?.state, `waivers[${i}] needs a selector, a state or both`);
    need(!w?.state || Object.hasOwn(cfg.states ?? {}, w.state), `waivers[${i}].state is not a defined state`);
    need(typeof w?.reason === 'string' && w.reason.trim(), `waivers[${i}].reason is missing`);
  }
  return problems;
}

// A waiver applies when every field it sets matches. `waived` holds the indexes whose selector matched in the page.
export function findWaiver(failure, waivers) {
  return waivers.findIndex((w, i) => w.rule === failure.rule && (!w.state || w.state === failure.state) && (!w.selector || failure.waived?.includes(i)));
}

// One entry per distinct problem, with the widths (or width×height labels) it appears at, in a stable order.
export function mergeByWidth(entries) {
  const merged = new Map();
  for (const { width, waived, ...rest } of entries) {
    const key = JSON.stringify(rest), entry = merged.get(key) ?? { ...rest, widths: [] };
    if (!entry.widths.includes(width)) entry.widths.push(width);
    merged.set(key, entry);
  }
  const parseSize = (v) => (typeof v === 'number' ? [v, Infinity] : v.split('x').map(Number));
  const cmpSize = (a, b) => { const [aw, ah] = parseSize(a), [bw, bh] = parseSize(b); return aw - bw || ah - bh; };
  const order = (e) => [e.rule, e.state, e.theme, e.detail ?? e.selector].join('\u0000');
  return [...merged.values()].map((e) => ({ ...e, widths: e.widths.sort(cmpSize) })).sort((a, b) => (order(a) < order(b) ? -1 : 1));
}

// CLS as browsers report it: the worst burst of shifts under 1s apart, each burst lasting at most 5s.
export function sessionCls(shifts) {
  let worst = 0, sum = 0, start = -Infinity, last = -Infinity;
  for (const { value, time } of [...shifts].sort((a, b) => a.time - b.time)) {
    if (time - last >= 1000 || time - start >= 5000) { sum = 0; start = time; }
    sum += value;
    last = time;
    worst = Math.max(worst, sum);
  }
  return worst;
}

export const dirtyFiles = (porcelain) => porcelain.split('\n').filter(Boolean).map((line) => line.slice(3));
export const classifyExit = ({ errors, failures }) => (errors.length ? 2 : failures.length ? 1 : 0);

// Where to look for playwright and axe, in order.
export function dependencyDirs({ deps, configDir, nodePath = '', cwd }) {
  return [...new Set([...(deps ? [path.resolve(configDir, deps)] : []), configDir, ...nodePath.split(path.delimiter).filter(Boolean).map((d) => path.resolve(cwd, d)), cwd])];
}

export function loadDependency(names, dirs) {
  for (const dir of dirs) {
    const require = createRequire(path.join(dir, 'package.json'));
    for (const name of names) {
      for (const id of [name, path.join(dir, name)]) { // the second form covers a NODE_PATH entry
        try { return require(id); } catch (error) { if (error.code !== 'MODULE_NOT_FOUND') throw error; }
      }
    }
  }
  throw new Error(`cannot find ${names[0]} in ${dirs.join(', ')}.\nRun: npm i -D playwright @axe-core/playwright && npx playwright install chromium\nor install them in a scratch directory and point \`deps\` at it.`);
}

const git = (...args) => execFileSync('git', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
const sha256 = (data) => createHash('sha256').update(data).digest('hex');
const oneLine = (error) => String(error?.message ?? error).replace(/\u001b\[\d+m/g, '').split('\n')[0];

// Clears an earlier run's output. Refuses a directory this script did not write.
function prepareOutput(out) {
  const manifest = path.join(out, 'manifest.json');
  if (existsSync(out) && readdirSync(out).length) {
    let ours = false;
    try { ours = JSON.parse(readFileSync(manifest, 'utf8')).tool === 'ui-gate'; } catch { /* not ours */ }
    if (!ours) throw new Error(`${out} is not empty and was not written by ui-gate; choose another out directory`);
    for (const name of ['captures', 'diagnostics', 'packet', 'manifest.json', 'report.json']) rmSync(path.join(out, name), { recursive: true, force: true });
  }
  for (const name of ['captures', 'diagnostics', 'packet']) mkdirSync(path.join(out, name), { recursive: true });
  writeFileSync(manifest, '{ "tool": "ui-gate" }\n');
}

async function runGate({ configPath, allowDirty }) {
  const configDir = path.dirname(configPath);
  const cfg = (await import(pathToFileURL(configPath))).default;
  const problems = validateConfig(cfg);
  if (problems.length) throw new Error(`invalid config:\n- ${problems.join('\n- ')}`);
  const dirs = dependencyDirs({ deps: cfg.deps, configDir, nodePath: process.env.NODE_PATH, cwd: process.cwd() });
  const { chromium } = loadDependency(['playwright', '@playwright/test'], dirs);
  const { AxeBuilder } = loadDependency(['@axe-core/playwright'], dirs);
  const head = git('rev-parse', 'HEAD').trim(), changed = dirtyFiles(git('status', '--porcelain'));
  if (changed.length && !allowDirty) {
    throw new Error(`uncommitted or untracked files, so captures would not match ${head.slice(0, 12)}: ${changed.slice(0, 5).join(', ')}${changed.length > 5 ? ` and ${changed.length - 5} more` : ''}.\nCommit or ignore them, or pass --allow-dirty while debugging.`);
  }
  prepareOutput(cfg.out);

  const themes = cfg.themes ?? ['light'], waivers = cfg.waivers ?? [], minTarget = targetSizes(cfg);
  const captureWidths = new Set([390, 1440, ...(cfg.captureWidths ?? [])]);
  const found = [], undecided = [], errors = [], warnings = new Set(), files = [], diagnostics = [];
  if (changed.length) warnings.add('uncommitted files: never send these captures to a judge');
  const browser = await chromium.launch();

  // Opens one state in a fresh context, waits for its data, then runs its `act`.
  const open = async ({ name, state, theme, width, height, capture: shouldCapture = captureWidths.has(width), reducedMotion = 'no-preference' }) => {
    const touch = width < TOUCH_BELOW, viewport = { width, height: height ?? (touch ? 844 : 900) };
    const context = await browser.newContext({
      locale: 'en-US', timezoneId: 'UTC', ...cfg.contextOptions,
      baseURL: cfg.baseURL, viewport, deviceScaleFactor: touch && shouldCapture ? 2 : 1, hasTouch: touch, isMobile: touch,
      colorScheme: theme, reducedMotion, bypassCSP: true, serviceWorkers: 'block',
    });
    const view = { context, touch, viewport, scriptErrors: [], unmocked: new Set(), closing: false };
    view.close = async () => {
      view.closing = true;
      await view.page?.unrouteAll({ behavior: 'ignoreErrors' }).catch(() => {});
      await context.close().catch(() => {});
    };
    try {
      context.setDefaultTimeout(15000);
      await context.addInitScript({ path: PAGE_SCRIPT });
      const page = view.page = await context.newPage(), inflight = new Set(), unsorted = new Set(), late = new WeakSet(), { unmocked } = view;
      page.on('pageerror', (error) => view.scriptErrors.push(oneLine(error)));
      const isData = (request) => /^https?:/.test(request.url()) && ['fetch', 'xhr', 'eventsource'].includes(request.resourceType());
      // `unsorted` holds calls no route has claimed yet, so one made at the last moment is still judged before closing.
      if (cfg.allowUnmockedApi !== true) page.on('request', (request) => { if (isData(request) && !request.redirectedFrom()) unsorted.add(request); });
      for (const event of ['requestfinished', 'requestfailed']) page.on(event, (request) => { inflight.delete(request); unsorted.delete(request); });
      if (cfg.now) {
        if (!page.clock) throw new Error('`now` needs Playwright 1.45 or newer');
        await page.clock.setFixedTime(new Date(cfg.now));
      }
      const broken = (error) => { if (!view.closing) view.routeError ??= error; };
      const refuse = (route) => {
        unmocked.add(`${route.request().method()} ${route.request().url()}`);
        unsorted.delete(route.request());
        return route.abort().catch(broken);
      };
      const arrive = async (route) => { unsorted.delete(route.request()); if (late.has(route.request())) await sleep(API_DELAY); };
      const pass = async (route) => { await arrive(route); if (!view.closing) await route.continue().catch(broken); };
      // Playwright tries the last route first: the API marker, the fixtures, what the config lets through, then the refusal.
      if (cfg.allowUnmockedApi === true) {
        if (cfg.api) await page.route(cfg.api, pass);
      } else {
        await page.route(/^https?:/, (route) => (isData(route.request()) ? refuse(route) : route.continue().catch(broken)));
        if (cfg.api) await page.route(cfg.api, refuse);
        for (const glob of cfg.allowUnmockedApi || []) await page.route(glob, pass);
      }
      for (const [glob, reply] of Object.entries(state.routes ?? {})) {
        let call = 0;
        await page.route(glob, async (route) => {
          call += 1;
          inflight.add(route.request());
          await arrive(route);
          if (view.closing) return;
          try { await (typeof reply === 'function' ? reply(route, { call }) : route.fulfill(reply)); } catch (error) { broken(new Error(`fixture ${glob} failed: ${oneLine(error)}`)); await route.abort().catch(() => {}); }
        });
      }
      if (cfg.api) {
        await page.route(cfg.api, (route) => {
          late.add(route.request());
          inflight.add(route.request());
          return route.fallback().catch(broken);
        });
      }
      const settled = view.settled = async () => {
        const deadline = Date.now() + API_TIMEOUT;
        const waiting = () => [...unsorted, ...(state.pending ? [] : inflight)];
        for (let quiet = Date.now(); Date.now() - quiet < 100; await sleep(20)) {
          if (waiting().length) quiet = Date.now();
          if (Date.now() > deadline) throw new Error(`still waiting for ${waiting().map((r) => r.url()).join(', ')}; set pending: true if this state is meant to show that`);
        }
        if (view.routeError) throw view.routeError;
        if (unmocked.size) throw new Error(`no fixture for ${[...unmocked].join(', ')}; add one, or list it in allowUnmockedApi`);
        await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      };
      await cfg.setup?.({ context, page, theme, width, state: name });
      await page.goto(state.path);
      await page.addStyleTag({ content: '* { scroll-behavior: auto !important; }' });
      await page.locator(state.ready).first().waitFor().catch(async (error) => { await settled(); throw error; });
      await settled();
      await page.evaluate(async () => { // fonts, lazy images and scroll-triggered content, with a limit for endless feeds
        await document.fonts.ready;
        const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
        for (let y = 0, n = 0; y < document.documentElement.scrollHeight && n < 40; y += document.documentElement.clientHeight, n += 1) { scrollTo(0, y); await frame(); }
        scrollTo(0, 0);
        const images = [...document.images].filter((i) => !i.complete).map((i) => new Promise((r) => { i.onload = i.onerror = r; }));
        await Promise.race([Promise.all(images), new Promise((r) => { setTimeout(r, 3000); })]);
        await frame();
      });
      await settled();
      view.shifts = await page.evaluate(() => window.__uiGate.shifts()); // before `act`, whose shifts follow input
      if (state.act) { await state.act(page); await settled(); }
      return view;
    } catch (error) {
      await view.close();
      throw error;
    }
  };

  const capture = async ({ name, theme, width }, { page, viewport, touch }) => {
    const scale = touch ? 2 : 1, tile = TILE_PIXELS / scale, base = `${safeName(name)}-${theme}-${width}x${viewport.height}`;
    const shoot = async (kind, options) => {
      const file = `${base}-${kind}.png`, png = await page.screenshot({ path: path.join(cfg.out, 'captures', file), animations: 'disabled', ...options });
      files.push({ file, state: name, theme, width, sha256: sha256(png) });
    };
    await shoot('fold');
    // A full-page shot resizes the viewport, which closes some menus. The page behind is the base state's job.
    if (await page.evaluate(() => window.__uiGate.overlaid())) return;
    const height = await page.evaluate(() => window.__uiGate.fullHeight());
    if (height.full <= viewport.height) return;
    if (height.full > tile * MAX_TILES) warnings.add(`${name} is ${height.full}px tall at ${width}px; captured the first ${tile * MAX_TILES}px`);
    const full = Math.min(height.full, tile * MAX_TILES);
    if (height.full > height.document) await page.setViewportSize({ width, height: full }); // an inner scroll area opens up
    for (let y = 0, n = 1; y < full; y += tile, n += 1) {
      await shoot(full > tile ? `full-${String(n).padStart(2, '0')}` : 'full', { fullPage: true, clip: { x: 0, y, width, height: Math.min(tile, full - y) } });
    }
    await page.setViewportSize(viewport);
  };

  // Presses the real key until focus has gone all the way round. Returns why it could not, if so.
  const walk = async (page, key, min) => {
    const { expected, menu } = await page.evaluate(() => window.__uiGate.begin());
    if (menu) return { skipped: true };
    if (!expected) return {};
    let first, previous, repeats = 0, laps = 0;
    const visits = new Map();
    for (let i = 0; i < 1000; i += 1) {
      await page.keyboard.press(key);
      const stop = await page.evaluate((a) => window.__uiGate.step(a), { minTarget: min });
      if (stop.id === previous) {
        repeats += 1;
        if (repeats < (stop.compound ? 60 : 5)) continue;
        return expected > 1 || stop.id < 0 ? { trap: `${key} does not move focus${stop.name ? ` off ${stop.name}` : ''}` } : {};
      }
      repeats = 0;
      previous = stop.id;
      visits.set(stop.id, (visits.get(stop.id) ?? 0) + 1);
      if (first === undefined) first = stop.id;
      else if (stop.id === first) { // a second lap, in case the page dropped focus halfway
        laps += 1;
        if (laps === 2 || !stop.left) return {};
        visits.clear();
      } else if (visits.get(stop.id) === 3) return { trap: `${key} keeps returning to ${stop.name} and never leaves` };
    }
    return { trap: `${key} did not come full circle in 1000 presses` };
  };

  const motionCheck = async (job) => {
    const view = await open({ ...job, reducedMotion: 'reduce' });
    try {
      const { page } = view;
      await page.evaluate(() => Promise.race([
        Promise.allSettled(document.getAnimations().filter((a) => a.effect?.getComputedTiming?.().endTime !== Infinity).map((a) => a.finished)),
        new Promise((r) => { setTimeout(r, 1500); }),
      ]));
      const moving = await page.evaluate(() => window.__uiGate.moving());
      if (moving.length) return `still moving under reduced motion: ${moving.join(', ')}`;
      const { full } = await page.evaluate(() => window.__uiGate.fullHeight());
      const changes = async (options) => {
        const before = await page.screenshot(options);
        await sleep(500);
        return !before.equals(await page.screenshot(options));
      };
      let changing = await changes();
      if (!changing && full > view.viewport.height && !(await page.evaluate(() => window.__uiGate.overlaid()))) {
        const options = { fullPage: true, clip: { x: 0, y: 0, width: job.width, height: Math.min(full, 6000) } };
        await page.screenshot(options); // lets the page react to the resize first
        changing = await changes(options);
      }
      return changing ? 'pixels keep changing under reduced motion, with no CSS animation to name' : null;
    } finally {
      await view.close();
    }
  };

  const check = async (job) => {
    const { name, state, theme, width, height, capture: captured = captureWidths.has(width), explicit = false } = job;
    let view, count = 0;
    const defaultHeight = width < TOUCH_BELOW ? 844 : 900;
    const sizeLabel = height && height !== defaultHeight ? `${width}x${height}` : width;
    const fail = (rule, detail, waived = []) => { count += 1; found.push({ rule, state: name, theme, width: sizeLabel, detail, waived }); };
    try {
      view = await open(job);
      const { page, touch, viewport } = view, min = touch ? minTarget.mobile : minTarget.desktop;
      const cls = sessionCls(view.shifts);
      if (cls >= MAX_CLS) fail('cls', `layout shift is ${cls.toFixed(2)}, must stay below ${MAX_CLS}`);
      try { await state.verify?.({ page }); } catch (error) { fail('verify', oneLine(error)); }
      if (captured) {
        await capture(job, view);
        // With a menu or modal open the rest of the page is hidden on purpose, so its landmarks are not missing.
        const axe = await new AxeBuilder({ page }).options({ preload: { assets: ['media'] } }) // not stylesheets, which axe would fetch again itself
          .disableRules(await page.evaluate(() => window.__uiGate.overlaid()) ? ['aria-hidden-focus', 'landmark-one-main', 'page-has-heading-one', 'region'] : []).analyze();
        for (const v of axe.violations) {
          for (const n of v.nodes) fail('axe', `${v.id}: ${n.target.flat().join(' >> ')}`, await page.evaluate((a) => window.__uiGate.waivedBy(a), { waivers, rule: 'axe', target: n.target }));
        }
        for (const v of axe.incomplete) for (const n of v.nodes) undecided.push({ rule: v.id, state: name, theme, width: sizeLabel, selector: n.target.flat().join(' >> '), reason: v.help, disposition: '' });
      }
      await page.addStyleTag({ content: '*, *::before, *::after { transition: none !important; }' });
      await page.evaluate(() => { for (const a of document.getAnimations()) { if (a.effect?.getComputedTiming?.().endTime === Infinity) a.pause(); else a.finish(); } });
      const primary = width === 390 || explicit ? (state.primary === undefined ? cfg.primary : state.primary) : null;
      for (const f of await page.evaluate((a) => window.__uiGate.audit(a), { primary, touch, width, minTarget: min, waivers })) fail(f.rule, f.detail, f.waived);
      for (const key of ['Tab', 'Shift+Tab']) {
        const { trap, skipped } = await walk(page, key, min);
        if (skipped) { warnings.add(`${name} opens a menu, where arrow keys move focus; its Tab order was not walked`); break; }
        if (trap) fail('keyboard', trap);
        for (const f of await page.evaluate((a) => window.__uiGate.finish(a), { waivers, complete: !trap })) fail(f.rule, f.detail, f.waived);
        if (trap) break;
      }
      for (let i = 0; i < Math.min(20, await page.evaluate(() => window.__uiGate.plain())); i += 1) {
        const spot = await page.evaluate((a) => window.__uiGate.aim(a), { index: i, waivers });
        if (!spot?.focused || spot.clip.width < 1 || spot.clip.height < 1) continue;
        const focused = await page.screenshot({ clip: spot.clip });
        await page.evaluate(() => document.activeElement.blur());
        if (focused.equals(await page.screenshot({ clip: spot.clip }))) fail('focus', `${spot.name} looks the same with and without focus`, spot.waived);
      }
      await view.settled(); // catches calls the checks themselves set off
      for (const message of new Set(view.scriptErrors)) fail('script', message);
      if (count && !captured) {
        const file = `${safeName(name)}-${theme}-${width}x${viewport.height}.png`, { document: full } = await page.evaluate(() => { scrollTo(0, 0); return window.__uiGate.fullHeight(); });
        await page.screenshot({ path: path.join(cfg.out, 'diagnostics', file), fullPage: true, clip: { x: 0, y: 0, width, height: Math.min(full, 6000) } });
        diagnostics.push(file);
      }
      await view.close();
      if ((width === 390 && viewport.height === 844) || (width === 1440 && viewport.height === 900)) {
        const motion = await motionCheck(job);
        if (motion) fail('motion', motion);
      }
    } catch (error) {
      errors.push({ state: name, detail: `${theme} ${sizeLabel}px: ${oneLine(error)}` });
    } finally {
      await view?.close();
    }
  };

  let widths = [], checkedViewports = [];
  try {
    const workers = Math.max(2, Math.min(6, Math.floor(availableParallelism() / 2)));
    const pool = (jobs, work) => Promise.all(Array.from({ length: workers }, async () => { for (let job; (job = jobs.shift());) await work(job); }));
    const states = Object.entries(cfg.states), breakpoints = new Set(), mediaQueries = new Set();
    const jobsAt = (list) => states.flatMap(([name, state]) => themes.flatMap((theme) => list.map((vp) => (typeof vp === 'number' ? { name, state, theme, width: vp } : { name, state, theme, ...vp }))));
    // A phone, a desktop and each theme can all load different stylesheets.
    await pool(jobsAt([390, 1440]), async (job) => {
      const { name } = job;
      let view;
      try {
        view = await open(job);
        const styles = await view.page.evaluate(() => window.__uiGate.styles());
        styles.queries.flatMap(parseMediaWidths).forEach((b) => breakpoints.add(b));
        styles.queries.forEach((q) => mediaQueries.add(q));
        for (const width of styles.queries.flatMap(unreadableWidths)) warnings.add(`cannot work out the breakpoint ${width}; add its px value to widths`);
        for (const height of styles.queries.flatMap(unreadableHeights)) warnings.add(`cannot work out the height breakpoint ${height}; add a matching { width, height } to viewports`);
        for (const sheet of styles.unread) warnings.add(`cannot read ${sheet}; add its breakpoints to widths`);
        if (styles.containers) warnings.add(`${name} uses @container rules; add viewport widths that cross them to widths`);
        for (const frame of styles.frames) warnings.add(`${name} embeds ${frame}; only axe looks inside frames`);
      } catch (error) {
        errors.push({ state: name, detail: `did not load at ${job.width}px: ${oneLine(error)}` });
      } finally {
        await view?.close();
      }
    });
    if (!errors.length) {
      widths = computeWidths([...breakpoints], [...(cfg.widths ?? []), ...captureWidths]);
      checkedViewports = computeViewports(widths, captureWidths, cfg.viewports ?? []);
      for (const w of uncoveredHeightWarnings([...mediaQueries], checkedViewports)) warnings.add(w);
      await pool(jobsAt(checkedViewports), check);
    }
  } finally {
    await browser.close();
  }

  const used = new Set(), failures = [], excused = [];
  for (const f of found) {
    const i = findWaiver(f, waivers);
    if (i < 0) failures.push(f); else { used.add(i); excused.push({ ...f, reason: waivers[i].reason }); }
  }
  waivers.forEach((w, i) => { if (!used.has(i)) warnings.add(`waiver ${i} (${w.rule}) matched nothing; remove it`); });
  // Judges get the core states, plus any stress state that needs a person's eye.
  const needsEye = new Set([...excused, ...undecided].map((f) => f.state));
  const packet = files.filter((f) => !cfg.states[f.state].stress || needsEye.has(f.state)).sort((a, b) => (a.file < b.file ? -1 : 1));
  if (packet.length > 40) warnings.add(`${packet.length} PNGs is too many for one judge; split the surface or mark stress states`);
  for (const { file } of packet) copyFileSync(path.join(cfg.out, 'captures', file), path.join(cfg.out, 'packet', file));
  // The evidence has to match one commit from start to finish, and the files on disk have to be the ones captured.
  if (git('rev-parse', 'HEAD').trim() !== head) errors.push({ state: '', detail: 'HEAD moved during the run' });
  if (!allowDirty && git('status', '--porcelain')) errors.push({ state: '', detail: 'files changed in the working tree during the run' });
  for (const { file, sha256: hash } of packet) if (sha256(readFileSync(path.join(cfg.out, 'packet', file))) !== hash) errors.push({ state: '', detail: `${file} changed after it was captured` });
  const exit = classifyExit({ errors, failures });
  const report = {
    result: ['pass', 'fail', 'invalid'][exit], head, errors, failures: mergeByWidth(failures), waivers, waived: mergeByWidth(excused),
    undecided: mergeByWidth(undecided), warnings: [...warnings].sort(),
  };
  const customViewports = checkedViewports.filter((v) => v.explicit).map(({ width, height }) => `${width}x${height}`);
  const manifest = { tool: 'ui-gate', head, dirty: changed.length > 0, config: sha256(readFileSync(configPath)), browser: browser.version(), widths, ...(customViewports.length ? { viewports: customViewports } : {}) };
  const save = (file, data) => writeFileSync(path.join(cfg.out, file), `${JSON.stringify(data, null, 2)}\n`);
  save('manifest.json', { ...manifest, files: files.sort((a, b) => (a.file < b.file ? -1 : 1)), diagnostics: diagnostics.sort() });
  save('report.json', report);
  save('packet/manifest.json', { ...manifest, files: packet });
  writeFileSync(path.join(cfg.out, 'packet', 'SHA256SUMS'), packet.map((f) => `${f.sha256}  ${f.file}\n`).join(''));

  for (const e of errors) console.log(`ERROR [${e.state}] ${e.detail}`);
  for (const f of report.failures.slice(0, 60)) console.log(`FAIL ${f.rule} [${f.state} ${f.theme} ${f.widths.join(',')}] ${f.detail}`);
  if (report.failures.length > 60) console.log(`... ${report.failures.length - 60} more in report.json`);
  for (const f of report.waived) console.log(`WAIVED ${f.rule} [${f.state} ${f.theme} ${f.widths.join(',')}] ${f.detail}: ${f.reason}`);
  if (undecided.length) console.log(`UNDECIDED ${report.undecided.length} axe results need a disposition in report.json`);
  for (const w of report.warnings) console.log(`WARN ${w}`);
  console.log(`${report.result}: ${report.failures.length} failures, ${files.length} PNGs (${packet.length} for judges), widths ${widths.join(' ')}, head ${head}`);
  return exit;
}

async function main() {
  const { values, positionals } = parseArgs({ allowPositionals: true, options: { 'allow-dirty': { type: 'boolean', default: false } } });
  if (positionals.length !== 1) throw new Error('usage: ui-gate.mjs <config.mjs> [--allow-dirty]');
  return runGate({ configPath: path.resolve(positionals[0]), allowDirty: values['allow-dirty'] });
}

if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().then((code) => { process.exitCode = code; }, (error) => { console.error(`ui-gate: ${error.message}`); process.exitCode = 2; });
}
