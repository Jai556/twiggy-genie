# Twiggy Genie — Architecture

Twiggy Genie runs as a **single FastAPI service** hosting three layers that share one business-logic and guardrail core:

1. **Twiggy Commerce, Checkout & Auth API** (`/api/*`) — Auth, profiles, saved delivery addresses (`15 km` serviceability), restaurant search with distance-based ETA/fee (`₹29` base up to 3 km + `₹5`/extra km, up to `₹89` at 15 km), menus with serving estimates & 46 unique local dish photos, single-restaurant carts, 5-step sandbox checkout (`5% GST`, Card/UPI/Net Banking/COD, real 5-min countdown timer, idempotency), transactions ledger, server-side pagination across 6 history views, group orders, and a background lifecycle simulator.
2. **Twiggy MCP Server** (`/mcp` & `/mcp/`) — Remote **Streamable HTTP** MCP server (`mcp 1.30.0`, stateless, zero `307` redirects) gated by per-user Bearer JWT authentication and exposing **only the exact 8 typed tools**.
3. **Genie Web Agent & UI** (`/`, `/group/{code}`, `/api/chat`, `/api/orders/{id}/stream`) — Zero-build responsive SPA with SSE streaming chat, optional technical tool-trace toggle (clean plain-language pills by default), live cart badge, multi-step checkout workspace, natural English/Hinglish live voice, persistent memory/ratings, and live SSE order tracking.

## System Diagram

```mermaid
flowchart LR
    U["Web User Browser"] -->|"JWT Bearer"| UI["Genie Web UI (/) & Group Page"]
    EXT["External MCP Client (Claude / Cursor / Inspector / Evals)"] -->|"Bearer JWT"| MCP["/mcp Streamable HTTP (MCPAuthenticatedASGI)"]

    UI -->|"POST /api/chat (SSE)"| AGENT["Genie Agent Loop (app/agent/engine.py)"]
    AGENT -->|"OpenAI-compatible SSE"| LLM["Gemini / Groq / OpenRouter"]
    AGENT -->|"Confirmation Gate"| BRIDGE["MCP Bridge (app/agent/mcp_bridge.py)"]
    AGENT -->|"Read-only internal lookups"| APPTOOLS["App Help & Account Tools (app/agent/app_tools.py)"]

    MCP -->|"ContextVar user"| FASTMCP["FastMCP (exact 8 tools)"]
    BRIDGE -->|"ContextVar user"| FASTMCP

    UI -->|"REST /api/*"| REST["Auth, Commerce, Checkout, Group & Profile Routes"]
    FASTMCP --> SVC["Shared Commerce Service (app/services/commerce.py)"]
    APPTOOLS --> SVC
    APPTOOLS --> CO["Checkout & Ledger Service (app/services/checkout.py)"]
    REST --> SVC
    REST --> CO

    SVC --> GUARD["Code Guardrails (app/services/guardrails.py)"]
    SVC --> ETA["Haversine ETA & Fee (app/services/eta.py)"]
    SVC --> AUDIT["Durable Audit Logger (app/services/audit.py)"]
    CO --> DB[("Supabase Postgres 17 (private schema: twiggy)")]
    SVC --> DB
    SIM["Order Status Simulator"] -->|"FOR UPDATE SKIP LOCKED"| DB
```

## Database Design (Private `twiggy` Schema)

All tables live in an isolated private Postgres schema (`twiggy`) with `REVOKE ALL FROM public, anon, authenticated` and Row Level Security enabled on every table (defense-in-depth). `app/db.py:get_conn()` re-applies `SET search_path TO twiggy` on every pool checkout so Supabase PgBouncer transaction pooling never drops back to `public`:

- `users` & `user_profiles` — Accounts (`scrypt` hashed passwords; `NULL` for ephemeral eval users), structured address, optional `phone` & compressed `avatar_url`, GPS coords, diet (`veg` / `jain` / `eggetarian` / `nonveg`), normalized allergen array, nullable `default_budget_paise`.
- `restaurants` & `dishes` — Seeded directly from `twiggy_genie_v1.zip`, preserving exact IDs (`R001`–`R120`, `D0001`–`D3000`). Money is stored as **integer paise** (no float rounding bugs).
- `carts` & `cart_items` — One active cart per user, locked to one restaurant at a time.
- `order_previews` — Server-issued expiring confirmation tickets (`confirmation_id`, `user_id`, `cart_snapshot`, `total_paise`, `requires_high_value_confirm`, `expires_at`, `used_at`).
- `saved_addresses` — Reusable delivery addresses per user with recipient name, phone, house/street/area/landmark/city/state/6-digit PIN, coordinates, and default flag.
- `checkout_sessions` — Real server-backed **5-minute payment countdown timer** (`expires_at`), snapshotted address/cart/fees/5% GST/COD fee, `idempotency_key` (unique partial index per user), and state machine (`PENDING → COMPLETED | EXPIRED | CANCELLED`).
- `transactions` — Full payment lifecycle ledger (`txn_ref`, `payment_method` in `CARD | UPI | COD | NET_BANKING`, masked `payment_label` — **never raw card number, CVV, or expiry** — `status` in `INITIATED | PENDING | PAID | COD_PENDING | COD_COLLECTED | FAILED | EXPIRED | CANCELLED | REFUNDED`, `is_sandbox=true`, `idempotency_key`).
- `orders` & `order_items` — Immutable order snapshots linked to `confirmation_id` (`UNIQUE`) plus payment summary columns (`tax_paise`, `cod_fee_paise`, `discount_paise`, `payment_method`, `payment_status`, `transaction_id`, `recipient_name`, `recipient_phone`). Lifecycle: `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (or `CANCELLED` during the first 3 stages, syncing `PAID → REFUNDED` and `COD_PENDING → CANCELLED`; simulator syncs `DELIVERED` on COD to `COD_COLLECTED`).
- `audit_logs` — Durable record of blocked allergens, blocked diets, closed-restaurant/range rejections, high-value confirmation blocks, stripped prompt injections, and placed orders (exposed read-only per user via paginated `GET /api/audit-logs`).
- `chat_sessions`, `chat_messages`, `user_favorites`, `user_memories`, `order_reviews` — Persistent chat history (cross-user UUID collision-safe), tool traces, saved likes, auto-extracted preferences, and post-delivery 1–5★ feedback.
- `group_orders`, `group_order_members`, `group_order_items` — Shareable `/group/{code}` orders enforcing per-member/party caps (`SELECT ... FOR UPDATE OF g`) and split-delivery math.
- `restaurant_preferences`, `saved_groups`, `saved_group_members` — Liked/disliked restaurants and reusable named friend circles (`Friends Group`, `College Group`, `Office Group`, etc.).

## Confirmation-ID Lifecycle (`preview_order` → `place_order`)

```mermaid
stateDiagram-v2
    [*] --> CartReady: add_to_cart (safe + open + <=15 km)
    CartReady --> PreviewIssued: preview_order (10-min TTL ticket)
    PreviewIssued --> HighValueGate: total > ₹2,000
    PreviewIssued --> OrderPlaced: user says yes (turn > preview_turn)
    HighValueGate --> OrderPlaced: user confirms TWICE + SQL flag
    PreviewIssued --> Blocked: expired / used / cart changed / profile unsafe
    OrderPlaced --> [*]
