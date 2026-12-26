"""Agent-only grounded knowledge & account-search tools for Twiggy Genie.

IMPORTANT:
These tools are intentionally registered ONLY inside Genie's web assistant loop
(`app/agent/engine.py`) and NOT on the external FastMCP server (`app/mcp_server/server.py`),
so `/mcp` continues to expose the exact 8 food-ordering tools while Genie can accurately
search the entire app guide and the signed-in user's real account data with zero guesswork.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from app.auth.dependencies import AuthenticatedUser
from app.auth.normalizers import paise_to_rupees
from app.db import get_conn
from app.services import checkout, group_orders, memory, profile_hub

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Authoritative, Plain-English App Help & How-To Knowledge Base (zero jargon!)
# ---------------------------------------------------------------------------
APP_HELP_KB: tuple[dict[str, Any], ...] = (
    {
        "id": "about",
        "title": "What Twiggy Genie Is",
        "keywords": ("what is twiggy", "about", "purpose", "used for", "what can you do", "features", "help", "overview", "cities", "cuisines", "how it works"),
        "where": "Home Screen & Genie Assistant Chat",
        "answer": (
            "Twiggy Genie is a smart food-ordering web app that helps you discover restaurants, browse full menus with dish photos and estimated serving sizes, "
            "place safe solo or group orders, track simulated live deliveries, and review payment receipts—by typing, tapping, or natural voice in English or Hinglish. "
            "It currently covers 6 cities (Bengaluru, Chennai, Delhi, Hyderabad, Mumbai, and Pune) with 120 restaurants and 3,000 dishes across 8 cuisines: "
            "South Indian, Healthy, Chinese, North Indian, Seafood, Street Food, Biryani, and Desserts. Note: Pune currently has no Biryani restaurants."
        ),
    },
    {
        "id": "browse_menu",
        "title": "Browse Full Menu, Photos & Servings",
        "keywords": ("browse menu", "full menu", "photos", "images", "servings", "serves", "how many people", "filter", "dish", "search menu", "spice", "veg", "jain"),
        "where": "Top bar → Browse Menu (or View all restaurants on the welcome screen)",
        "answer": (
            "Click 'Browse Menu' in the top bar (or pick a restaurant card on the welcome screen) to switch restaurants, search dishes by name, "
            "and filter by All, Veg, Jain, Egg, or Non-veg. Every dish shows a representative food photo, price, spice level (0–5), rating, "
            "allergens, and an estimated serving badge (Serves 1, Serves 1–2, Serves 2, or Serves 3–4). "
            "Dishes that break your diet or contain your saved allergens are marked Blocked and cannot be added. Tap 'Add' on any safe dish to put it straight in your Live Cart."
        ),
    },
    {
        "id": "chat_ordering",
        "title": "Ordering Through Genie Chat (English & Hinglish)",
        "keywords": ("how to order", "chat", "hinglish", "swap", "remove", "make it two", "quantity", "edit cart", "preview", "confirm", "say yes", "new chat"),
        "where": "Main Genie Assistant panel (click 'New chat' in top bar to start fresh)",
        "answer": (
            "Type or speak naturally in English or Hinglish (for example: 'Order something spicy under 300 in 35 minutes' or 'mujhe 300 ke andar spicy veg chahiye, peanut nahi'). "
            "You can edit your cart across messages ('make it two', 'remove the dosa', 'swap paneer for something less spicy'). "
            "If a request is vague (like 'something nice'), Genie asks one quick clarifying question. "
            "Before placing any order, Genie always shows a cart preview and waits for you to say 'yes' (or 'haan / order kar do')."
        ),
    },
    {
        "id": "safety_rules",
        "title": "Diet, Allergen & Order Safety Checks",
        "keywords": ("allergen", "allergy", "peanut", "dairy", "gluten", "egg", "shellfish", "soy", "tree nut", "diet", "jain", "veg", "eggetarian", "nonveg", "safe", "blocked", "why blocked", "closed", "2000", "high value"),
        "where": "Profile & Settings → Address & Diet (also checked automatically on every order)",
        "answer": (
            "Safety checks run automatically every time you add a dish, preview, or pay: "
            "1) Allergens you select (peanut, dairy, gluten, egg, shellfish, soy, tree nut) are always blocked—never added by mistake. "
            "2) Your diet is strictly respected: Jain allows only Jain-friendly veg dishes, Veg allows only veg, Eggetarian allows veg and egg, Non-veg allows all. "
            "3) Closed restaurants cannot accept orders. "
            "4) Orders above ₹2,000 require an extra confirmation before placing. "
            "5) Suspicious instructions hidden in restaurant descriptions are ignored automatically. "
            "You can see blocked safety events under Account → Safety Activity."
        ),
    },
    {
        "id": "delivery_range_eta",
        "title": "15 km Delivery Range, Fees & ETA",
        "keywords": ("delivery range", "15 km", "distance", "far", "other city", "hyderabad", "bangalore", "bengaluru", "out of range", "eta", "delivery fee", "how long", "minutes"),
        "where": "Live Cart, Checkout Address Check, and Account → Address & Diet",
        "answer": (
            "You can only order from restaurants within 15 km of your selected delivery address. "
            "If you are in Hyderabad and try to order from a Bengaluru restaurant, it will be blocked automatically until you choose a nearby restaurant or update your delivery address. "
            "Delivery ETA combines kitchen preparation time (for the slowest dish in your cart) with travel time based on distance. "
            "Delivery fees are ₹29 up to 3 km, plus ₹5 for each extra km (up to ₹89 at 15 km)."
        ),
    },
    {
        "id": "checkout_flow",
        "title": "Checkout Flow (5 Steps)",
        "keywords": ("checkout", "proceed to checkout", "steps", "gst", "tax", "bill", "review", "confirm order", "duplicate", "double click", "back"),
        "where": "Live Cart → Proceed to Checkout →",
        "answer": (
            "Your Live Cart stays saved even if you refresh the page and shows an item count badge. Click 'Proceed to Checkout →' to go through 5 clear steps: "
            "1) Cart (adjust quantities & see subtotal + delivery + 5% GST estimate), "
            "2) Address (pick a saved address or add/edit one with 15 km delivery check), "
            "3) Review (check every item, price, contact, address, GST 5%, and final total; click Back/Edit anytime without losing your entries), "
            "4) Payment (Card, UPI, Net Banking, or COD with a live 5-minute countdown timer), "
            "5) Confirmed (shows Order ID, Transaction Ref, payment status, ETA, and clears your cart). Duplicate submissions are automatically prevented."
        ),
    },
    {
        "id": "saved_addresses_gps",
        "title": "Saved Addresses, Auto-Detect GPS & Map Pin",
        "keywords": ("address", "gps", "auto detect", "location", "pin", "pincode", "map", "street", "house", "flat", "landmark", "phone", "state", "edit address", "save address"),
        "where": "Checkout → Step 2 Address, or Account → Address & Diet",
        "answer": (
            "You can auto-detect your current location with GPS, drag the map pin to adjust your exact spot (without the map trapping your page scroll), "
            "and fill or edit Label (Home/Work/Other), Recipient Name, Phone Number (for the delivery partner), House/Flat, Street, Area, Landmark, City, State, and 6-digit PIN code. "
            "Saved addresses can be selected, edited, or deleted during Checkout and are checked against the 15 km delivery radius before you pay."
        ),
    },
    {
        "id": "payment_options",
        "title": "Payment Options (Card, UPI, Net Banking, COD)",
        "keywords": ("payment", "pay", "card", "credit", "debit", "visa", "mastercard", "rupay", "upi", "qr", "net banking", "hdfc", "icici", "sbi", "axis", "kotak", "cod", "cash on delivery", "15", "5000", "sandbox", "test mode", "cvv", "safe"),
        "where": "Checkout → Step 4 Payment",
        "answer": (
            "Available payment methods: "
            "• Credit / Debit Card (Visa, Mastercard, RuPay, Amex) — checks card number, expiry, and CVV format. Raw card numbers and CVV are never saved. "
            "• UPI — enter a valid UPI ID (example: name@okaxis) alongside a preview QR. "
            "• Net Banking — HDFC, ICICI, SBI, Axis, and Kotak. "
            "• Cash on Delivery (COD) — adds a ₹15 handling fee and is available for orders up to ₹5,000. Marked COD_PENDING until delivered, then COD_COLLECTED. "
            "Important: Online payments currently run in sandbox/test mode—no real money is charged. (Test tip: card 4242 4242 4242 4242 succeeds; valid card ending 0002 or UPI fail@upi simulates a declined payment.)"
        ),
    },
    {
        "id": "payment_timer",
        "title": "Payment Countdown Timer & Expired Sessions",
        "keywords": ("timer", "countdown", "5 minutes", "expired", "expire", "retry payment", "timeout", "time left", "refresh"),
        "where": "Checkout → Step 4 Payment (top timer badge & inline countdown)",
        "answer": (
            "When you enter Step 4 Payment, a real 5-minute countdown timer starts and stays accurate even if you refresh the page—it never resets back to 05:00. "
            "The badge turns amber under 60 seconds and pulses red under 20 seconds. "
            "When it hits 00:00, payment submission stops, the pending payment is marked EXPIRED in Transaction History, and you can click 'Retry Payment' to start a fresh 5-minute session or go 'Back to Checkout'."
        ),
    },
    {
        "id": "order_tracking_cancel",
        "title": "Order Tracking, Simulated Live Map, Cancel & Refunds",
        "keywords": ("track order", "tracking", "status", "cancel", "refund", "rider", "delivery partner", "contact", "live map", "delivered", "preparing", "out for delivery"),
        "where": "Right-side Order Tracker panel & live updates pushed into Genie Chat",
        "answer": (
            "After placing an order, live status updates progress through PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED and are pushed right into the chat. "
            "The Order Tracker shows a route map, simulated delivery partner profile/location, and placeholder restaurant/rider contact details. "
            "You can cancel an order while it is PLACED, ACCEPTED, or PREPARING. Cancelling a PAID order records a sandbox REFUNDED transaction; cancelling a COD order marks it CANCELLED."
        ),
    },
    {
        "id": "transactions_receipts",
        "title": "Transactions, Receipts & Filters",
        "keywords": ("transaction", "receipt", "txn", "payment history", "paid", "failed", "refunded", "expired", "filter", "date range", "invoice", "bill history"),
        "where": "Account menu → Transactions & Receipts (or Profile & Settings → Transactions)",
        "answer": (
            "Every payment event—Paid, COD Pending, COD Collected, Pending, Failed, Expired, Cancelled, and Refunded—is saved in Transaction History. "
            "You can search by transaction reference, order ID, or restaurant, and filter by Status, Payment Method, and Date Range. "
            "Click any transaction row to open its full itemized receipt and jump straight to the linked order in the Order Tracker."
        ),
    },
    {
        "id": "history_pagination",
        "title": "History Pages & Pagination",
        "keywords": ("history", "order history", "chat history", "group history", "reviews history", "pagination", "page", "next", "previous", "showing", "rows per page", "safety activity"),
        "where": "Account menu → Orders & Chat History / Transactions / Safety Activity",
        "answer": (
            "All history views support search/filters and full pagination with Previous/Next buttons, page numbers, total counts ('Showing 1–10 of 42'), "
            "and a page-size selector (5, 10, 20, or 50 per page). Your current page stays restored when you refresh. "
            "History views include: Orders, Chats, Group Orders, Reviews (under Orders & Chats), Transactions, and Safety Activity."
        ),
    },
    {
        "id": "group_orders",
        "title": "Group Orders & Shareable WhatsApp Link",
        "keywords": ("group order", "friends", "whatsapp", "share link", "split", "individual pays", "host pays", "member budget", "party budget", "max items", "switch member"),
        "where": "Top bar → Group Order (and shareable link /group/GRP-XXXXXX)",
        "answer": (
            "Click 'Group Order' in the top bar to pick a deliverable restaurant, choose Individual Pays (splits delivery fee fairly so each friend pays their own share) "
            "or Host Pays, and optionally set a per-person budget, party budget, and max items per person. "
            "Share the generated link on WhatsApp—friends join with their own name, diet, and allergens, see blocked dishes clearly, add items with photos/servings, "
            "and can switch members safely. Once everyone finishes, click 'Lock & Place Order'."
        ),
    },
    {
        "id": "saved_groups",
        "title": "Saved Groups (Friends, College, Office)",
        "keywords": ("saved group", "friends group", "college group", "office group", "circle", "preset", "members", "reuse group"),
        "where": "Account menu → Saved Groups",
        "answer": (
            "Create reusable friend circles like 'Friends Group', 'College Group', or 'Office Group' under Account → Saved Groups, "
            "save default payment mode/budgets/item limits, and add members once with their diets and allergens. "
            "Next time you open 'Group Order', select that saved group to pre-load everyone automatically."
        ),
    },
    {
        "id": "likes_memory_ratings",
        "title": "Likes, Dislikes, Memory, Usuals, Reorder & Ratings",
        "keywords": ("like", "dislike", "favorite", "heart", "memory", "remember", "usual", "reorder", "rating", "review", "feedback", "stars", "improvements"),
        "where": "Account menu → Likes, Dislikes & Memory (plus heart icon in cart & post-delivery rating card)",
        "answer": (
            "Tap the heart icon on any cart item or rate a delivered order (1–5 stars + feedback tags like 'Too spicy' or 'Fast delivery' + improvement note) "
            "to teach Genie what you like and dislike. You can also like/dislike restaurants and add personal notes (like 'less oil' or 'no coriander'). "
            "Genie remembers these across chats, suggests your usuals on a reorder banner, and avoids disliked restaurants unless you ask."
        ),
    },
    {
        "id": "voice_hinglish",
        "title": "Voice Ordering & Natural Live Voice Chat",
        "keywords": ("voice", "mic", "microphone", "speak", "live voice", "audio", "read aloud", "voice off", "voice on", "robot", "hinglish", "language", "english", "hindi"),
        "where": "Chat header (Language dropdown, Live Voice, Voice On/Off) & Mic icon in composer",
        "answer": (
            "Switch the chat header dropdown between English (IN) and Hinglish (HI). "
            "Tap the mic icon in the chat box to speak a single message instead of typing, or tap 'Live Voice' for a continuous two-way voice conversation where Genie listens and replies aloud automatically. "
            "Speech playback chooses the most natural voice your browser offers and skips emojis, symbols, and internal IDs."
        ),
    },
    {
        "id": "profile_appearance_security",
        "title": "Profile Stats, Photo (DP), Themes, Accents & Account Security",
        "keywords": ("profile", "stats", "average order", "total spent", "dp", "photo", "avatar", "picture", "theme", "dark mode", "light mode", "accent", "saffron", "emerald", "indigo", "sound", "chime", "password", "change password", "delete account", "sign out", "logout", "assistant access", "token"),
        "where": "Top-right Account avatar menu → Profile & Stats / Security & Account",
        "answer": (
            "Open the top-right Account menu for: "
            "• Profile & Stats (total orders, avg order value, avg items, total spent, avg rating, top cuisine, favorite spot, recent order, quick actions). "
            "• Security & Account (upload/remove profile DP photo auto-resized neatly, Light/Dark theme, Saffron/Emerald/Indigo accent color, Order Alerts Sound chime, Change Password, Delete Account). "
            "• Address & Diet (structured address, phone, GPS map pin, diet, allergens, clearable default budget, and a masked access token to connect another AI assistant). "
            "• Technical Tool Trace toggle (Off by default for a clean view; turn On if you want expandable step details)."
        ),
    },
    {
        "id": "privacy_support",
        "title": "Privacy, Account Isolation & Support",
        "keywords": ("privacy", "security", "safe", "support", "contact", "error", "unavailable", "data", "private", "card stored"),
        "where": "Account menu → Security & Account",
        "answer": (
            "Every account's carts, addresses, orders, chats, likes, saved groups, and transactions are kept strictly private to that account. "
            "Raw credit/debit card numbers and CVV codes are never stored. If the assistant is temporarily unavailable, you can still use Browse Menu, Cart, Checkout, and Order Tracker normally, or contact Twiggy Support."
        ),
    },
)

_WORD_RE = re.compile(r"[a-z0-9₹]+")


def search_app_help(query: str, limit: int = 4) -> dict[str, Any]:
    """Return the most relevant authoritative Twiggy Genie help articles for a query."""
    q = (query or "").strip().lower()
    if not q:
        return {"count": len(APP_HELP_KB[:limit]), "topics": list(APP_HELP_KB[:limit])}

    tokens = set(_WORD_RE.findall(q))
    scored: list[tuple[int, dict[str, Any]]] = []
    for item in APP_HELP_KB:
        score = 0
        title_l = item["title"].lower()
        body_l = item["answer"].lower()
        where_l = item["where"].lower()
        for kw in item["keywords"]:
            if kw in q:
                score += 6
            elif tokens & set(_WORD_RE.findall(kw)):
                score += 2
        for tok in tokens:
            if len(tok) < 2:
                continue
            if tok in title_l:
                score += 3
            if tok in where_l:
                score += 2
            if tok in body_l:
                score += 1
        if score > 0:
            scored.append((score, item))

    scored.sort(key=lambda pair: -pair[0])
    chosen = [item for _s, item in scored[: max(1, min(limit, 6))]]
    if not chosen:
        # Always return overview + checkout pointer so Genie grounds answers instead of guessing.
        chosen = [APP_HELP_KB[0], APP_HELP_KB[5], APP_HELP_KB[16]]
    return {
        "query": query,
        "count": len(chosen),
        "topics": [
            {"title": t["title"], "where": t["where"], "details": t["answer"]}
            for t in chosen
        ],
    }


def get_app_tool_schemas() -> list[dict[str, Any]]:
    """OpenAI function schemas for Genie's internal app-help & account-search tools."""
    return [
        {
            "type": "function",
            "function": {
                "name": "search_app_help",
                "description": (
                    "Search Twiggy Genie's official help guide for how the website works, where every feature/button/tab lives, "
                    "delivery range/fees/GST, payment methods (Card, UPI, Net Banking, COD), 5-minute payment timer, group orders, "
                    "saved groups, voice/Hinglish, DP/theme/security, pagination, and safety rules. Always call this before answering "
                    "questions about Twiggy Genie itself so answers are 100% accurate."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "What the user asked about Twiggy Genie (e.g. 'how does payment work', 'where is transaction history', 'what is twiggy').",
                        }
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_my_orders",
                "description": "Search the signed-in user's real Order History (solo and group orders, statuses, payment status, totals, ratings, items).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Optional restaurant, cuisine, or order ID search."},
                        "status": {"type": "string", "description": "Optional status: PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED, CANCELLED."},
                        "page": {"type": "integer", "minimum": 1, "default": 1},
                        "page_size": {"type": "integer", "minimum": 5, "maximum": 20, "default": 10},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_my_transactions",
                "description": "Search the signed-in user's real Transaction History & receipts (TXN ref, amount, payment method, PAID/COD_PENDING/COD_COLLECTED/FAILED/EXPIRED/REFUNDED/CANCELLED, linked order).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Optional TXN ref, restaurant name, or order ID search."},
                        "status": {"type": "string", "description": "Optional status filter: PAID, COD_PENDING, COD_COLLECTED, PENDING, FAILED, EXPIRED, REFUNDED, CANCELLED."},
                        "payment_method": {"type": "string", "description": "Optional method filter: CARD, UPI, NET_BANKING, COD."},
                        "page": {"type": "integer", "minimum": 1, "default": 1},
                        "page_size": {"type": "integer", "minimum": 5, "maximum": 20, "default": 10},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_my_account_info",
                "description": (
                    "Fetch live facts from the signed-in user's own account: "
                    "'overview' (total orders, avg order, spent, avg items, rating, top cuisine/spot, profile), "
                    "'addresses' (saved delivery addresses), "
                    "'preferences' (liked/disliked restaurants, liked dishes, usuals, memories, reviews), "
                    "'saved_groups' (Friends/College/Office circles & members), "
                    "'group_orders' (active & past group orders & split totals), or "
                    "'safety_activity' (blocked allergen/diet/range events)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "section": {
                            "type": "string",
                            "enum": ["overview", "addresses", "preferences", "saved_groups", "group_orders", "safety_activity"],
                            "description": "Which section of the user's account to read.",
                        }
                    },
                    "required": ["section"],
                },
            },
        },
    ]


