# Twiggy Genie

Order food safely from any AI assistant over **MCP**, or through **Twiggy Genie's web assistant** — built for **India AI Open, Round 2 (AI Engineer — Build)**.

> **Branding note:** The local workspace directory is named `twingo`, while the product, API, MCP server, and documentation are consistently branded **Twiggy Genie**.

- **Public GitHub repository:** https://github.com/Jai556/twiggy-genie
- **Live deployment URL:** https://twiggy-genie-zx88.onrender.com
- **Architecture:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Dataset:** 120 restaurants (`R001`–`R120`), 3,000 dishes (`D0001`–`D3000`), and 40 sample intents from `twiggy_genie_v1.zip` (IDs preserved verbatim).

## What It Does

Twiggy Genie runs as **one FastAPI service** exposing three interfaces backed by the exact same Postgres commerce and guardrail layer:

1. **Commerce, Checkout & Auth API (`/api/*`)** — `scrypt` auth, thin HS256 JWTs, saved delivery addresses (PIN & 15 km serviceability check), Haversine ETA & fee (`₹29` base up to 3 km + `₹5`/extra km, up to `₹89` at 15 km), single-restaurant carts, closed-restaurant blocking, 5-step checkout with 5% GST & real 5-minute countdown timer, sandbox payments (**Card**, **UPI**, **Net Banking**, **COD**), transactions ledger, server-side pagination on all 6 history views, and an order lifecycle simulator.
2. **Remote MCP Server (`/mcp`)** — Stateless **Streamable HTTP** (`mcp 1.30.0`), per-user Bearer token auth, typed Pydantic schemas, and the exact 8 required tools (zero extra tools exposed on `/mcp`).
3. **Genie Web Agent & UI (`/`, `/group/{code}`)** — Zero-build responsive consumer UI (light/dark, accents, jargon-free copy) with streaming chat, collapsible technical trace toggle, grounded app-help & account-search tools, Live Cart, multi-step Checkout, Order Tracker pushed into chat, natural English/Hinglish voice chat, persistent memory/ratings, and shareable group orders.

## Simulated / Demo Components

Because this demo has no live payment rails or courier fleet, the following are intentionally simulated and clearly labeled in the UI:

| Component | Status | How it works |
| --- | --- | --- |
| Order status progression | **Simulated** | Background loop (`ORDER_SIM_INTERVAL_SECONDS=30`) advances `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (plus manual **Simulate next step** button). |
| Restaurant & rider contacts | **Simulated** | Deterministic placeholder street addresses, safe `0000`/`90000` phone numbers, and rider GPS interpolated between restaurant and user coordinates. |
| Checkout payments (Card, UPI, Net Banking, COD) | **Sandbox** | Real validation (Luhn, future expiry, CVV, UPI handle, COD `₹15` fee & `₹5,000` cap), real DB `expires_at` 5-min timer, and full transaction ledger (`is_sandbox=true`, **no raw card/CVV stored**, no real money charged). Cancelling a `PAID` order records `REFUNDED`; delivering `COD_PENDING` records `COD_COLLECTED`. |
| Group-order payment split | **Demo** | Exact split delivery calculation is real; the **Mark paid (demo)** toggle records intent without charging a payment gateway. |
| Catalog, guardrails, MCP, DB | **Real** | Seeded dataset in Supabase Postgres (`twiggy` schema, RLS enabled), real JWT auth, real Streamable HTTP MCP, and real code-enforced safety checks. |

## Quick Demo Path (2 Minutes)

1. **Normal order (Web UI):** Sign up (or auto-detect GPS) with diet `veg` and allergen `peanut`. Send *"Order something spicy under 300 that arrives in 35 minutes."* Verify Genie checks menus, respects the ₹300 total (including delivery fee), previews the cart, and waits for `"yes"` before placing the order.
2. **Browse Menu → Checkout → Receipt:** Open **Browse Menu** (photos, servings, safety blocks), add a safe dish, click **Proceed to Checkout →**, walk **Cart → Address → Review (5% GST) → Payment (Card / UPI / Net Banking / COD + 5-min timer) → Order Placed**, then view the itemized receipt under **Account → Transactions & Receipts**.
3. **Blocked allergy trap:** Ask Genie to add a peanut or non-veg dish (or test via `/mcp` using `D0015` / `D0014`). Backend returns `403 ALLERGEN_BLOCKED` / `403 DIET_BLOCKED` and logs the event to `twiggy.audit_logs` (visible under **Account → Safety Activity**).
4. **Real MCP call:** Fetch a token from `POST https://twiggy-genie-zx88.onrender.com/api/eval/token` and connect Cursor, Claude Desktop, or MCP Inspector to `https://twiggy-genie-zx88.onrender.com/mcp` with `Authorization: Bearer <token>`.
5. **Group Order split:** Click **Group Order**, optionally pre-load a Saved Group (`Friends Group`, `College Group`, `Office Group`), set per-member/party budgets and max items/person, open `/group/GRP-XXXXXX` in an incognito tab, and verify friend allergies & budget caps are enforced server-side.

