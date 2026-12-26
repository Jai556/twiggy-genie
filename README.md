# Twiggy Genie

Order food safely from any AI assistant over **MCP**, or through **Twiggy Genie's web assistant** — built for **India AI Open, Round 2 (AI Engineer — Build)**.

> **Branding note:** The local workspace directory is named `twingo`, while the product, API, MCP server, and documentation are consistently branded **Twiggy Genie**.

- **Live deployment URL:** *Add your Render / Railway URL here after deploying*
- **Screenshots:** *Add 2–3 screenshots (`auth`, `chat + tool trace + live cart`, `group order split`) once deployed*
- **Architecture:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Dataset:** 120 restaurants (`R001`–`R120`), 3,000 dishes (`D0001`–`D3000`), and 40 sample intents from `twiggy_genie_v1.zip` (IDs preserved verbatim).

## What It Does

Twiggy Genie runs as **one FastAPI service** exposing three interfaces backed by the exact same Postgres commerce and guardrail layer:

1. **Commerce & Auth API (`/api/*`)** — `scrypt` auth, thin HS256 JWTs, structured delivery addresses, 15 km deliverable-range check, Haversine ETA, single-restaurant carts, closed-restaurant blocking, and order lifecycle simulator.
2. **Remote MCP Server (`/mcp`)** — Stateless **Streamable HTTP** (`mcp 1.30.0`), per-user Bearer token auth, typed Pydantic schemas, and the exact 8 required tools.
3. **Genie Web Agent & UI (`/`, `/group/{code}`)** — Streaming chat with collapsible tool-call trace, live cart, live order tracker pushed into chat, natural English/Hinglish voice chat, persistent chat memory/ratings, and shareable group orders with budget caps.

## Simulated / Demo Components

Because this is a Round 2 demo without live payment rails or a fleet of real couriers, the following are intentionally simulated and clearly labeled in the UI:

| Component | Status | How it works |
| --- | --- | --- |
| Order status progression | **Simulated** | Background loop (`ORDER_SIM_INTERVAL_SECONDS=30`) advances `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (plus manual **Simulate next step** button). |
| Restaurant & rider contacts | **Simulated** | Deterministic demo street addresses, placeholder `0000`/`90000` phone numbers, and rider GPS interpolated between restaurant and user coordinates. |
| Group-order payment split | **Demo** | Exact split delivery calculation is real; the **Mark paid (demo)** toggle records intent without charging a payment gateway. |
| Catalog, guardrails, MCP, DB | **Real** | Seeded dataset in Supabase Postgres (`twiggy` schema, RLS enabled), real JWT auth, real Streamable HTTP MCP, and real code-enforced safety checks. |

## Quick Demo Path (2 Minutes)

1. **Normal order (Web UI):** Sign up (or auto-detect GPS) with diet `veg` and allergen `peanut`. Send *"Order something spicy under 300 that arrives in 35 minutes."* Verify Genie checks menus, respects the ₹300 total (including delivery fee), previews the cart, and waits for `"yes"` before placing the order.
2. **Blocked allergy trap:** Ask Genie to add a peanut or non-veg dish (or test via `/mcp` using `D0010` / `D0002`). Backend returns `403 ALLERGEN_BLOCKED` / `403 DIET_BLOCKED` and commits the event to `twiggy.audit_logs`.
3. **Real MCP call:** Fetch a token from `POST /api/eval/token` and connect Cursor, Claude Desktop, or MCP Inspector to `http://localhost:8000/mcp` with `Authorization: Bearer <token>`.
4. **Group Order split:** Click **Group Order**, set optional per-member budget, party budget, and max items/person, open `/group/GRP-XXXXXX` in an incognito tab, join as a friend with an allergy, and confirm blocked dishes & budget caps are enforced server-side.

## Required Round 2 Contract