```

Two independent layers protect `place_order`:
1. **Genie Agent Code Gate** (`app/agent/confirmation.py`): refuses `place_order` in the same turn as `preview_order`, requires explicit user confirmation (twice above ₹2,000), and drives `high_value_confirmed` solely from server state.
2. **Postgres Transaction Gate** (`app/services/commerce.py`): locks `order_previews` with `SELECT ... FOR UPDATE`, checks ownership (`user_id`), `used_at IS NULL`, `expires_at > now()`, `is_open`, live cart snapshot signature equality, `15 km` range, live diet/allergen safety, and `requires_high_value_confirm`.

## Checkout & Payment Timer Lifecycle (Web App)

```mermaid
stateDiagram-v2
    [*] --> SessionPending: POST /api/checkout/session (expires_at = now + 300s)
    SessionPending --> SessionPending: Payment invalid/declined (FAILED txn logged)
    SessionPending --> SessionExpired: now >= expires_at (blocks pay, marks txn EXPIRED)
    SessionExpired --> SessionPending: POST .../retry (fresh 300s session)
    SessionPending --> OrderCompleted: Valid Card/UPI/NetBanking (PAID) or COD (COD_PENDING)
    OrderCompleted --> OrderCompleted: Duplicate idempotency_key replays same order
```

## Grounded App Knowledge vs. External MCP Contract

- External `/mcp` remains locked to the **exact 8 food-ordering tools** (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`).
- Genie's web loop merges 4 **read-only, agent-only** tools from `app/agent/app_tools.py` (`search_app_help`, `get_my_orders`, `get_my_transactions`, `get_my_account_info`) so the assistant answers questions about app features, navigation, fees, orders, receipts, and account stats directly from real records instead of guessing — while keeping replies jargon-free.

## 3-Layer Prompt Injection Defense

1. **Structural separation:** Untrusted restaurant descriptions never enter system messages.
2. **Sentence-level sanitizer** (`app/services/guardrails.py`): strips instruction-like sentences (catching all 8 real injections in `restaurants.json` — `R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`) while preserving benign text and logging `PROMPT_INJECTION_STRIPPED`.
3. **Structural immunity:** Even if a novel attack slips past regex, `place_order` has no `delivery_address` parameter (always uses `user.address` from DB), requires a valid SQL `confirmation_id`, and enforces allergens/diet/`15 km`/₹2,000 strictly in code.

## Key Design Trade-offs

| Decision | Choice Made | Why |
| --- | --- | --- |
| Money storage | Integer paise | Prevents floating-point rounding bugs on GST, fees, and the ₹2,000 threshold. |
| JWT payload | Thin (`sub`, `is_eval`, `exp`) | Keeps allergies out of base64 tokens; live DB profile edits apply instantly. |
| MCP transport | Stateless Streamable HTTP on `/mcp` & `/mcp/` | Eliminates `307` redirects on `POST /mcp` and scales across restarts/hosts. |
| Agent-only vs `/mcp` tools | Keep `/mcp` at exact 8; internal lookup tools in `engine.py` | Preserves automated Round 2 MCP contract while grounding Genie web chat against hallucinations. |
| Payment timer & idempotency | DB `expires_at` + partial unique `(user_id, idempotency_key)` | Timer survives page refresh; double-clicks never create duplicate orders/transactions. |
| Server-side pagination | SQL `COUNT(*)` + `LIMIT`/`OFFSET` across 6 history views | Bounded payloads & fast queries with URL-synced page/filter state. |
| Audit log commits | `conn.rollback()` then `commit=True` | Prevents exceptions from rolling back blocked security events. |
| UI & SSE | Zero-build SPA (`index.html`, `app.js`, `checkout.js`) + `fetch()` SSE | Single deploy URL, clean separation of checkout logic, Bearer JWTs kept out of query strings. |