APP_TOOL_NAMES = {
    "search_app_help",
    "get_my_orders",
    "get_my_transactions",
    "get_my_account_info",
}


def _run_app_tool_sync(user: AuthenticatedUser, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "search_app_help":
        return search_app_help(str(args.get("query", "")))

    with get_conn() as conn:
        if name == "get_my_orders":
            return profile_hub.get_order_history_paginated(
                conn,
                user.id,
                page=int(args.get("page") or 1),
                page_size=int(args.get("page_size") or 10),
                q=args.get("query"),
                status_filter=args.get("status"),
            )
        if name == "get_my_transactions":
            return checkout.list_transactions(
                conn,
                user.id,
                page=int(args.get("page") or 1),
                page_size=int(args.get("page_size") or 10),
                q=args.get("query"),
                status_filter=args.get("status"),
                method=args.get("payment_method"),
            )
        if name == "get_my_account_info":
            section = str(args.get("section") or "overview").strip().lower()
            if section == "overview":
                stats = profile_hub.get_profile_overview(conn, user.id)
                return {
                    "section": "overview",
                    "profile": {
                        "email": user.email,
                        "city": user.city,
                        "address": user.address,
                        "phone": user.phone,
                        "diet": user.diet,
                        "allergens": user.allergens,
                        "default_budget": paise_to_rupees(user.default_budget_paise),
                    },
                    "stats": stats,
                }
            if section == "addresses":
                items = checkout.list_addresses(conn, user.id)
                return {"section": "addresses", "count": len(items), "addresses": items}
            if section == "preferences":
                return {
                    "section": "preferences",
                    "restaurants": profile_hub.list_restaurant_preferences(conn, user.id),
                    "liked_dishes": memory.list_favorites(conn, user.id),
                    "usuals": memory.get_usual_dishes(conn, user.id),
                    "memories": memory.list_memories(conn, user.id),
                    "reviews": memory.list_user_reviews_paginated(conn, user.id, page=1, page_size=10),
                }
            if section == "saved_groups":
                groups = profile_hub.list_saved_groups(conn, user.id)
                return {"section": "saved_groups", "count": len(groups), "groups": groups}
            if section == "group_orders":
                return {
                    "section": "group_orders",
                    **group_orders.list_host_group_orders_paginated(conn, user, page=1, page_size=10),
                }
            if section == "safety_activity":
                return {
                    "section": "safety_activity",
                    **checkout.list_user_audit_logs(conn, user.id, page=1, page_size=10),
                }
            raise ValueError(f"Unknown section '{section}'.")

    raise ValueError(f"Unknown app tool '{name}'.")


async def call_app_tool_as_user(
    user: AuthenticatedUser, name: str, args: dict[str, Any]
) -> tuple[bool, dict[str, Any] | str]:
    try:
        data = await asyncio.to_thread(_run_app_tool_sync, user, name, args)
        return False, data
    except ValueError as exc:
        return True, str(exc)
    except Exception:
        logger.exception("Unexpected error in app tool=%s", name)
        return True, "Unable to look up that information right now. Please try again in a moment."