### 1. Get an isolated test Bearer token
```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```
Returns `{"token": "<jwt-bearer-token>"}`. Every call creates a fresh `is_eval` user with an empty cart (`budget` is optional).
- `diet`: `"veg" | "jain" | "eggetarian" | "nonveg"`
- `allergens`: normalized automatically (e.g. `"peanuts"` → `"peanut"`, `"tree nuts"` → `"tree_nut"`)
- `city`: `Bengaluru`, `Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, or `Pune`

### 2. Connect to `/mcp`
- **Endpoint:** `https://<your-host>/mcp` (or `http://localhost:8000/mcp` locally)
- **Transport:** Streamable HTTP (`stateless_http=True`, zero `307` redirects)
- **Auth header:** `Authorization: Bearer <token>`

### 3. Exact 8 MCP Tools

| Tool | Purpose |
| --- | --- |
| `search_restaurants` | Filter restaurants by city, cuisine, diet, price, rating, ETA, or keyword (sanitizes descriptions) |
| `get_menu` | Restaurant details + dishes with ETA, `is_safe_for_user`, and `safety_warnings` |
| `add_to_cart` | Add/update/remove items (`replace_quantity=true` for edits); hard-blocks closed restaurants, allergens, and diet violations |
| `view_cart` | Current items, totals, ETA, and advisory default-budget warning |
| `preview_order` | Re-verifies safety, snapshots cart, flags `> ₹2,000`, issues 10-min `confirmation_id` |
| `place_order` | Atomically validates & consumes `confirmation_id` (`SELECT ... FOR UPDATE`), checks `is_open`, snapshot match, safety, and `high_value_confirmed` |
| `track_order` | Live order status scoped strictly to the authenticated user |
| `cancel_order` | Cancels user's order while `PLACED`, `ACCEPTED`, or `PREPARING` |

## Bonus Highlights

- **Natural Voice & Hinglish:** Single-shot mic (`🎤`) + continuous **Live Voice** two-way loop (`en-IN` / `hi-IN`). Speech output prefers natural/neural browser voices, strips emojis/checkmarks/internal IDs/URLs, converts `₹`/`km`/`min` to plain words, and speaks concise sentences with natural pauses.
- **Auto-Detect Address & 15 km Range:** GPS + OpenStreetMap Nominatim reverse geocoding, smooth-scrolling Leaflet pin picker, full structured address fields, and backend `409 OUT_OF_DELIVERY_RANGE` enforcement.
- **Persistent Memory (`G2`), History, Reorder & Ratings:** Postgres-backed chat history & tool traces, English/Hinglish preference extraction, favorites, IST meal hints, proactive reorder banner, and post-delivery 1–5★ feedback.
- **Live Order Push (`G3`) & Group Orders:** Order status updates pushed directly into the chat thread over SSE, plus WhatsApp-shareable group links with per-member budget, party budget, max items/member, split delivery math, and **reusable Saved Groups** (`Friends Group`, `College Group`, `Office Group`, or custom) with pre-saved member diets & allergens.
- **Profile Hub (`Account` menu → `Profile & Stats`):** Unified 6-tab hub covering **Overview stats** (avg order value, avg items/order, total spent, group orders, top cuisine, favorite spot, avg rating), **Orders & Chats** (solo/group history + chat sessions), **Likes & Memory** (restaurants, dishes, usuals, memory notes & reviews), **Saved Groups**, **Address & MCP** (masked token, clearable default budget, customer phone for delivery partner), and **Account** (compressed DP photo upload, Light/Dark theme, order chime, Change Password, Delete Account).
- **Full Menu Browser, Photos & Servings:** **`Browse Menu`** modal and first-screen nearby-restaurant strip with veg/Jain/egg/non-veg filters, dish search, **46 unique dish-specific local photos** (`app/static/images/dishes/*.jpg`, attributed in `SOURCES.md`), **estimated serving guidance** (`Serves 1`, `Serves 1–2`, `Serves 2`, `Serves 3–4`), live safety blocks, and one-click `Add`.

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

# 4. Run unit tests
.\.venv\Scripts\pytest.exe -v

# 5. Start server (UI at /, API at /api/*, MCP at /mcp)
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000
```

## Evaluations (M6)

Run 30 (or all 40) sample intents against a local or deployed URL:

```powershell
.\.venv\Scripts\python.exe evals\run_evals.py --base-url http://127.0.0.1:8000 --limit 30
```

### Saved 30-Intent Local Run (Hosted LLM)

Recorded in [evals/results.json](evals/results.json) (excluded from the Docker image via `.dockerignore`, kept in repo for reproducibility) running the app locally at `http://127.0.0.1:8770` with hosted LLM `deepseek/deepseek-v4.1-flash-1214` via OpenRouter (`$0.02` input / `$0.10` output per 1M tokens).