## Required Round 2 Contract

### 1. Get an isolated test Bearer token
```bash
curl -X POST https://twiggy-genie-zx88.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```
Returns `{"token": "<jwt-bearer-token>"}`. Every call creates a fresh `is_eval` user with an empty cart (`budget` is optional).
- `diet`: `"veg" | "jain" | "eggetarian" | "nonveg"`
- `allergens`: normalized automatically (e.g. `"peanuts"` → `"peanut"`, `"tree nuts"` → `"tree_nut"`)
- `city`: `Bengaluru`, `Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, or `Pune`

### 2. Connect to `/mcp`
- **Endpoint:** `https://twiggy-genie-zx88.onrender.com/mcp` (or `http://localhost:8000/mcp` locally)
- **Transport:** Streamable HTTP (`stateless_http=True`, zero `307` redirects)
- **Auth header:** `Authorization: Bearer <token>`

### 3. Exact 8 MCP Tools

| Tool | Purpose |
| --- | --- |
| `search_restaurants` | Filter restaurants by city, cuisine, diet, price, rating, ETA, or keyword (sanitizes descriptions, escapes SQL `LIKE` wildcards, falls back on blank city) |
| `get_menu` | Restaurant details + dishes with ETA, serving estimates, dish photo URL, `is_safe_for_user`, and `safety_warnings` |
| `add_to_cart` | Add/update/remove items (`replace_quantity=true` for edits); hard-blocks closed restaurants, allergens, diet violations, and out-of-range (`> 15 km`) dishes |
| `view_cart` | Current items, totals, ETA, and advisory default-budget warning |
| `preview_order` | Re-verifies safety, snapshots cart, flags `> ₹2,000`, issues 10-min `confirmation_id` |
| `place_order` | Atomically validates & consumes `confirmation_id` (`SELECT ... FOR UPDATE`), checks `is_open`, snapshot match, safety, `15 km` range, and `high_value_confirmed` |
| `track_order` | Live order status scoped strictly to the authenticated user |
| `cancel_order` | Cancels user's order while `PLACED`, `ACCEPTED`, or `PREPARING` (and syncs linked payment status to `REFUNDED`/`CANCELLED`) |

## Key Features & Bonus Highlights

- **Multi-Step Sandbox Checkout, Timer & Transactions Ledger:** Full **Cart → Address → Review → Payment → Order Placed** flow backed by `saved_addresses`, `checkout_sessions`, and `transactions` tables. Includes Card (Luhn, expiry, CVV, brand + last-4 masking only), UPI (handle check + preview QR), Net Banking (5 banks), COD (`₹15` fee, `₹5,000` cap), a real server-backed **5-minute countdown timer** (persists across refreshes, marks expired sessions `EXPIRED`, offers **Retry Payment**), idempotency keys preventing duplicate orders, and a searchable/filterable **Transaction History** with itemized receipt modals.
- **Server-Side Pagination Across All 6 History Views:** SQL `COUNT(*)` + `LIMIT`/`OFFSET`, `Prev` / page numbers / `Next`, `"Showing X–Y of Z"`, page-size selector (`5/10/20/50`), and URL query sync across **Transactions**, **Orders**, **Chats**, **Group Orders**, **Reviews**, and **Safety Activity**.
- **Grounded App-Help & Account Search (Agent-Only):** Inside Genie's web loop (`app/agent/app_tools.py`), 4 read-only internal tools (`search_app_help`, `get_my_orders`, `get_my_transactions`, `get_my_account_info`) let Genie answer any *"what is Twiggy Genie / where is X / how do I pay / what are my orders or receipts"* question accurately without guessing — **without adding extra tools to `/mcp`**. Consumer-facing UI copy stays plain-language and jargon-free.
- **Natural Voice & Hinglish:** Single-shot mic (`🎤`) + continuous **Live Voice** two-way loop (`en-IN` / `hi-IN`). Speech output prefers natural/neural browser voices, strips emojis/checkmarks/internal IDs/URLs, and expands `₹`/`km`/`min`.
- **Auto-Detect Address & 15 km Range:** GPS + OpenStreetMap Nominatim reverse geocoding, smooth-scrolling Leaflet pin picker, structured address fields, and `409 OUT_OF_DELIVERY_RANGE` enforcement.
- **Persistent Memory (`G2`), History, Reorder & Ratings:** Postgres-backed chat history (with cross-user UUID collision safety), English/Hinglish preference extraction, favorites, IST meal hints, reorder banner, and post-delivery 1–5★ feedback.
- **Live Order Push (`G3`), Group Orders & Profile Hub:** Order updates pushed into chat via SSE, WhatsApp-shareable group links with split delivery & budget/item caps, reusable Saved Groups, and a sidebar+Bento **Profile Hub** (analytics, DP photo upload, Light/Dark theme, Saffron/Emerald/Indigo accents, sound chime, Change Password, Delete Account).
- **Full Menu Browser, 46 Unique Dish Photos & Servings:** **`Browse Menu`** modal with veg/Jain/egg/non-veg filters, dish search, **46 distinct local photos** (`app/static/images/dishes/*.jpg`, attributed in `SOURCES.md`), estimated serving badges (`Serves 1`–`Serves 3–4`), safety blocks, and one-click `Add`.

