// Browser-free tests for the visual-ui-scoring-loop gate. The live Chromium fixtures are in evals/visual-ui-scoring-loop.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { after, test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import {
  RULES, classifyExit, computeViewports, computeWidths, dependencyDirs, dirtyFiles, findWaiver, loadDependency, mergeByWidth, parseMediaHeights, parseMediaWidths, safeName, sessionCls, targetSizes, uncoveredHeightWarnings, unreadableHeights, unreadableWidths, validateConfig,
} from '../plugins/engineering-workflows/skills/visual-ui-scoring-loop/scripts/ui-gate.mjs';

const GATE = fileURLToPath(new URL('../plugins/engineering-workflows/skills/visual-ui-scoring-loop/scripts/ui-gate.mjs', import.meta.url));
const tmp = mkdtempSync(path.join(tmpdir(), 'ui-gate-'));
after(() => rmSync(tmp, { recursive: true, force: true }));
const valid = (change = {}) => ({ baseURL: 'http://localhost:4173', out: 'out', api: null, primary: '#v', states: { home: { path: '/', ready: '#v' } }, ...change });
const rejects = (change, pattern) => assert.match(validateConfig(valid(change)).join('\n'), pattern);

test('reads both bounds of a range query', () => {
  assert.deepEqual(parseMediaWidths('(400px <= width <= 800px)'), [400, 800]);
  assert.deepEqual(parseMediaWidths('(600px <= width < 900px)'), [600, 900]);
  assert.deepEqual(parseMediaWidths('(width >= 40em)'), [640]);
});

test('reads classic width queries and ignores other features', () => {
  assert.deepEqual(parseMediaWidths('screen and (min-width: 37.5em) and (max-width: 899.98px)'), [600, 900]);
  assert.deepEqual(parseMediaWidths('(min-width: 600px), (max-width: 320px)'), [600, 320]);
  assert.deepEqual(parseMediaWidths('(min-height: 500px) and (prefers-color-scheme: dark)'), []);
  assert.deepEqual(parseMediaWidths('print'), []);
});

test('works out calc() and says which widths it cannot', () => {
  assert.deepEqual(parseMediaWidths('(min-width: calc(40em + 61px))'), [701]);
  assert.deepEqual(parseMediaWidths('(calc(20em + 10px) <= width < calc(2 * (300px + 100px)))'), [330, 800]);
  assert.deepEqual(parseMediaWidths('(max-width: calc(50rem - 1px / 2))'), [800]);
  assert.deepEqual(parseMediaWidths('((min-width: 10in) and (not (max-width: 500px)))'), [960, 500]);
  assert.deepEqual(unreadableWidths('(min-width: calc(10vw + 500px)) and (max-width: 900px)'), ['calc(10vw + 500px)']);
  assert.deepEqual(parseMediaWidths('(min-width: calc(10vw + 500px)) and (max-width: 900px)'), [900]);
  assert.deepEqual(unreadableWidths('(min-width: 600px) and (min-height: 10vh) and (width)'), []);
});

test('checks both sides of every breakpoint, once each and in order', () => {
  const widths = computeWidths([701, 701, 100, 9000], [905]);
  for (const w of [320, 390, 640, 700, 701, 702, 768, 905, 1024, 1280, 1440]) assert.ok(widths.includes(w), String(w));
  assert.ok(!widths.includes(100) && !widths.includes(9000) && !widths.includes(1101));
  assert.deepEqual(widths, [...new Set(widths)].sort((a, b) => a - b));
});

test('reads height queries and reports unreadable ones', () => {
  assert.deepEqual(parseMediaHeights('(max-height: 450px) and (max-width: 639px)'), [450]);
  assert.deepEqual(parseMediaHeights('(380px <= height <= 700px)'), [380, 700]);
  assert.deepEqual(unreadableHeights('(min-height: 50vh) and (max-height: 450px)'), ['50vh']);
  assert.deepEqual(parseMediaHeights('(min-width: 600px)'), []);
});

test('combines standard widths with custom short viewports without duplicating sizes', () => {
  const vps = computeViewports([390, 1440], new Set([390, 1440]), [{ width: 402, height: 383 }, { width: 390, height: 844 }, { width: 390, height: 677 }]);
  assert.deepEqual(vps, [
    { width: 390, height: 844, capture: true, explicit: true },
    { width: 1440, height: 900, capture: true, explicit: false },
    { width: 402, height: 383, capture: true, explicit: true },
    { width: 390, height: 677, capture: true, explicit: true },
  ]);
});

