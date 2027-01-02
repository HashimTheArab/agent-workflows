# Execution

Commands run from the product repo. `<skill>` is this skill's directory.

## Set up once

- Node 22.12 or newer (current `@axe-core/playwright` requires it), Git, Playwright 1.45 or newer with its Chromium,
  and `@axe-core/playwright`.
- If the repo does not have them, install them outside it and set `deps` in the config to that directory:

  ```sh
  mkdir -p ../ui-gate-deps && (cd ../ui-gate-deps && npm init -y && npm i playwright @axe-core/playwright && npx playwright install chromium)
  ```

- Add the output directory, such as `.ui-scoring/`, to `.gitignore`. Commit the config, or keep it outside the repo:
  an untracked file fails the gate, because the captures would not match the commit.

## Write the config

Start from the example at the top of `<skill>/scripts/ui-gate.mjs`. What people get wrong:

- `ready` must match only once that state's own data is on screen. `h1` or a spinner lets a half-loaded page through.
- `act` waits for what it opens, and `verify` throws when the outcome is wrong, such as "Copied" after the browser
  refused clipboard access.
- Signed-in pages: save a synthetic account's session and pass `contextOptions: { storageState: 'auth.json' }`, or set
  cookies and permissions in `setup`. Keep the session file out of Git.
- A state meant to show loading sets `pending: true` and a route that never answers: `() => {}`.
- Any fetch or XHR with no fixture stops the run, so real user data cannot leak into a capture. List harmless ones, such
  as translation files, in `allowUnmockedApi`. Data rendered on the server or sent over a WebSocket needs a synthetic
  backend instead; the gate cannot see it.
- A refresh that fails after a good load: `routes` functions get a call count for that page.
  `(route, { call }) => (call === 1 ? route.fulfill({ json: data }) : route.fulfill({ status: 500 }))`, with an `act`
  that presses Refresh.
- Set `widths` for container queries, JavaScript breakpoints, and any stylesheet or breakpoint the gate warns it cannot
  read. Those widths are unchecked until you do.
- Set `viewports` (e.g. `[{ width: 402, height: 383 }, { width: 390, height: 677 }]`) for short in-app webviews or CSS
  `height` media queries; the gate checks `primary` above the fold and captures PNGs at each listed viewport.
- Cover interactive state transitions in Round 1 with `act` + `verify` (e.g. back/reload persistence, navigating to a
  legal/terms page and returning, toggling consent/billing options, scrolling sticky bars past a secondary CTA).
- A tablet-first product should raise `minTarget.desktop` to 44 or more, since touch is only emulated below 768px.
- The gate does not look inside iframes (axe does), at images covering text, or at a menu's arrow keys. Check those by
  hand.

Give each round its own output directory with a name that says nothing about the round, such as `a1`, then `b7`. Each
holds `report.json`, the only copy of the results; `manifest.json`, every capture and its hash; `captures/`;
`diagnostics/`, one PNG per other width that failed; and `packet/`, the part judges may see.

## Old version, for the PR only

```sh
git worktree add --detach ../before "$(git merge-base origin/main HEAD)"
```

Build and serve it, then run the gate from there with the same config, changing only selectors the old markup needs.
Its failures are context. A brand-new surface has no old version; say so in the PR.

## Undecided axe results

The coordinator owns these. `report.json` lists each under `undecided` with its rule, selector and widths. Look at the
PNG, then fill in `disposition`: `ok:` with the reason, or `fix:` with the change. Any `fix:` fails the gate.

## Judge packet

The gate puts what judges may see in `packet/`: core states, plus any stress state with a waiver or an undecided
result. Build one packet per judge in a fresh directory and start the judge there:

```sh
P=$(mktemp -d)
cp -r .ui-scoring/a1/packet "$P/evidence"
cp .ui-scoring/a1/report.json "$P/evidence/"   # after filling in every disposition
cp <skill>/references/rubric.md "$P/"
git rev-parse HEAD > "$P/HEAD_SHA"             # must equal "head" in evidence/manifest.json
mkdir "$P/source" && git archive HEAD . ':(exclude)docs/ui-reviews' | tar -x -C "$P/source"
```

The snapshot has no `.git`, so no commit subject or branch name reaches a judge. Point the live head command at the pull
request ref for the same reason. Exclude any tracked scoreboards, review notes or old captures the same way as
`docs/ui-reviews` above, one `:(exclude)` each, and look through `source/` before starting a judge.

- A page no taller than the screen has only a fold PNG, and so does a state with a menu or modal open.
- Keep it near 20 PNGs and never above 40. Beyond that, split the surface or mark more states `stress`.
- Scan the diff for H4 yourself, drop hits in token files, and put the rest in the brief, so judges need no list of what
  changed. This prints each added color or fixed length as `file:line: text`:

  ```sh
  git diff -U0 "$(git merge-base origin/main HEAD)" HEAD | awk '
    /^\+\+\+ / { file = substr($0, 7); next }
    /^@@ / { split($3, at, ","); line = substr(at[1], 2) - 1; next }
    /^\+/ { print file ":" ++line ": " substr($0, 2) }' |
    grep -Ei '#[0-9a-f]{3,8}([^0-9a-z_-]|$)|(rgb|hsl|hwb|lab|lch|oklab|oklch)a?\(|(margin|padding|gap|inset|top|right|bottom|left)[a-z-]*["'"'"']?:([^;}]*[^a-z0-9_-])?-?[0-9.]+(px|r?em)|-\[-?[0-9.]+(px|r?em)\]'
  ```

- `models.json` sits at the root of the marketplace checkout: `~/.claude/plugins/marketplaces/hashim-workflows` in
  Claude Code, `~/.codex/.tmp/marketplaces/hashim-workflows` in Codex, `~/.omp/plugins/cache/marketplaces/hashim-workflows`
  in omp, or the checkout in OpenCode. Without it, use Opus, Astra and Gemini Neon.

## Native apps

The script covers the web. Meet the same rows with the platform's own tools, and write `report.json` with one entry per
row: passed, failed or could not run. Then fill `packet/` and carry on from [Judge packet](#judge-packet):

```sh
mkdir -p .ui-scoring/a1/packet && cp shots/*.png .ui-scoring/a1/packet/ && cp report.json .ui-scoring/a1/
(cd .ui-scoring/a1/packet && shasum -a 256 *.png > SHA256SUMS &&
  jq -Rn --arg head "$(git rev-parse HEAD)" --arg changes "$(git status --porcelain)" '{tool: "native", head: $head, dirty: ($changes != ""), files: [inputs | split("  ") | {file: .[1], sha256: .[0]}]}' SHA256SUMS > manifest.json)
```

| Row | iOS | Android |
| --- | --- | --- |
| Captures | XCUITest screenshots, smallest and largest supported device | Espresso or Compose screenshots, 320–360dp and a tablet |
| Accessibility, text, targets | `performAccessibilityAudit()`; 44pt; largest Dynamic Type | Accessibility Test Framework; 48dp; 1.3× font or larger |
| Keyboard and focus | VoiceOver order, Full Keyboard Access | TalkBack order, D-pad |
| Reduced motion, late data | Reduce Motion on; delayed stub server | Animator scale 0; delayed stub server |
