# Phase 5 — Launch & Visibility Guide

> **Goal:** Convert a working system into a résumé asset people can find, run, and cite. Polish the README, publish `media-crawler-mcp` to PulseMCP, ship three blog posts, and distribute. This is the phase where engineering becomes *evidence*.
> **Duration:** Weeks 11–12
> **You write:** ~60% code/config, ~40% writing and distribution. The hard engineering is done — Phase 5 is packaging and reach.

---

## What Phase 5 Builds (and What It Skips)

| Included | Deferred / never |
| --- | --- |
| README polish: badges, demo gif, quickstart | Hosted SaaS (license forbids it) |
| Publish `media-crawler-mcp` to PulseMCP | Paid tiers, accounts, billing (non-goals) |
| 3 blog posts (2 CN, 1 EN) + distribution | Cross-platform (Reddit/Twitter) crawling |
| `v0.1.0` release tag + CHANGELOG | Anything that implies public data hosting |
| LinkedIn / résumé bullets finalized | — |
| Issues + project board as planning evidence | — |

**The Phase 5 mindset:** every deliverable answers an interviewer's unspoken question — *"can this person ship and communicate, not just code?"*

---

## Prerequisites

- Phase 4 complete: working app + demo mode + demo video.
- Eval table populated (`docs/eval-methodology.md`) — your blog posts and résumé bullets cite these numbers.
- The legal posture is clean: non-commercial disclaimer prominent, no public hosting, PII hashed in the MCP layer.

### Conventions (read once)

| Topic | Use this | Avoid |
| --- | --- | --- |
| Claims in writing | Numbers from the eval table | Round, unsourced "40%" with no methodology link |
| Licensing | "Non-commercial, local-only" stated up front everywhere | Any language implying a hosted service |
| MCP listing | The same package recruiters can `uvx`/clone and run | Listing a server that needs your private cookies to start |
| Distribution | One strong post per platform, linked to the repo | Spamming low-effort cross-posts |
| Résumé bullets | Verb + system + *measured* outcome | Adjective soup ("robust, scalable, cutting-edge") |

**Core invariant:** Do not claim anything you cannot reproduce. The eval methodology doc is your proof; link it from every claim.

---

## Step 1 — README as a Landing Page

The README is the single most-viewed artifact. Treat it as a product page, not a doc dump.

Required top-of-file elements (spec §16.1):

1. One-line pitch + the legal disclaimer block (verbatim from the spec, §15.1).
2. Badges: CI status, nightly-eval result, license, Python version, MCP-compatible.
3. **Demo gif** (10–15s, from the Phase 4 demo) above the fold — this is what gets the star.
4. Architecture diagram (the Phase 4 Excalidraw/Mermaid export).
5. A "Use Green Flags as an MCP server" section (the portfolio hook from Phase 2).
6. Quickstart: `docker compose up -d` → open :3000, plus the CLI one-liner.
7. Eval headline: "0.XX topic coverage, 0.XX citation density on a 30-query set — see [methodology](docs/eval-methodology.md)."

**Learn:** A recruiter spends ~30 seconds on a repo. Gif + one measured number + a clear "what is this" beats three screens of prose.

**Exit check:** Someone who has never seen the project understands what it does, sees it working (gif), and finds the quickstart — all without scrolling past the first screen-and-a-half.

---

## Step 2 — Cut the `v0.1.0` Release

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
# Ensure the tree is clean and tests pass
uv run pytest -q
git tag -a v0.1.0 -m "Green Flags v0.1.0 — multi-agent UGC pitfall researcher"
git push origin v0.1.0
gh release create v0.1.0 --title "v0.1.0" --notes-file CHANGELOG.md
```

Write a `CHANGELOG.md` that tells the build story: Phase 0 → 5, what each unlocked. A release tag is a small thing that signals "this person finishes."

**Exit check:** `gh release view v0.1.0` shows a tagged release with notes.

---

## Step 3 — Publish `media-crawler-mcp` to PulseMCP

The MCP server is the standout résumé line ("standards-compliant, reusable by any MCP client"). Make it independently runnable and list it.

### 3a — Make it self-contained
- `mcp-server/README.md`: tool catalog, transports (`stdio` + `sse`), the Claude Desktop / Cursor config block, and a one-command run.
- Confirm it starts clean with **no** backend and no private cookies for the parts that don't need auth:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
MCP_TRANSPORT=stdio uv run media-crawler-mcp   # no stdout crash, JSON-RPC only
```

- `health_check` must report truthful per-platform readiness (Phase 2) so a new user knows what works before logging in.

### 3b — Submit the listing
- Follow PulseMCP's submission flow; include the tool catalog, the non-commercial disclaimer, and a link to the Claude Desktop transcript from Phase 2.
- Also open a PR to an `awesome-mcp-servers` list.

**Learn:** "I published an MCP server other people can install" is a stronger claim than "I used MCP." The listing is what makes it externally verifiable.

**Exit check:** The server appears on PulseMCP and a fresh clone can run it from the README alone.

---

## Step 4 — The Three Blog Posts

You already have the raw material from earlier phases; Phase 5 is assembling and publishing.

