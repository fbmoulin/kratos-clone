# CLAUDE.md — Kratos Clone

Guidance for Claude Code (and any other AI agent) working on this repo.
This file complements (does NOT replace) the user's global `~/.claude/CLAUDE.md`.

---

## Project at a glance

**Kratos Clone** (repo slug still `kratos-clone`) is a fork of
`asimov-academy/Website-Downloader`. The fork adds:
1. A hardened Playwright capture module (`kratos_clone/`) with 5 SPA-recall patches
2. A design-system extraction pipeline (`scripts/`) that produces self-contained
   `design-system.html` showcases with embedded DTCG token JSON
3. An observability layer (`structlog` + browser logger + `/api/client-errors`)
4. Architecture specs for a 6-stage pipeline + OpenAI-driven personalization

The original Flask UI (`app.py` + `downloader.py`) is preserved and still functional.

> **Critical orientation:** when auditing or modifying capture logic, the
> **new code lives in `kratos_clone/capture.py`**. The legacy `downloader.py` is
> the original upstream module, kept for backward compat with the Flask UI.
> Don't waste cycles auditing legacy code unless explicitly asked.

---

## Reading order for new sessions

1. **`docs/AUDIT.md`** — current state, P1/P2 findings, where the body is buried
2. **`ROADMAP.md`** — phased plan
3. **`TODO.md`** — actionable next-sprint items
4. **This file** — conventions + commands
5. **`docs/WORKFLOW.md`** — target architecture (all 6 stages shipped as of 2026-04-27)

---

## Commands

### Capture a site (CLI — new hardened path)
```bash
uv run python -m kratos_clone <url> --output-dir ./capture
# Knobs: --passes {1,2,3} --viewport WxH --headed --no-styles --no-shadow --no-io-polyfill
# Env vars: KCD_VIEWPORT_WIDTH, KCD_NAV_TIMEOUT, KCD_DOM_STABLE_MS, KCD_SCROLL_PASSES,
#           KCD_HEADED, KCD_CAPTURE_COMPUTED_STYLES, KCD_IO_POLYFILL, KCD_SHADOW_WALKER,
#           KCD_BLOCK_ANALYTICS, KCD_LAUNCH_ARGS, LOG_LEVEL, LOG_FORMAT
```

### Generate a design system from a capture
```bash
cd ./capture
cp ../scripts/inventory.py . && cp ../scripts/generate_design_system_v2.py .
python inventory.py > _inventory.json
python generate_design_system_v2.py
# Open ./design-system.html
```

### Run the legacy Flask UI
```bash
uv run python app.py            # http://localhost:5001
LOG_FORMAT=json uv run python app.py     # JSON logs for prod
```

### Lint + format (must pass before push)
```bash
uv run ruff check kratos_clone/ scripts/ app.py
uv run ruff format --check kratos_clone/ scripts/ app.py
```

### Tests
```bash
uv run pytest -q                    # 358 passed + 3 skipped, ~4s (live OpenAI gated)
uv run pytest tests/test_post.py -v # specific file
```

`tests/conftest.py` provides `flask_app` + `client` fixtures via `create_app(start_janitor=False, run_boot_cleanup=False)` — no janitor threads, no boot cleanup, deterministic between tests.

### CI status check
```bash
gh pr checks <PR#> -R fbmoulin/kratos-clone --watch
gh run list --limit 5
```

---

## Conventions (project-specific, beyond global CLAUDE.md)

### Logging
- Always use `logger.info()`, `.warning()`, `.error()` from `structlog` — **never `print()`**.
- Always pass kwargs (`structured`), never f-string interpolation in log messages:
  ```python
  logger.warning("orphan_remove_failed", entry=entry, error=str(e))   # ✅
  logger.warning(f"failed: {entry} {e}")                              # ❌
  ```
- Event names are `snake_case_verb_noun` for greppability.