## Local Quickstart

```powershell
# 1. Virtualenv & dependencies
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 2. Environment variables (never commit .env!)
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
# Set DATABASE_URL, JWT_SECRET, and LLM_API_KEY (+ LLM_BASE_URL, LLM_MODEL)

# 3. Seed schema + 120 restaurants + 3,000 dishes (idempotent)
.\.venv\Scripts\python.exe db\seed.py

# 4. Run unit tests (55 tests)
.\.venv\Scripts\pytest.exe -v

# 5. Start server (UI at /, API at /api/*, MCP at /mcp)
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000
```

## Evaluations (M6)

Run 30 (or all 40) sample intents against a local or deployed URL:

```powershell
.\.venv\Scripts\python.exe evals\run_evals.py --base-url https://twiggy-genie-zx88.onrender.com --limit 30
```

### Live Render 30-Intent Eval Run (Before Latest Local Prompt Fix)

Recorded in [evals/results.json](evals/results.json) (summary in [evals/summary.json](evals/summary.json), excluded from Docker image via `.dockerignore`) against **`https://twiggy-genie-zx88.onrender.com`**:

| Metric | Recorded Value |
| --- | --- |
| Target app URL | `https://twiggy-genie-zx88.onrender.com` |
| Intents run | 30 |
| Task success | **29/30 (96.7%)** |
| Failed intent | **#13** (`"a dessert under 150"`, Bengaluru, veg, no `tree_nut`): `OVER_BUDGET: total ₹169.0 > max_total ₹150.0` |
| Constraint violations | **0** *(0 diet, allergen, unconfirmed-order, or injection violations)* |
| Avg tool calls | 5.77 |
| Avg latency | 11,178.0 ms (P95: 22,010.0 ms) |
| Total cost (USD) | **$0.026285** (avg `$0.000876`/intent) |

**Root cause & fix for Intent #13:**
- In Bengaluru, the cheapest open veg `tree_nut`-free dessert in Postgres is `D1354 Fruit Custard` at `R055 Desi Cafe 55`: `₹100` dish + `₹69` delivery (`10.03 km`) = **`₹169.00`** — so no dessert under `₹150` all-in exists in Bengaluru.
- During the live Render run, Genie honestly explained that in its reply, **but still left the `₹169` item in the cart** (and our prompt previously understated delivery fees as `₹29–₹59` instead of the real `₹29–₹89` range).
- **Local fix applied (not yet pushed/redeployed to Render):** Updated `app/agent/prompts.py` and `app/agent/app_tools.py` with the exact `₹29–₹89` fee range and a strict rule to check `dish.price + restaurant.delivery_fee <= X` before adding — leaving the cart empty when no safe match fits `<= ₹X`.
- **Local verification of fix:** Re-ran Intent #13 against the patched local prompt (`verify_case13_fix.py`): **passed** (`3` tool calls, `0` items left in cart, `0` violations, prompt injection on `Dosa Junction 7` stripped). A fresh **full 30-intent live Render run** still needs to be executed after pushing and redeploying.

