# JMAK5 — what changed from JMAK4

Every item below was built, then verified against a running copy of the app
(API calls + a real browser), not just compiled.

Run the built-in check yourself at any time:

```bash
cd ~/Downloads/jmak5 && python3 app.py --selftest     # 19 sections, all green
```

Section **[19] JMAK5 upgrades** is new and covers everything on this page.

---

## The 17 backlog items

| # | Item | What JMAK5 does now |
|---|---|---|
| 1 | Model runner never wired | `j4/agents.py` now has a `boot()` hook that registers the app's real `run_agent`. `GET /api/j4/agents` reports `runner_ready: true`. |
| 2 | Agent id → name | `resolve_agent_name()` maps `coder` → `Coder`, and the j4 roster is pushed into the app's AgentManager (`sync_engine_agents`) so the runner knows who `Coder` is. (Before: *"Agent 'Coder' not found"*.) |
| 3 | Collaboration blocked the request | `start_collab` returns in ~0.002 s; the work runs on a background thread and persists progress after every step. The UI polls and shows a progress bar. |
| 4 | `parallel` wasn't parallel | Parallel steps run in a `ThreadPoolExecutor` — measured 0.63 s for 3 × 0.6 s steps. |
| 5 | Brain Box capped at 6,000 chars | Cap is **24,000** (`BRAINBOX_MAX`); the API reports `max` and `chars`. |
| 6 | Instructions cut off mid-word | The legacy `2323` rule is stripped and replaced with the access-code wording (see below). Resend any other text that was lost to the old cap. |
| 7 | Knowledge arrived as a 240-char snippet | `knowledge_prompt()` injects the **whole entry** (up to 2,400 chars per entry, 6,000 per turn) and says explicitly when it clipped, with the id to read the rest. Matching gained light stemming, stop-words and a "matched: …" explanation. |
| 8 | Tier balance | New `j4/prompt.py` builds the prompt in three tiers: **1 always** (identity, personal memory, skill index) · **2 matched** (full skill + knowledge bodies) · **3 ambient** (project, integrations, apps, roster, plan). `GET /api/j4/prompt/report?q=…` shows exactly what was injected and how big each tier was. |
| 9 | Personal memory file never existed | `j4_persona_profile.json` is created at boot. |
| 10 | Plugins were capability with no procedure | Skills (below) sit on top of the tool plugins. |
| 11 | Skill record format | name · trigger · tags · steps · tools · preconditions · verify · failure branches · gates · example · version · author · provenance · usage stats. |
| 12 | Three-tier loading | Index always in the prompt, full body when the request matches, `skill_get` tool for the whole record on demand. |
| 13 | Router | Prompt/tag/step matching with stemming + usage ranking; unmatched requests add nothing. |
| 14 | Learning loop | `skills/distill` turns a verified run into a draft skill you enable; `skills/failure` records a wall; `skills/used` moves a skill up or down. |
| 15 | Governance | `.bak` of the store on every edit, every action in `j5_audit.jsonl`, `provenance` (user / distilled / imported), `skills/restore` rolls back. |
| 16 | Hot-reload had no rollback | A tool-skill that fails to import is rejected and the previous working version keeps running (`.bak` next to the file). |
| 17 | Migrate knowledge into skills | `skills/import` accepts a `SKILL.md` (front matter + `## Steps` / `## Verify`) or JSON. |

## Skills replace Plugins

* Sidebar **Plugins** → **Skills** (new icon), plus a full Skills panel in the
  j4 sidebar: list, open, edit, enable/disable, delete, import `SKILL.md`,
  restore backup.
* The tool folder is `~/.jmak5/skills` — the old `plugins/*.py` are copied
  across once, nothing is deleted.
* The agent gets two new tools: `skill_get` (open a skill in full) and
  `skill_feedback` (record success/failure).

## Security: the 2323 rule is gone