### Capture module (`kratos_clone/`)
- All tunables go through `CaptureConfig` dataclass with `KCD_*` env-var defaults.
- Init scripts (Patches A, D) are top-level constants `PATCH_A_*` / `PATCH_D_*`.
- Use `await page.add_init_script()` BEFORE `page.goto()` for any page-context script that must run before user JS.
- Network handlers (`_on_response`, `_route_handler`) must `try/except` so a single bad response doesn't crash the capture.
- Asset writes go to `assets/` subdir under output-dir, with hashed filenames via `asset_filename(url)`.

### Frontend (`templates/index.html`)
- Single inline `<script>` block at end of body — no separate JS files (preserves zero-build deploy).
- The browser logger MUST capture `_rawFetch = window.fetch.bind(window)` BEFORE wrapping fetch — otherwise `flush()` falls into a feedback loop with `/api/client-errors`. (Lesson from PR #1 review.)
- Any `fetch` to `/api/client-errors` MUST go through `_rawFetch`, NEVER through the wrapped `window.fetch`.
- All errors caught in the logger MUST also be `try/catch`-wrapped — the logger never throws to the page.

### Backend (`app.py`)
- Endpoints that accept user input check size BEFORE parsing JSON (defense against parser DoS).
- 1 MiB Flask-wide `MAX_CONTENT_LENGTH` is the chunked-transfer-resistant backstop.
- 204 responses MUST have empty body (RFC 9110 §15.3.5). Use `return ("", 204)`, NOT `return jsonify({...}), 204`.
- `request.get_json(silent=True)` (no `force=True`) — `force=True` allows `text/plain` content-type to bypass CORS preflight.

### Generators (`scripts/`)
- Currently single-script style: top-level execution at import. **Don't refactor to a library yet** unless adding tests (Phase 1) — the import-time cost is negligible and the script style is appropriate for one-shot use.
- **IndexError-on-arbitrary-sites is closed** (P1-C, `find_button_by_classes` at `scripts/generate_design_system_v2.py:501`) — every `inv[…]` lookup in the generator is now defensive (`.get()`, `min()`, slicing, or the semantic class-signature helper). What remains for a truly site-agnostic run is copy hardcoding: the header title, section descriptors, and footer URL still say "NexusFlow" / `nexusflow-saas.aura.build` (~4 sites in `generate_design_system_v2.py`), and `find_button_by_classes` uses Tailwind-shape class-fragments (`gradient-to-r`, `neutral-900/`, …). Parameterize those before shipping the generator for a non-NexusFlow capture.

---

## Known issues

> ✅ All 9 P1 audit findings closed. ✅ All 12 P2 closed as of 2026-05-10.
> P0 was zero from the start. Remaining open: **~13 P3** in `docs/AUDIT.md`
> (low / informational — e.g. unused `network_resources` field, CI action
> SHA-pinning, dep upper-bounds).
>
> A second pre-deploy audit ran 2026-05-10 (`docs/PRE_DEPLOY_AUDIT_2026-05-10.md`)
> with separate severity scale: both BLOCKERs fixed in PR #21 + the urllib3
> CVE within M-3 also bumped there. M-3 cryptography portion closed
> transitively by PR #38 (openai 2.32 → 2.38 dropped cryptography from the
> dep closure; `pip-audit -r requirements.txt` reports 0 vulns — historical
> command, `requirements.txt` was removed 2026-08-03; the CI job now runs
> `uv sync --locked --group dev` then `pip-audit` against the synced venv). M-4
> closed by boot-time `rate_limit_storage_misconfigured` warning + WEB_CONCURRENCY
> propagation in entrypoint.sh. M-5 Playwright Chrome-for-Testing partially
> mitigated by launch-arg constant in `kratos_clone/capture.py` (CfT
> memory-reduction flags; sandbox stays on). Remaining: N-4 partial
> (preview endpoint CORS-aware via PR #45/#47; POST endpoints still
> uncovered) + 3 MINOR fully deferred (janitor daemon, dead Procfile,
> `downloader.py` bandit exclusion). Dockerfile HEALTHCHECK (N-6) and
> non-root USER (N-7) closed on `claude/analyze-project-yqoP9`
> — wget-based probe against `/health` + UID/GID 65532 with Playwright
> browsers rehomed to `/opt/ms-playwright` so the USER switch doesn't
> blind them.