| # | Title | Source phase | Venue |
| --- | --- | --- | --- |
| 1 | 用 MCP 协议封装中文 UGC 数据采集层：为什么我把爬虫从 Agent 后端拆出来 | Phase 2 | 掘金 / 知乎 |
| 2 | 用 Reflection 让你的 Agent 学会自我评估：我如何用 30 条评测集证明它真的变好了 | Phase 3 | 掘金 / 知乎 |
| 3 | Building a Multi-Agent Chinese-UGC Research System with LangGraph + MCP | Phases 1–4 | Medium (EN) |

Each post must:
- Open with the problem hook (general LLMs can't read XHS comment sections).
- Include one real diagram and one real metric (link the eval methodology).
- End with the repo link and the honest non-commercial caveat.

**Learn:** Three focused posts that each teach one thing (MCP boundary / reflection eval / the full architecture) outperform one giant post nobody finishes.

**Exit check:** Three published posts, each linking back to the repo and to a reproducible claim.

---

## Step 5 — Distribution

One deliberate post per channel beats scattershot cross-posting:

- **LinkedIn**: project entry + a short "what I learned" post with the demo gif.
- **Bilibili**: the Phase 4 demo video (CN); optional YouTube (EN) for overseas applications.
- **Hacker News / Reddit r/LocalLLaMA**: "Show HN"-style, lead with the MCP-server angle and the eval methodology, not the crawler.
- **Twitter/X**: thread with the gif + the one headline metric.

**Exit check:** The repo is reachable from your LinkedIn, at least one video platform, and one developer community.

---

## Step 6 — Planning-Evidence Hygiene

Recruiters read the repo's *process*, not just its code.

- Convert the Phase 0–5 roadmap into GitHub Issues / a Projects board (even retroactively) — shows you plan.
- Ensure CI badge is green and the nightly-eval badge reflects a real run.
- Pin the architecture diagram and demo gif in the repo's social preview image.

**Exit check:** The repo's Insights/Projects tab shows deliberate planning, and the social card renders the gif/diagram when shared.

---

## Step 7 — Finalize Résumé Bullets

Refine the spec's draft bullets (§16.4) with your **actual** measured numbers. Pattern: *verb + system + measured outcome*.

```text
Green Flags — Multi-Agent Chinese-UGC Pitfall Researcher (LangGraph · MCP · FastAPI · Next.js · Qdrant)

• Built a 5-agent LangGraph system (Planner/Searcher/Filter/Synthesizer/Reflector) with a
  Self-Refine-style reflection loop; measured +XX% topic coverage over a single-pass baseline
  on a 30-query eval set with LLM-as-judge scoring.

• Shipped a standards-compliant MCP server exposing Xiaohongshu/Zhihu/Tieba as reusable tools;
  published to PulseMCP and verified in Claude Desktop & Cursor.

• Engineered a heuristic + batch-LLM content filter and Qdrant semantic dedup, cutting
  promotional/duplicate noise in agent input by XX% while holding citation validity ≥ 0.95.

• Tier-routed LLM dispatch (DeepSeek for filtering, Claude for synthesis) + Redis caching,
  keeping average per-query cost under ¥0.XX.

• Full stack: FastAPI SSE streaming, LangSmith + OTel tracing, Docker compose, GitHub Actions
  CI with a nightly eval gate.
```

Replace every `XX` with a real number from your eval table — or cut the claim. A bullet with a fake number is worse than no bullet.

**Exit check:** Every résumé bullet maps to something reproducible in the repo or the eval doc.

---

## Phase 5 Exit Criteria

- README reads like a landing page: gif, one metric, quickstart, MCP hook, disclaimer.
- `v0.1.0` tagged and released with a CHANGELOG.
- `media-crawler-mcp` listed on PulseMCP and runnable from a fresh clone.
- Three blog posts published (2 CN, 1 EN), each linking a reproducible claim.
- Distributed to LinkedIn + one video platform + one dev community.
- Issues/Projects board reflects the Phase 0–5 plan.
- Résumé + LinkedIn updated with measured bullets.

**Project-level success (spec §14, Phase 5):** ≥ 50 GitHub stars OR ≥ 1000 blog reads OR ≥ 1 outside contributor/issue. Any one is a win — don't gate your sense of done on stars alone.

---

## The Interview Story Arc (rehearse this)

When asked "tell me about a project," tell it in this order (spec §17.4):

1. **Problem hook** — "ChatGPT can't read the high-value pitfall content buried in Xiaohongshu comments."
2. **Why it's interesting** — "The comments are gold but noisy; the real challenge is the agent layer, not the crawler."
3. **Architecture decision** — "A single ReAct loop couldn't answer 'is this report complete?', so I split it into five agents with a reflection loop."
4. **Standards play** — "I wrapped the data layer as an MCP server so any Claude/Cursor user can reuse it."
5. **Rigor** — "A 30-query eval set + nightly CI proves the reflection loop adds coverage; tier routing cut cost."
6. **Self-aware caveat** — "It depends on a non-commercial crawler, so it's strictly local/self-host — I never deployed it publicly."

You should be able to tell this without notes. That fluency is the real deliverable of Phase 5.

---

## Maintaining the Living Spec

`AvoidPit-Agent-SPEC.md` and `docs/architecture.md` are living documents. Before you close the project, reconcile them with what you actually built — renamed agents, changed schemas, the real platform coverage. A spec that matches the code is itself a staff-level signal: it shows you document like the system is going to outlive you.
