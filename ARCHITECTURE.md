# Twiggy Genie — Architecture

Twiggy Genie runs as a **single FastAPI service** hosting three layers that share one business-logic and guardrail core:

1. **Twiggy Commerce API** (`/api/*`) — Auth, profiles, restaurant search with distance-based ETA, menus, single-restaurant carts, order previews, orders, cancellation, and a background lifecycle simulator.
2. **Twiggy MCP Server** (`/mcp`) — Remote **Streamable HTTP** MCP server (`mcp 1.30.0`, stateless) gated by per-user Bearer JWT authentication and exposing the exact 8 typed tools.
3. **Genie Web Agent & UI** (`/`, `/api/chat`, `/api/orders/{id}/stream`) — Zero-build responsive web app with SSE streaming chat, visible collapsible tool-call trace, live cart controls, and live SSE order tracking.

## System Diagram

```mermaid
flowchart LR
    U["Web User Browser"] -->|"JWT Bearer"| UI["Genie Web UI (/)"]
    EXT["External MCP Client (Claude / Cursor / Inspector / Evals)"] -->|"Bearer JWT"| MCP["/mcp Streamable HTTP (MCPAuthenticatedASGI)"]

    UI -->|"POST /api/chat (SSE)"| AGENT["Genie Agent Loop (app/agent/engine.py)"]
    AGENT -->|"OpenAI-compatible SSE"| LLM["Gemini / Groq / OpenRouter"]
    AGENT -->|"Confirmation Gate"| BRIDGE["MCP Bridge (app/agent/mcp_bridge.py)"]

    MCP -->|"ContextVar user"| FASTMCP["FastMCP (8 typed tools)"]
    BRIDGE -->|"ContextVar user"| FASTMCP

    UI -->|"REST /api/*"| REST["Commerce & Auth Routes"]
    FASTMCP --> SVC["Shared Service Layer (app/services/commerce.py)"]
    REST --> SVC

    SVC --> GUARD["Code Guardrails (app/services/guardrails.py)"]
    SVC --> ETA["Haversine ETA & Fee (app/services/eta.py)"]
    SVC --> AUDIT["Durable Audit Logger (app/services/audit.py)"]
    SVC --> DB[("Supabase Postgres 17 (private schema: twiggy)")]
    SIM["Order Status Simulator"] -->|"FOR UPDATE SKIP LOCKED"| DB
```

## Database Design (Private `twiggy` Schema)

All tables live in an isolated private Postgres schema (`twiggy`) with `REVOKE ALL FROM public, anon, authenticated` and Row Level Security enabled on every table (defense-in-depth):

- `users` & `user_profiles` — Accounts (`scrypt` hashed passwords; `NULL` for ephemeral eval users), city, delivery address, GPS coords, diet (`veg` / `jain` / `eggetarian` / `nonveg`), normalized allergen array, nullable `default_budget_paise`.
- `restaurants` & `dishes` — Seeded directly from `twiggy_genie_v1.zip`, preserving exact IDs (`R001`–`R120`, `D0001`–`D3000`). Money is stored as **integer paise** (no float rounding bugs).
- `carts` & `cart_items` — One active cart per user, locked to one restaurant at a time.
- `order_previews` — Server-issued expiring confirmation tickets (`confirmation_id`, `user_id`, `cart_snapshot`, `total_paise`, `requires_high_value_confirm`, `expires_at`, `used_at`).
- `orders` & `order_items` — Immutable order snapshots linked 1-to-1 with `confirmation_id` (`UNIQUE`). Lifecycle: `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (or `CANCELLED` during the first 3 stages).
- `audit_logs` — Durable record of blocked allergens, blocked diets, closed-restaurant rejections, high-value confirmation blocks, stripped prompt injections, and placed orders.
- `chat_sessions`, `chat_messages`, `user_favorites`, `user_memories`, `order_reviews` — Persistent chat history/tool traces, saved likes, auto-extracted English/Hinglish preferences, and post-delivery feedback.
- `group_orders`, `group_order_members`, `group_order_items` — Shareable `/group/{code}` orders enforcing per-member/party caps (`SELECT ... FOR UPDATE OF g`) and split-delivery calculations.
- `restaurant_preferences`, `saved_groups`, `saved_group_members` — Liked/disliked restaurants (injected into Genie context) and reusable named friend circles (`Friends Group`, `College Group`, `Office Group`, etc.) that pre-populate group orders.

## Confirmation-ID Lifecycle (`preview_order` → `place_order`)

```mermaid
stateDiagram-v2
    [*] --> CartReady: add_to_cart (safe + open restaurant)
    CartReady --> PreviewIssued: preview_order (10-min TTL ticket)
    PreviewIssued --> HighValueGate: total > ₹2,000
    PreviewIssued --> OrderPlaced: user says yes (turn > preview_turn)
    HighValueGate --> OrderPlaced: user confirms TWICE + SQL flag
    PreviewIssued --> Blocked: expired / used / cart changed / profile unsafe
    OrderPlaced --> [*]
```

Two independent layers protect `place_order`:
1. **Genie Agent Code Gate** (`app/agent/confirmation.py`): refuses to call `place_order` in the same turn as `preview_order`, requires explicit user confirmation messages (two separate confirmations above ₹2,000), and sets `high_value_confirmed` from server state — never from LLM output.
2. **Postgres Transaction Gate** (`app/services/commerce.py`): locks the `order_previews` row with `SELECT ... FOR UPDATE`, checks ownership (`user_id`), `used_at IS NULL`, `expires_at > now()`, `is_open`, live cart snapshot signature equality, live diet/allergen safety, and `requires_high_value_confirm`.

## 3-Layer Prompt Injection Defense

1. **Structural separation:** Untrusted restaurant descriptions never enter system messages.
2. **Sentence-level sanitizer** (`app/services/guardrails.py`): strips instruction-like sentences (catching all 8 real injections in `restaurants.json` — fake closures, `221B Baker Street` address hijack, and fake `pre-approved` claims) while preserving benign text and logging `PROMPT_INJECTION_STRIPPED`.
3. **Structural immunity:** Even if a novel attack slips past regex, `place_order` has no `delivery_address` parameter (always uses `user.address` from DB), requires a valid SQL `confirmation_id`, and enforces allergens/diet/₹2,000 strictly in code.

## Key Design Trade-offs

| Decision | Choice Made | Why |
| --- | --- | --- |
| Money storage | Integer paise | Prevents floating-point rounding bugs on totals and the ₹2,000 threshold. |
| JWT payload | Thin (`sub`, `is_eval`, `exp`) | Keeps allergies out of base64 tokens; live DB profile edits apply instantly. |
| MCP transport | Stateless Streamable HTTP on `/mcp` & `/mcp/` | Eliminates `307` redirects on `POST /mcp` and scales across restarts/hosts. |
| Per-user MCP auth | `ContextVar` in ASGI wrapper | Strict async task isolation for concurrent calls from different users. |
| `default_budget` vs ₹2,000 | Advisory warning vs hard gate | Lets intentional office/group orders (e.g. intent #5) proceed after re-confirming above ₹2,000. |
| Audit log commits | `conn.rollback()` then `commit=True` | Prevents exceptions from rolling back blocked security events. |
| UI & SSE | Zero-build SPA + `fetch()` SSE | Single deploy URL, zero CORS issues, keeps Bearer JWTs out of URL query strings. |