---

## Deployment status: LIVE on Render (since 2026-09-26)

**Production URL: https://website-downloader-lv5o.onrender.com** — Render
free tier, service name `website-downloader` (Render appended `-lv5o` since
the bare name collides globally). Region `oregon`. Auto-deploys on every
push to `main` (`autoDeploy: yes`, `trigger: commit`).

**History, so a future session doesn't have to re-derive this:** the repo
had *never* been deployed anywhere from inception through 2026-09-26 —
`render.yaml` sat as an inert Blueprint, `DEPLOY.md`/`RAILWAY_DEPLOY.md`
were unexecuted how-to guides, and every "deploy" reference in this repo's
history (`PRE_DEPLOY_AUDIT_2026-05-10.md`, PR #48 `fix(deploy): unbreak
Docker build`, the `docker image build + smoke` CI job) was readiness work,
confirmed by querying the Render API directly (`list_services` on the
connected account showed 4 unrelated services, none pointing at this repo).
The service was then created the same session, via
`mcp__Render__create_web_service` called directly (NOT via the
`render.yaml` Blueprint flow — that file is currently unused by this
service; a future Blueprint sync would need to reconcile or replace it).

**Env vars set:** `PORT=8080`, `KCD_MAX_CONCURRENT_RENDERS=1`,
`TRUST_PROXY=1` (needed behind Render's reverse proxy — confirmed in boot
logs: `proxy_fix_enabled x_for=1 x_proto=1`), **`OPENAI_API_KEY`** (added
2026-09-26 same session, via `mcp__Render__update_environment_variables`
after Felipe explicitly chose to paste it into chat rather than use the
dashboard — merged, not replaced, so it didn't clobber the other three).
Never echo the key value back in a session transcript or commit it anywhere
in this repo.

**Personalizer access gate (SPEC-KC-ACESSO-001, `personalize/acesso.py`).**
Two more env vars, values never in this repo:
- `PERSONALIZE_ACCESS_TOKEN` — the access secret. **Unset or empty ⇒ the
  personalizer is closed**: `/personalize`, `/api/personalize/structure`,
  `/api/personalize/run`, `/api/personalize/screenshot/...` and
  `/personalize/preview/...` answer 404 and `/`
  hides the personalizer card. Set ⇒ those routes need
  `Authorization: Bearer <secret>` or the `pz_sessao` cookie issued by
  `POST /personalize/entrar` (5/min/IP); anything else gets 401 (the page
  shows a password form). The cookie is `<expires_epoch>.<hmac_sha256>` keyed
  by the secret (12 h, HttpOnly, Secure, SameSite=Strict), so rotating the
  secret ends every session. The secret is never read from the query string.
- `PERSONALIZE_MAX_USD` — per-run OpenAI budget cap for `/api/personalize/run`
  (float, default `0.50`; invalid or non-positive falls back to the default).

Until `PERSONALIZE_ACCESS_TOKEN` is set on the Render service, production
serves the personalizer as closed (404) — the intended default.

**Known quirk: an env-var-only update can wedge a deploy on the free
tier.** Setting `OPENAI_API_KEY` triggered an automatic redeploy
(`dep-darin9e0tbcc73bor040`) that got stuck: the new instance booted
clean (gunicorn listening) then received an unexplained `SIGTERM` ~2s
later, and the deploy sat in `update_in_progress` for 5+ minutes with no
further log lines. The service stayed up throughout — Render kept serving
the *previous* deploy (`dep-darifg8ae00c73aalug0`, still `status: "live"`)
the whole time, so this was not an outage. Recovery: called
`mcp__Render__trigger_deploy` (valid use per its own docs — "redeploying
without a code change"); Render auto-canceled the wedged deploy the
moment the new one queued, and the fresh one completed normally in ~40s.
No root cause identified — possibly free-tier resource contention during
the brief double-instance window (old + new both existing momentarily).
If this recurs, the fix is the same: `trigger_deploy`, don't wait
indefinitely on a deploy that's produced no log activity for a few
minutes past a healthy boot line.

**Verified live via real boot logs** (`mcp__Render__list_logs`), not a
guess: `gunicorn` started, `Listening at: http://0.0.0.0:8080`, worker
booted, and a real request served `GET / → 200, 42904 bytes`.

**Known issue, non-fatal:** boot logs show one ERROR line —
`Control server error: [Errno 13] Permission denied: '/home/app'`. Gunicorn
26's control-socket feature tries to write under `$HOME`, which resolves to
`/home/app` (the non-root `USER app` from the N-7 Dockerfile hardening) but
the directory was never created (`useradd --no-create-home`). The server
boots and serves requests fine regardless — this is a diagnostics feature
failing open, not a request-path failure. Likely fix if it needs closing:
`ENV HOME=/tmp` after the `USER app` switch in the Dockerfile. Not yet
filed as a tracked audit item — do that before fixing it blind.

**Known gap:** `healthCheckPath` is not set on the Render service (the
`create_web_service` MCP tool doesn't expose that parameter) — same gap
`TODO.md` already tracked for the Blueprint path. Render currently promotes
deploys on a TCP socket check, not `/health`. Set it manually via the
dashboard (Settings → Health Check Path → `/health`) if closing this
matters more than it did pre-deploy — it does now, since a health-check
failure on live traffic is a real outage, not a hypothetical.

If asked "what's the link to the app": it's
https://website-downloader-lv5o.onrender.com. If that URL 404s or looks
wrong by the time you're reading this, re-verify with
`mcp__Render__list_services` before answering — don't assume this
paragraph is still current forever.

---

## Personalization module (`personalize/`, Phase 4)

**Status:** SHIPPED 2026-04-27. First real OpenAI integration in the repo.
First module-tested live against the API (`RUN_OPENAI_LIVE=1`).

### Module layout
- `personalize/slots.py` — Step 4 slot extractor (deterministic; no LLM)
- `personalize/sanitize.py` — text/image/HTML hardening (closes audit P2-11)
- `personalize/openai_client.py` — `OpenAIBrandClient` with hard budget cap
- `personalize/patcher.py` — Step 7 BS4 patch applier
- `personalize/pipeline.py` — Step 8 orchestrator
- `personalize/cli.py` + `__main__.py` — `python -m personalize ...`

### Conventions specific to `personalize/`
1. **Always inject the OpenAI client in tests.** `OpenAIBrandClient(openai_client=mock)`. Never call the real API in unit tests; live calls go in `tests/integration/` and are gated by `RUN_OPENAI_LIVE=1`.
2. **Budget guard fires BEFORE the API call** (`_check_budget` raises, then the call happens, then `_record_spend`). Failing API call ⇒ no double-charge to the tracker.
3. **Closed-enum slot IDs in the personalize schema.** The schema is built dynamically from the slot list; the LLM cannot return a `slot_id` that doesn't exist. Don't relax this to a free-form string field.
4. **Every brief field goes into the LLM input via `json.dumps`, never f-string** (P2-11). System prompt does pre-sanitize via `sanitize_brief_text`.
5. **Logo upload allow-lists PNG/JPEG by magic bytes.** SVG is rejected because of inline-script XSS surface. EXIF is stripped before upload.
6. **Each LLM-derived text value runs through `strip_dangerous_html` before DOM write**, even though strict JSON schema means HTML never appears in valid output. Defense-in-depth.

### How to run live (validated 2026-04-27)
```bash
# .env contains OPENAI_API_KEY=sk-... (gitignored, chmod 600)
RUN_OPENAI_LIVE=1 uv run pytest tests/integration -v -s
```
Spent ~\$0.105 for the 2 included live tests. Default `pytest -q` skips them.

### Routes
All gated by `personalize.acesso.require_access` (404 when
`PERSONALIZE_ACCESS_TOKEN` is unset, 401 without the secret).
- `GET /personalize` — intake form (401 ⇒ password form)
- `POST /personalize/entrar` — form field `segredo` → `pz_sessao` cookie, 5/min/IP
- `POST /api/personalize/structure` — JSON brief → 5/min/IP
- `POST /api/personalize/run` — multipart brief+logo → 2/min/IP, 5 MiB cap,
  budget `PERSONALIZE_MAX_USD`
- `GET /personalize/preview/<dir>/<path>` — captured files for the preview iframe
- `GET /api/personalize/screenshot/<dir>?which=before|after` — preview PNG

### Things to NOT do in `personalize/`
- Don't generate synthetic faces for testimonials (EU AI Act Art. 50 + OpenAI usage policies). Use CSS gradient + initials.
- Don't use Assistants API (sunset H1 2026); use Responses API.
- Don't claim cost is "$0.32 per run" without re-verifying — pricing changes.

---

## Patterns to follow

### When adding a new capture knob
1. Add field to `CaptureConfig` with `field(default_factory=lambda: ...)` reading the env var
2. Add `--your-knob` to `kratos_clone/__main__.py` argparse
3. Wire into `capture.py` logic
4. Document the `KCD_*` env var in README + this file's command table

### When adding a new section to design-system generator
1. Verify the data exists in `_inventory.json` (run `inventory.py` once on a fresh capture)
2. Add a `make_section("id", "NN", "Title", "lede")` block in `generate_design_system_v2.py`
3. Render content from inventory data — never hardcode site-specific values
4. Update `coverage` scorecard if the section corresponds to a new DTCG category

### When fixing an audit finding
1. Reference the audit ID in commit message (e.g., "fix: Patch D shadow walker (P1-A)")
2. Update `TODO.md` to check off the item
3. Update `docs/AUDIT.md` to mark the finding RESOLVED with commit SHA
4. Add a regression test (Phase 1 dependency — once tests exist)

---

## Workflow expectations

### Branching
- `main` is protected (squash/rebase merges only, requires CI green).
- Create `feat/X` or `fix/X` or `docs/X` branches; PR-based workflow.
- Felipe (admin) can `gh pr merge --admin` for emergencies — but the rule is PR + status checks for normal work.
- Backups of old branches are **tags** `arquivo/<branch-name>`, not branches.
- No document or workflow cites a branch as the source of a file: cite the commit **SHA** or copy the file into the repo.

### Commits
- **Sole-author by Felipe.** NEVER add `Co-Authored-By: Claude...` trailers.
- Commit messages: `<type>(<scope>): <imperative summary>` then HEREDOC body explaining why.
- Reference audit findings (P1-A, P2-3) when applicable.

### Reviews
- CodeRabbit, Gemini Code Assist, Code Review Doctor auto-review every PR.
- Treat their findings as legitimate signal — PR #1 had 3 Major-severity bugs they caught.

### CI gates
- `Lint (ruff)` — must be green
- `Import + module smoke test` — must be green
- Both are required-status-checks in the branch ruleset.

---

## Personalize preview modal (shipped 2026-06-01, hardened 2026-06-05)

Visual preview of personalize output — 3-tab modal (Inspecionar sandboxed
iframe / Thumb screenshot / Antes-Depois split) backed by two Flask routes.
Merged in **PR #45** (`f73101d`, feature) and **PR #47** (`21e0eaf`, five
post-merge review fixes). Related follow-up: **PR #55** pinned
`KCD_MAX_CONCURRENT_RENDERS=1` for small Render instances.

**Backend surface** (`app.py`):
- `GET /personalize/preview/<dir>/<path:asset>` — serves captured files into
  the iframe. Content-type-aware CSP (`script-src 'none'` on `.svg` only so
  captured SPA JS still runs in `.html`); extension allowlist;
  `_validate_html_dir` realpath confinement; `send_from_directory` native
  protection. Since #47: `Cache-Control: no-cache` on `.html` (revalidate via
  ETag/Last-Modified); top-level CSP guard fires on **any** captured `.html`
  when `Sec-Fetch-Dest != "iframe"`.