test('scopes height-breakpoint warnings to viewports matching the query width bounds', () => {
  const mobileOnly = computeViewports([390, 1024, 1440], new Set([390, 1440]), [{ width: 390, height: 677 }]);
  const queries = ['(min-width: 1024px) and (max-height: 700px)', '(max-width: 639px) and (max-height: 700px)'];
  const warns = uncoveredHeightWarnings(queries, mobileOnly);
  assert.equal(warns.length, 1);
  assert.match(warns[0], /700px \(width >= 1024px\)/);
  const withDesktopShort = computeViewports([390, 1024, 1440], new Set([390, 1440]), [{ width: 390, height: 677 }, { width: 1024, height: 680 }]);
  assert.deepEqual(uncoveredHeightWarnings(queries, withDesktopShort), []);
});

test('accepts a minimal config and rejects incomplete ones', () => {
  assert.deepEqual(validateConfig(valid()), []);
  assert.deepEqual(validateConfig(undefined), ['the config must export a default object']);
  rejects({ states: {} }, /at least one state/);
  rejects({ themes: [] }, /themes must list/);
  rejects({ baseURL: undefined }, /baseURL/);
  rejects({ out: '' }, /out must/);
  rejects({ api: undefined }, /api must/);
  rejects({ states: { home: { path: '/' } } }, /home\.ready is missing/);
  rejects({ primary: undefined }, /has no primary/);
  rejects({ states: { 'a b': { path: '/', ready: 'p' }, 'a-b': { path: '/', ready: 'p' } } }, /distinct as file names/);
  rejects({ states: { home: { path: '/', ready: 'p', stress: true } } }, /at least one state without stress/);
  rejects({ allowUnmockedApi: '**/x' }, /allowUnmockedApi must be/);
  rejects({ allowUnmockedApi: [''] }, /allowUnmockedApi must be/);
  assert.deepEqual(validateConfig(valid({ allowUnmockedApi: ['**/i18n/*.json'] })), []);
  rejects({ minTarget: { mobile: 40 } }, /minTarget\.mobile must be a number of at least 44/);
  rejects({ minTarget: { desktop: 20 } }, /minTarget\.desktop must be a number of at least 24/);
  assert.deepEqual(validateConfig(valid({ viewports: [{ width: 402, height: 383 }, { width: 390, height: 677 }] })), []);
  rejects({ viewports: [{ width: 300, height: 400 }] }, /viewports must be/);
  rejects({ viewports: [{ width: 390, height: 200 }] }, /viewports must be/);
  rejects({ viewports: '390x677' }, /viewports must be/);
});

test('an unset target size keeps its default', () => {
  assert.deepEqual(targetSizes(valid()), { mobile: 48, desktop: 24 });
  assert.deepEqual(targetSizes(valid({ minTarget: { mobile: undefined, desktop: null } })), { mobile: 48, desktop: 24 });
  assert.deepEqual(targetSizes(valid({ minTarget: { mobile: 44 } })), { mobile: 44, desktop: 24 });
  for (const mobile of ['48', NaN, Infinity]) rejects({ minTarget: { mobile } }, /minTarget\.mobile must be a number/);
});

test('a waiver needs a known rule, a scope and a reason', () => {
  rejects({ waivers: [{ rule: 'nope', selector: 'a', reason: 'x' }] }, /rule must be one of/);
  rejects({ waivers: [{ rule: 'clip', reason: 'x' }] }, /needs a selector, a state or both/);
  rejects({ waivers: [{ rule: 'clip', selector: 'a', reason: ' ' }] }, /reason is missing/);
  rejects({ waivers: [{ rule: 'clip', state: 'gone', reason: 'x' }] }, /not a defined state/);
  assert.deepEqual(validateConfig(valid({ waivers: [{ rule: 'clip', state: 'home', reason: 'x' }] })), []);
});

test('a waiver covers only what it names', () => {
  const waivers = [{ rule: 'clip', selector: '.a', state: 'home' }, { rule: 'cls', state: 'home' }];
  assert.equal(findWaiver({ rule: 'clip', state: 'home', waived: [0] }, waivers), 0);
  assert.equal(findWaiver({ rule: 'clip', state: 'other', waived: [0] }, waivers), -1);
  assert.equal(findWaiver({ rule: 'clip', state: 'home', waived: [] }, waivers), -1);
  assert.equal(findWaiver({ rule: 'cls', state: 'home' }, waivers), 1);
  assert.equal(findWaiver({ rule: 'axe', state: 'home', waived: [0] }, waivers), -1);
});