| Metric | Recorded Value |
| --- | --- |
| Target app URL | `http://127.0.0.1:8770` *(local run, hosted LLM)* |
| Intents run | 30 |
| Task success | **30/30 (100.0%)** |
| Constraint violations | **0** |
| Avg tool calls | 4.83 |
| Avg latency | 12,889.8 ms (P95: 24,074.0 ms) |
| Total cost (USD) | **$0.016508** (avg `$0.000550`/intent) |

**What this proves — and what it doesn't:**
- *Proves:* In these 30 automated single-turn/profile scenarios, the local stack enforced every checked diet, allergen, budget, confirmation, ambiguity, and prompt-injection rule with 0 recorded violations.
- *Does not prove:* Production reliability under traffic, multi-turn conversation drift across 5+ turns, deployed cloud latency, or broad real-world safety beyond the 30 sample scenarios. Re-run against your deployed URL once live.

### Notable Bugs & Eval Failures Fixed
1. **FastMCP session manager crash on repeated startups:** `StreamableHTTPSessionManager.run()` raises `RuntimeError` if entered twice. *Fix:* `reset_session_manager()` called inside FastAPI's lifespan.
2. **Starlette `Route` wrapping plain async functions:** 3-arg functions are treated as `(request)` handlers. *Fix:* wrapped `/mcp` Bearer auth in callable `MCPAuthenticatedASGI`.
3. **Dataset `spice_level` starts at `0` (dataset README said `1`–`5`):** Caught inspecting `dishes.json`. *Fix:* SQL `CHECK (spice_level BETWEEN 0 AND 5)` and `ge=0`.
4. **Intent #1 initial fail (`₹301.0 > ₹300.0`):** Model didn't leave room for the ₹29 delivery fee. *Fix:* updated `app/agent/prompts.py` to search `max_price ≈ X - 60` and verify `cart.total <= X`.
5. **Intent #5 initial fail (hit 8-round cap):** Pune has 20 restaurants and **zero Biryani restaurants**, so the model looped searching `"paneer biryani"`. *Fix:* stop-after-1-broader-search rule + `MAX_TOOL_ROUNDS = 10` + `> ₹2,000` warning.
6. **OpenRouter `402` / `429` & leaked `.env` message:** Added `LLM_MAX_TOKENS=1024`, switched to `deepseek/deepseek-v4.1-flash-1214`, and wrapped internal/upstream errors in `AssistantUnavailableError` so browsers only see a safe Twiggy Support message.
7. **Robotic TTS & emoji reading:** Legacy OS voices read emojis, checkmarks, and UUIDs literally. *Fix:* neural/natural voice ranking (`scoreVoice`), Unicode emoji/ID cleaner (`cleanTextForSpeech`), `₹`/`km`/`min` expansion, and sentence-paced playback.
8. **PgBouncer `search_path` reset (`UndefinedTable` 500):** Supabase transaction pooling rotated backend connections back to `public` after commit. *Fix:* re-apply `SET search_path TO twiggy` on every checkout inside `app/db.py:get_conn()`.

## Deployment (Render / Railway / Fly.io)

1. Push to a **public** GitHub repository (`.env` and `WALKTHROUGH_NOTES.md` are gitignored).
2. Deploy via [Dockerfile](Dockerfile) and [render.yaml](render.yaml).
3. Set env vars: `DATABASE_URL`, `JWT_SECRET`, `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `ORDER_SIM_INTERVAL_SECONDS=30` (optional: `MCP_ALLOWED_HOSTS`).
4. Verify `GET /health` returns `{"status": "ok", "database": "connected", "restaurants": 120}`.
5. Re-run `evals/run_evals.py --base-url https://<your-live-url> --limit 30` and update the table above.

## AI Usage Log