- `GET /api/personalize/screenshot/<dir>?which=before|after` — lazy Playwright
  render to PNG. Concurrency-bounded semaphore built in `create_app()`
  (`KCD_MAX_CONCURRENT_RENDERS`, pinned to 1 on Render via #55); atomic
  tempfile + `os.replace`; external requests blocked; 503+Retry-After on
  capacity; structured 500 on render failure. `type="png"` pinned — Playwright
  otherwise infers from the tempfile's `.tmp` suffix.
- `personalize_run` retrofit — shared `_validate_html_dir`; returns
  `html_dir`; **success-gated** `preview-*.png` clear (stale screenshot never
  served after a failed re-run).

**Frontend** (`templates/personalize.html`, zero-build IIFE): result-card +
ARIA dialog (3 `role=tab`s); open/close/Esc/backdrop; **focus trap** (post-#47
excludes `tabIndex < 0` so Shift+Tab can't escape via inactive tab buttons);
**tablist arrow-key nav** (Arrow/Home/End); lazy thumb/compare loaders;
screenshot cache-bust on re-run. Iframe is `sandbox="allow-scripts"` **without**
`allow-same-origin` (opaque origin).

**Tests**: `tests/test_preview_endpoint.py` (preview + screenshot +
`_validate_html_dir` + iframe-vs-top-level CSP/cache differentials, some added
in #47 as replacements for the two weak tests the local review flagged);
`tests/test_render_live.py` (real headless Chromium render, gated
`RUN_PLAYWRIGHT_LIVE=1`, runs on every PR via the `render-live` CI job added
in #47).

**Accepted limitations**:
- **INT-1**: self-hosted `@font-face` webfonts fall back to system fonts in
  the Inspecionar tab — the opaque (null) origin's CORS font fetch doesn't
  match the same-host ACAO header; widening to `*` would re-open R2-PRC002.
  Cosmetic, single-operator; documented inline in `app.py`.
- ArrowRight wrap-around activates the last tab but leaves focus on it (all 3
  reachable).

**Reference artifacts** still in-tree:
`docs/superpowers/specs/2026-05-16-personalize-preview-modal-design.md` +
`docs/superpowers/plans/2026-05-30-personalize-preview-modal.md` — kept as a
worked example of the full superpowers chain (brainstorming → plan-review-cycle
2 rounds, 23 findings disposed → writing-plans 3 reviewer passes →
subagent-driven-development 8 tasks with two-stage reviews → final integration
review). The plan review caught 2 Critical + 8 Major that R1 missed on its
own.

## Skill workflow lessons (from the personalize preview modal, PRs #45/#47)

- **Brainstorming → spec → plan-review-cycle → writing-plans → execute**
  is the rigid superpowers chain. Don't skip plan-review-cycle for
  Alta-complexity work — Round 1 caught 1 Critical and 6 Major bugs in
  the design; Round 2 caught 2 more Critical that R1 missed.
- **plan-review-cycle requires per-finding human approval.** Batch
  approval is a Red Flag per the skill. Walk through severity-ordered;
  Critical/Major must be Resolved or No Plan Change with rationale.
- **Visual companion via browser** (`scripts/start-server.sh
  --project-dir`) is useful for design-direction questions (layout
  mockups, side-by-side patterns). Use terminal for conceptual A/B
  questions. Per-question decision, not per-session.
- **Add `.superpowers/` to .gitignore** before commit — visual companion
  writes scratch HTML to `<project>/.superpowers/brainstorm/`.

---

## UI design system (Phase 8, post-2026-05-16 rebrand)

The two templates share a design token system declared in their respective
`<style>` blocks (`:root { --ink-base, --orange-core, ... }`). Single source of
truth per template — no external CSS file (zero-build constraint preserved).

- **Brand**: "KRATOS CLONE" wordmark (orange "CLONE" with text-shadow glow);
  descriptor per page ("WEBSITE DOWNLOADER" on `/`, "PERSONALIZADOR" on `/personalize`)
- **Display font**: Bricolage Grotesque via Google Fonts (variable, 500+700,
  `display=swap`). DO NOT switch to Space Grotesk / Inter / Geist — they violate
  the `frontend-design` skill's "no AI slop" rule. Pick something equally
  distinctive if replacing.
- **Color palette**: dark base `--ink-base #0a0a14`, ink-elevated card surface,
  vivid orange `--orange-core #ff6b35` with glow variants. Body uses two-radial
  gradient atmosphere. Light mode is intentionally not supported.
- **Motion grammar**: page-load stagger (0/80/160/240ms), CTA pulse (scale
  1↔1.015 every 2.4s, paused on `:hover`), all wrapped in
  `prefers-reduced-motion: reduce` guard. When adding new motion, follow the
  existing keyframes (`kc-fade-up`, `kc-pulse-cta`) and stagger utility classes
  (`.js-stagger js-stagger--N`).
- **Shadow system**: composable via `--shadow-ambient / --shadow-key /
  --shadow-glow`. Resting cards use ambient only; hover lifts to ambient+key+glow.

When adding a new UI component:
1. Invoke `frontend-design` skill to set the aesthetic direction explicitly
2. Optionally delegate the design proposal to `ui-ux-designer` agent with a
   tight brief including the existing tokens + any per-component constraints
3. Integrate via Edit (don't let the agent rewrite files)
4. Verify visually with Playwright MCP smoke test (screenshots to `~/`) before PR
5. Lock a11y + structural contract via `tests/test_template_a11y.py` assertions

The Playwright MCP smoke (load page, take_screenshot, evaluate JS to test
interactions) caught the U6 connector-fill bug pre-PR — keep using it for any
non-trivial UI change.

---

## Things to avoid

- Don't `pip install` anything — use `uv add <pkg>` so it lands in `pyproject.toml` + `uv.lock`.
- Don't add ESLint/Prettier — there's no JS bundle, only a single inline script.
- Don't extend `downloader.py` — that's legacy upstream code. New work goes in `kratos_clone/`.
- Don't claim a feature is "verified" without a test, and don't claim a measurement is "+N%" without an A/B run.
- Don't generate synthetic faces for testimonials in the personalization layer (EU AI Act + OpenAI usage policies).
- Don't write to `extracted/` or `extracted_v2/` directories — they're git-ignored regenerable outputs. Use `./capture` or other ad-hoc dirs for new captures.
- Don't introduce new hex colors in the templates — extend the token system in `:root` and reference via `var(--...)`. Direct hex breaks design coherence.
- Don't break the rebrand: zero new fonts, dark-only theme, orange accent reserved for brand + CTA + active state. Light mode is intentionally out of scope.
- Don't add a build pipeline (webpack/vite/esbuild) — single inline `<script>` and `<style>` per template is the contract.

---

## Pointers to global guidance

The user's global `~/.claude/CLAUDE.md` defines:
- Workflow complexity classification (Trivial / Simples / Média / Alta) and which to plan vs execute directly
- Stack defaults (Next.js + React + TS for new frontends, FastAPI for new Python services, Drizzle/SQLAlchemy ORMs)
- Memory hygiene (`/observe` for headless batches; `MEMORY.md` updates at session close)
- Auth + error retry patterns (~/.claude/runbooks/auth-errors.md)

Project-level rules in this file override defaults where they conflict — e.g., this is a
Flask project (not FastAPI) because it inherits from upstream.