test('merges one problem across widths in a stable order', () => {
  const f = (rule, detail, width) => ({ rule, state: 's', theme: 'light', detail, width, waived: [] });
  const merged = mergeByWidth([f('hit', 'b', 768), f('hit', 'b', '390x677'), f('hit', 'a', 390), f('hit', 'b', 390), f('axe', 'z', 390)]);
  assert.deepEqual(merged.map((m) => [m.rule, m.detail, m.widths]), [['axe', 'z', [390]], ['hit', 'a', [390]], ['hit', 'b', ['390x677', 390, 768]]]);
});

test('layout shift is the worst session window, not the sum', () => {
  assert.equal(sessionCls([]), 0);
  assert.equal(sessionCls([{ value: 0.06, time: 0 }, { value: 0.06, time: 5000 }]), 0.06);
  assert.ok(Math.abs(sessionCls([{ value: 0.06, time: 0 }, { value: 0.06, time: 900 }]) - 0.12) < 1e-9);
  const steady = Array.from({ length: 13 }, (_, i) => ({ value: 0.01, time: i * 500 })); // 6s of shifts 0.5s apart
  assert.ok(Math.abs(sessionCls(steady) - 0.1) < 1e-9);
});

test('tells invalid runs, failed checks and passes apart', () => {
  assert.equal(classifyExit({ errors: [{}], failures: [{}] }), 2);
  assert.equal(classifyExit({ errors: [], failures: [{}] }), 1);
  assert.equal(classifyExit({ errors: [], failures: [] }), 0);
});

test('untracked files count as uncommitted', () => {
  assert.deepEqual(dirtyFiles(' M src/a.css\n?? new.txt\n'), ['src/a.css', 'new.txt']);
  assert.deepEqual(dirtyFiles(''), []);
});

test('state names become safe file names', () => {
  assert.equal(safeName('../Über empty / no data'), 'ber-empty-no-data');
  assert.equal(safeName('***'), 'state');
});

test('looks for dependencies in deps, the config, NODE_PATH, then the working directory', () => {
  const dirs = dependencyDirs({ deps: '../lab', configDir: '/repo/ui', nodePath: ['/n1', '/n2'].join(path.delimiter), cwd: '/repo' });
  assert.deepEqual(dirs, ['/repo/lab', '/repo/ui', '/n1', '/n2', '/repo']);
  assert.deepEqual(dependencyDirs({ configDir: '/ui', nodePath: './libs', cwd: '/repo' }), ['/ui', '/repo/libs', '/repo']);
  mkdirSync(path.join(tmp, 'a/node_modules/fake-dep'), { recursive: true });
  writeFileSync(path.join(tmp, 'a/node_modules/fake-dep/index.js'), 'module.exports = { from: "a" };');
  assert.equal(loadDependency(['fake-dep'], [path.join(tmp, 'none'), path.join(tmp, 'a')]).from, 'a');
  assert.equal(loadDependency(['fake-dep'], [path.join(tmp, 'a/node_modules')]).from, 'a');
  assert.throws(() => loadDependency(['fake-dep-2'], [tmp]), /cannot find fake-dep-2 in .*[^]*npm i -D/);
});

test('the example config in the script header is valid', async () => {
  const lines = readFileSync(GATE, 'utf8').split('\n'), from = lines.indexOf('// export default {'), to = lines.indexOf('// };');
  assert.ok(from > 0 && to > from);
  const example = lines.slice(from, to + 1).map((l) => l.replace(/^\/\/ ?/, ''));
  const load = async (name, text) => { const file = path.join(tmp, name); writeFileSync(file, text); return (await import(pathToFileURL(file))).default; };
  assert.deepEqual(validateConfig(await load('example.mjs', example.join('\n'))), []);
  // The commented-out options must hold up too.
  const full = await load('full.mjs', example.map((l) => l.replace(/^(\s*)\/\/ (?=(themes|widths|captureWidths|viewports|minTarget|waivers|deps|contextOptions|setup|allowUnmockedApi):)/, '$1')).join('\n'));
  assert.equal(full.waivers.length, 1);
  assert.ok(RULES.includes(full.waivers[0].rule));
  assert.deepEqual(validateConfig(full), []);
});

test('bad usage and bad configs exit 2 before any browser starts', () => {
  const run = (...args) => spawnSync(process.execPath, [GATE, ...args], { cwd: tmp, encoding: 'utf8' });
  assert.equal(run().status, 2);
  assert.equal(run('missing.mjs').status, 2);
  writeFileSync(path.join(tmp, 'empty.mjs'), 'export default { states: {}, themes: [] };');
  const empty = run('empty.mjs');
  assert.equal(empty.status, 2);
  assert.match(empty.stderr, /at least one state[^]*|themes must list/);
});