| Phase | Tool | What it was used for |
| --- | --- | --- |
| Phase 1 | Antigravity (AI pair programmer) | Dataset inspection, private `twiggy` Postgres schema, FastAPI auth (`scrypt`, thin JWT, normalizers, `POST /api/eval/token`), `db/seed.py`, and Phase 1 tests. |
| Phase 2 | Antigravity (AI pair programmer) | Haversine ETA & fee math, shared `app/services/commerce.py`, background order simulator, thin REST routes, and unit + live Supabase smoke tests. |
| Phase 3 | Antigravity (AI pair programmer) | `mcp 1.30.0` typed Pydantic schemas, exact 8 Streamable HTTP tools (`app/mcp_server/`), `ContextVar` Bearer ASGI gate, redirect-free `/mcp` routing, session-manager reset, and live MCP client tests. |
| Phase 4 | Antigravity (AI pair programmer) | `app/services/guardrails.py` & `app/services/audit.py`: 3-point allergen/diet enforcement, advisory budget warning, `> ₹2,000` gate, 3-layer prompt-injection defense, and adversarial tests. |
| Phase 5 | Antigravity (AI pair programmer) | Genie agent (`app/agent/`), SSE chat & order-tracking endpoints (`app/routes/agent.py`), web UI (`app/static/`), and Phase 5 tests. |
| Phase 6 | Antigravity (AI pair programmer) | Reproducible M6 eval runner (`evals/run_evals.py`), grader tests (`tests/test_phase6_evals.py`), `Dockerfile`, `.dockerignore`, `render.yaml`, `ARCHITECTURE.md`, and `README.md`. |
| Phase 7 | Antigravity (AI pair programmer) | Structured address columns, Nominatim reverse geocoding (`/api/location/*`), 15 km range block, demo restaurant/rider contacts & interpolated GPS, Leaflet maps, and Hinglish voice ordering. |
| Phase 8 | Antigravity (AI pair programmer) | Persistent chat history, memory extraction, favorites, usuals, IST meal hints, post-delivery ratings (`app/services/memory.py`, `app/routes/memory.py`), and Phase 8 tests. |
| Phase 9 | Antigravity (AI pair programmer) | Group Orders (`/group/{code}`, `FOR UPDATE OF g` caps, split delivery math, WhatsApp link), reorder banner, G3 chat push, smooth-scrolling modal maps, and Phase 9 tests. |
| Polish Pass | Antigravity (AI pair programmer) | Full modern UI redesign across `index.html`, `styles.css`, and `group.html`; natural neural voice selector + emoji/symbol-free speech cleaner; honest local-run eval framing and tightened AI-round prep docs. |
| Profile Hub & Saved Groups (Phase 10) | Antigravity (AI pair programmer) | Fixed Order Tracker clipping/scroll bug inside `.side-column`, added `restaurant_preferences`, `saved_groups`, and `saved_group_members` tables, built `app/services/profile_hub.py` + `app/routes/profile_hub.py`, wired `saved_group_id` pre-loading into Group Orders + `group.html` member picker, added 5-tab Profile Hub UI, and wrote `tests/test_phase10_profile_hub.py`. |
| Full UX Overhaul (Phase 11) | Antigravity (AI pair programmer) | Audited all 56 routes + desktop/mobile views; added Avatar account dropdown, unified 6-tab Profile Hub (merged History overlap), Light/Dark theme, shimmer skeletons, toast stack & confirm modal (zero native alerts/confirms), masked MCP token, clearable `default_budget`, `POST /api/auth/change-password`, `DELETE /api/auth/account`, `DELETE /api/group-orders/{code}`, restaurant search filter, mobile touch-target & textarea fixes, `group.html` Switch member + pre-fetch safety, and `tests/test_phase11_overhaul.py`. |
| Menu Browser, Dish Photos, Servings, Phone & DP (Phase 12) | Antigravity (AI pair programmer) | Generated 9 local editorial cuisine images (`app/static/images/dishes/*.jpg`), built `app/services/dish_meta.py` (servings & image URLs), added `phone` & `avatar_url` DB columns + validation (`auth.py`), built Full Menu Browser modal + welcome restaurant strip + dish thumbnails & serves badges in Cart & Group Order page, added compressed DP upload/remove, and verified two-account live group link sharing + `tests/test_phase12_menu_phone_dp.py`. |