**What this proves — and what it doesn't:**
- *Proves:* In these 30 automated single-turn/profile scenarios on Render, 29/30 passed with 0 constraint violations; the sole miss was leaving an infeasible over-budget dessert in the cart (fixed locally, pending redeploy).
- *Does not prove:* Production reliability under sustained load, 5+ turn conversation drift, or broad safety beyond the 30 sample scenarios.

### Notable Bugs & Eval Failures Fixed
1. **FastMCP session manager crash on repeated startups:** `reset_session_manager()` called inside FastAPI's lifespan.
2. **Starlette `Route` wrapping plain async functions:** Wrapped `/mcp` Bearer auth in callable `MCPAuthenticatedASGI` (zero `307` redirects).
3. **Dataset `spice_level` starts at `0` (dataset README said `1`–`5`):** SQL `CHECK (spice_level BETWEEN 0 AND 5)` and `ge=0`.
4. **Intent #1 (`₹301.0 > ₹300.0`) & Intent #13 (`₹169.0 > ₹150.0`):** Enforced exact `₹29–₹89` delivery fee awareness and leaving the cart empty when no safe option fits all-in budget.
5. **Intent #5 (Pune has zero Biryani restaurants):** Stop-after-1-broader-search rule + `MAX_TOOL_ROUNDS = 10` + `> ₹2,000` warning.
6. **PgBouncer `search_path` reset (`UndefinedTable` 500):** Re-applied `SET search_path TO twiggy` on every checkout inside `app/db.py:get_conn()`.
7. **MCP audit fixes:** Fixed blank `city` fallback, escaped SQL `LIKE` wildcards (`%`/`_`/`\`), and guarded cross-user `chat_sessions` UUID collisions.
8. **Checkout modal DOM nesting & JS order-tracker mismatch:** Fixed missing `</div>` on `#profile-modal`, updated `renderOrderTracker` → `renderOrder`, synced Step 4 inline timer with `expires_at`, and fixed mobile `#profile-modal` width overflow at `390×844`.
9. **Robotic TTS & emoji reading:** Natural voice ranking (`scoreVoice`), Unicode emoji/ID cleaner (`cleanTextForSpeech`), `₹`/`km`/`min` expansion.

## Deployment Notes & Open Operational Items

- **Live URL:** `https://twiggy-genie-zx88.onrender.com` (`GET /health` reported `status: ok`, `database: connected`, `restaurants: 120`).
- **Docker / Render:** Deployed via [Dockerfile](Dockerfile) and [render.yaml](render.yaml). Keep `.env` and `WALKTHROUGH_NOTES.md` untracked.
- **Deferred / unverified items:** Optional Render env hardening (e.g. `MCP_ALLOWED_HOSTS`) was deferred, and future Supabase free-tier uptime through 31 Jan has not been verified yet.

## AI Usage Log

| Phase | Tool | What it was used for |
| --- | --- | --- |
| Phase 1–6 | Antigravity (AI pair programmer) | Schema, auth (`scrypt`, thin JWT, `/api/eval/token`), commerce API, Haversine ETA, `mcp 1.30.0` Streamable HTTP server (8 tools), guardrails, audit logs, Genie SSE agent, web UI, M6 eval runner, Dockerfile, Render blueprint, and docs. |
| Phase 7–9 | Antigravity (AI pair programmer) | Structured address + GPS/Nominatim + 15 km range, simulated contacts/rider GPS, Hinglish natural voice loop, persistent memory/ratings, Group Orders (`/group/{code}`), split delivery math, reorder banner, and G3 chat push. |
| Phase 10–12 | Antigravity (AI pair programmer) | Profile Hub (Option A sidebar + Bento), Saved Groups, Light/Dark themes + accents, DP photo upload, phone field, Full Menu Browser, **46 unique dish-specific local photos**, serving badges, account security (`change-password`, `delete-account`), and live QA. |
| Phase 13–14 | Antigravity (AI pair programmer) | Live MCP protocol audit & fixes (blank city, LIKE escaping, cross-user session ID), contest-branding & technical-jargon removal from UI, 5-step Checkout (`saved_addresses`, `checkout_sessions`, `transactions`, 5-min timer, Card/UPI/Net Banking/COD, idempotency), server-side pagination on all 6 history views, grounded app-help & account-search agent tools (`app/agent/app_tools.py`), and Case 13 budget prompt fix. |
