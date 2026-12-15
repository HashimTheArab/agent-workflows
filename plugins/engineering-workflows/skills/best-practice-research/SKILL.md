---
name: best-practice-research
description: Use when a choice should follow how leading companies or the industry standard handle it ("best way", "what do X and Y do"), or when an answer depends on facts that may have changed since training (versions, limits, prices, specs).
---

# Best-Practice Research

Two sizes. A **fact** (a version, limit, price, spec, what a library does today) takes the quick path. A **design
question** (how to build, present or run something, where good companies differ) takes the panel when the owner
asks for several models or the choice is costly to undo; otherwise compare the candidates side by side yourself,
since docs for one option are not a comparison. Skip both when no outside source could change a repo-local answer.

## Sources for every path

Read the source page or PDF this session. Search snippets, AI summaries and memory are leads only. If a source is
blocked or missing, try another primary source. Flag anything still unverified and leave it out of the decision.

Check advertised prices and features against the relevant terms, fair use policy, billing docs or API spec.
Check caps and seat minimums for the plan, region and billing period. For regulations, read the official text
in force for the jurisdiction and date.

## Quick path: a fact

1. Start with the user's case. If a repo is involved, check pinned versions, lockfiles, config and current use.
2. Read the official docs, upstream source, standard or release notes that apply. Use third-party posts only
   to fill a gap you can name.
3. Note the date and version of each source. Say when sources are old, disagree or do not match the version in use.
4. Stop at the smallest set of sources that settles the decision.
5. Give the answer first. Cite each key claim next to it, keep source facts apart from your inference, and name what
   is still unknown.

## Panel: how the best do it

### 1. Frame it once

Write one brief that every panelist reads. Save it in a scratch folder with the files it points to, or, where the
session cannot write files, put it in full in each panelist's prompt.

- **The user and the job**: who uses the result, the job it must do for them, the moment they meet it, and our
  scale. Judge every option by that job, not by completeness.
- **What "best" means here**: three to five ranked criteria, such as user effort, upkeep, cost and risk. Panelists
  may challenge them.
- **Today**: how it works now, with the real artifacts: screenshots, the current output, the data for one recent case.
  Keeping today's way is one of the options.
- **The ask**: the problem in the words of whoever raised it, quoted and dated, and the owner's question verbatim.
- **Limits**: platform limits, who may do what, and what must not change.
- **Who to study**: the owner's names, a starting pool from the closest set below, and three of the panelist's own:
  a peer at our scale, a standard-setter, and one that tried the popular way and dropped it. Name the three to five
  things to record for each, such as where it lives, its structure and its cadence for a changelog.
- **The answer**: numbered questions, a worked example built on the real data (a mockup, config, copy or query ready
  to use), rejected alternatives in a line each, and a word cap. Include the source rules above in the brief.
  Give a URL and short quote for each external claim. Return the answer and save it to the named file if possible.
- **Read-only**: no edits, posts or messages to anyone.

### 2. Run the panel

- Use three panelists, or two for a narrow question, each from a different model family (Anthropic, Google, OpenAI)
  where the host offers them. With one family, give each a different lens instead: peers at our scale, the standards,
  failure cases. Use the host's subagent or delegation tool, and follow the repo's rules on which models may run.
  With no subagents, write each lens's answer yourself in turn, finishing one before starting the next, and say the
  panel was one model.
- Give each the same brief and let each research from scratch. None sees another's answer or your own leaning: an
  agent handed a hypothesis tends to return it confirmed.
- If panelists cannot browse, fetch the key pages into the brief folder first and say so in the brief.
- While they run, read the primary sources the decision will rest on: the platform's own limits page and the pages
  the owner named.

### 3. Decide

- Put the answers side by side: where they agree, where they differ, and the claim each difference rests on.
- Open the source of every external claim the decision rests on. Models misremember what companies do and pages
  change, so drop a claim you cannot find on the page and say you dropped it.
- Panelists who all read the same few pages count as one view.
- For each practice you adopt, say why it works for them and whether that condition holds here (scale, team,
  tooling, audience).
- Settle differences on the criteria and the evidence, not by vote. Give one recommendation, not a menu, and mark
  which parts are your inference.
- Keep anything one panelist found that the others missed, and say who found it.

### 4. Report

- The recommendation first, in plain words: what the user gets, then how.
- The worked example on the real data.
- What changes: the source of truth, who does what each time, and what to stop doing.
- Rejected alternatives, one line each with the reason, and where the panel split and why you chose your side.
- What would change the answer, and the cheapest way to test it.
- Cite key claims inline. Group sources by publisher with the URL and date read.
- Share it where the people who act on it will read it. When the question will come up again, distil the lasting
  rules into a domain skill with a sources file, as `service-dashboard-design` does.

## Starting pools

A pool, not the answer: each panelist adds its own.

- Product updates and changelogs: Linear, Cursor, Raycast, Vercel, Stripe, Notion, Figma, Supabase, PostHog, Arc,
  GitHub, Discord.
- Developer platforms, APIs and docs: Stripe, Cloudflare, Vercel, Supabase, GitHub, Twilio, Fly.io.
- Operations, reliability and incidents: Google SRE, Cloudflare, Grafana, Datadog, Discord, Roblox, Netflix,
  incident.io.
- App UI, design systems and onboarding: Apple HIG, Material, Linear, Vercel Geist, Figma, Notion, Raycast.
- Pricing, plans and billing: Stripe, Linear, Vercel, Notion, Figma, Supabase.
- Community and Discord-first products: Discord, Midjourney, OpenCode, T3 Chat, Raycast.
- Security and auth: OWASP, Cloudflare, Google, GitHub, Stripe.