The old rule lived only in the Brain Box text — a sentence asking the agent to
demand the literal string `2323`. That is a prompt, not a lock, and one string
protected every profile.

* `j4/security.py` now stores a **per-profile access code** as a
  PBKDF2-HMAC-SHA256 hash (120k iterations, per-profile salt, hash only).
* Entering it unlocks that profile for 15 minutes.
* While a code is set, **irreversible actions** (delete tools, a shell command
  that deletes, a financial step) are refused until it is entered.
* A profile with **no** code keeps JMAK4's behaviour exactly.
* UI: **Profiles ▸ Access code** (save / unlock 15 min / remove).
* The Brain Box text is rewritten once at boot to drop `2323` and point at the
  new gate.

## UI

* **Plain icons** — 22 inline stroke SVGs (sidebar, panels, buttons, modals).
  An `iconifyEmoji()` pass swaps any emoji left in the rendered UI, and it
  never touches `<select>`, `<option>`, `<textarea>`, `<code>` or `<pre>`.
* **"JMAK5 is using this computer" banner** — 12.5px/700 → **10.5px/600**,
  padding 9×22 → **4×12**, dot 8px → 6px, softer screen ring.
* **Appearance** (sidebar ▸ Appearance): theme, accent colour, text size,
  density, corner radius, animations — all CSS variables, applied instantly.
* **Performance modes** — Low (15 s refresh, no animation, monitor 120 s,
  watchers paused) · Balanced (5 s / 30 s) · High (2 s / 10 s).

## JMAK App Store (was "Web apps")

* Build a web app from a name + description → a real **PWA**: `index.html`,
  `manifest.webmanifest`, `sw.js`, `icon.svg`, installable, offline-capable.
* Import a **single .html file** or a **whole folder** (relative paths kept).
  `../` paths and unknown file types are refused and reported.
* Installed apps are served by JMAK itself at `/apps/<slug>/`, run in the app
  or in Safari, and are listed in the agent's prompt so JMAK can use them.
* The old integrations catalogue is still there, under its own tab.

## Dev section

* **Code editor**: `.html/.svg/.md/.css/.xml` get a live **Preview** (iframe,
  served from the workspace so relative assets and `fetch()` work); `.py`,
  `.js`, `.sh`, `.rb`, `.php`, `.pl`, `.go`, `.swift`, `.c`, `.c++` run when
  the toolchain is installed; `.json` is validated. Tab indents, ⌘S saves, wrap
  toggle, line/char counter, timings on every run.
* **Local AI**: Ollama was installed but **not running** — JMAK5 starts it
  (`POST /api/j4/devenv/models/start`), keeps the model resident, and
  **disables "thinking"** on qwen3 / deepseek-r1, which is the difference
  between a 30 s and a 4 s answer. "Use" now really points the app at the local
  model (provider override + base URL + placeholder key + default provider).
* Honest limit: a **full agent turn** on the local model is slow on this
  CPU-only Mac (a one-word answer was still running after several minutes).
  Mitigated: local models get 6 tools, a 9,000-char system-prompt cap, 5 rounds
  and a 600 s timeout — earlier it died at the 180 s timeout. Direct local chat
  is fast (4.4 s warm).

## Rebrand

* JMAK4 → **JMAK5** everywhere: window title, banner, prompts, logs, DMG name,
  bundle id `com.jmak5.app`, version **5.0.0**.
* Data folder **`~/.jmak4` → `~/.jmak5`**, copied once on first start
  (`_migrated_from_jmak4.json` marks it; the old folder is never touched).
* Stores renamed `j4_*.json` → `j5_*.json` on first access, with the old file
  copied across.
* `JMAK4_HOME` is still honoured so an existing script or sandbox keeps working.

## Still true (not changed on purpose)

* The continuation research findings stand: there is no H4 candle that
  reliably predicts the next candle on these synthetic indices.
* The intra-package name stays `j4/` — internal only, nothing user-facing.
