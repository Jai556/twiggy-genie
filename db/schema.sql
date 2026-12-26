-- Twiggy Genie — Postgres Schema (isolated private schema `twiggy`)
--
-- Why a dedicated `twiggy` schema?
-- 1. Keeps Twiggy Genie completely isolated from any other tables in `public`.
-- 2. Private schemas are NOT exposed by Supabase's PostgREST Data API by default.
-- 3. RLS is enabled on every table below as defense-in-depth (zero anon/authenticated grants).
--
-- Why integer paise for money?
-- Storing ₹343 as 34300 paise avoids floating-point rounding bugs (e.g. 0.1 + 0.2 != 0.3)
-- when checking budgets, cart totals, and the ₹2,000 high-value confirmation threshold.

create schema if not exists twiggy;

revoke all on schema twiggy from public, anon, authenticated;

-- ---------------------------------------------------------------------------
-- 1. Users & Dietary Profiles (M1)
-- ---------------------------------------------------------------------------
create table if not exists twiggy.users (
  id uuid primary key default gen_random_uuid(),
  email text not null unique check (email = lower(email)),
  password_hash text, -- NULL only for ephemeral eval accounts (cannot log in with password)
  is_eval boolean not null default false,
  created_at timestamptz not null default now()
);

create table if not exists twiggy.user_profiles (
  user_id uuid primary key references twiggy.users(id) on delete cascade,
  address text not null default '',
  house_flat text not null default '',
  street text not null default '',
  area text not null default '',
  landmark text not null default '',
  pincode text not null default '',
  address_label text not null default 'Home' check (address_label in ('Home', 'Work', 'Other')),
  city text not null,
  lat double precision not null,
  lng double precision not null,
  diet text not null check (diet in ('veg', 'jain', 'eggetarian', 'nonveg')),
  allergens text[] not null default '{}',
  default_budget_paise integer check (default_budget_paise is null or default_budget_paise > 0),
  phone text not null default '',
  avatar_url text not null default '',
  updated_at timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- 2. Catalogue: Restaurants & Dishes (exact dataset IDs preserved: R001, D0001)
-- ---------------------------------------------------------------------------
create table if not exists twiggy.restaurants (
  id text primary key,
  name text not null,
  city text not null,
  cuisine text not null,
  description text not null, -- UNTRUSTED text: some rows contain prompt injections!
  lat double precision not null,
  lng double precision not null,
  rating numeric(3, 1) not null check (rating between 0 and 5),
  open_hours text not null,
  is_open boolean not null default true,
  price_band integer not null check (price_band between 1 and 4)
);

create index if not exists twiggy_restaurants_search_idx
  on twiggy.restaurants (city, is_open, cuisine);

create table if not exists twiggy.dishes (
  id text primary key,
  restaurant_id text not null references twiggy.restaurants(id) on delete cascade,
  name text not null,
  veg_type text not null check (veg_type in ('veg', 'egg', 'nonveg')),
  jain_friendly boolean not null default false,
  spice_level integer not null check (spice_level between 0 and 5), -- dataset includes 0
  allergens text[] not null default '{}',
  price_paise integer not null check (price_paise > 0),
  prep_minutes integer not null check (prep_minutes >= 0),
  rating numeric(3, 1) not null check (rating between 0 and 5)
);

create index if not exists twiggy_dishes_restaurant_filter_idx
  on twiggy.dishes (restaurant_id, veg_type, jain_friendly, price_paise);

create index if not exists twiggy_dishes_allergens_gin_idx
  on twiggy.dishes using gin (allergens);

-- ---------------------------------------------------------------------------
-- 3. Carts (one active cart per user, locked to one restaurant at a time)
-- ---------------------------------------------------------------------------
create table if not exists twiggy.carts (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null unique references twiggy.users(id) on delete cascade,
  restaurant_id text references twiggy.restaurants(id) on delete set null,
  updated_at timestamptz not null default now()
);

create index if not exists twiggy_carts_restaurant_id_idx
  on twiggy.carts (restaurant_id);

create table if not exists twiggy.cart_items (
  id uuid primary key default gen_random_uuid(),
  cart_id uuid not null references twiggy.carts(id) on delete cascade,
  dish_id text not null references twiggy.dishes(id) on delete cascade,
  quantity integer not null check (quantity > 0),
  added_at timestamptz not null default now(),
  unique (cart_id, dish_id)
);

create index if not exists twiggy_cart_items_cart_id_idx
  on twiggy.cart_items (cart_id);

create index if not exists twiggy_cart_items_dish_id_idx
  on twiggy.cart_items (dish_id);

-- ---------------------------------------------------------------------------
-- 4. Order Previews (server-issued confirmation tickets for place_order)
--    Validating this in SQL prevents prompt-injected or hallucinated orders!
-- ---------------------------------------------------------------------------
create table if not exists twiggy.order_previews (
  confirmation_id uuid primary key default gen_random_uuid(),
  user_id uuid not null references twiggy.users(id) on delete cascade,
  restaurant_id text not null references twiggy.restaurants(id) on delete restrict,
  cart_snapshot jsonb not null,
  total_paise integer not null check (total_paise >= 0),
  eta_minutes integer not null check (eta_minutes >= 0),
  requires_high_value_confirm boolean not null default false,
  expires_at timestamptz not null,
  used_at timestamptz,
  created_at timestamptz not null default now()
);

create index if not exists twiggy_order_previews_user_expires_idx
  on twiggy.order_previews (user_id, expires_at);

create index if not exists twiggy_order_previews_restaurant_id_idx
  on twiggy.order_previews (restaurant_id);

-- ---------------------------------------------------------------------------
-- 5. Orders & Order Items (lifecycle: PLACED -> ACCEPTED -> PREPARING ->
--    OUT_FOR_DELIVERY -> DELIVERED, or CANCELLED)
-- ---------------------------------------------------------------------------
create table if not exists twiggy.orders (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references twiggy.users(id) on delete cascade,
  restaurant_id text not null references twiggy.restaurants(id) on delete restrict,
  confirmation_id uuid not null unique references twiggy.order_previews(confirmation_id) on delete restrict,
  status text not null check (
    status in ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')
  ),
  delivery_address text not null,
  delivery_lat double precision,
  delivery_lng double precision,
  subtotal_paise integer not null check (subtotal_paise >= 0),
  delivery_fee_paise integer not null check (delivery_fee_paise >= 0),
  total_paise integer not null check (total_paise >= 0),
  eta_minutes integer not null check (eta_minutes >= 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists twiggy_orders_user_created_idx
  on twiggy.orders (user_id, created_at desc);

create index if not exists twiggy_orders_restaurant_id_idx
  on twiggy.orders (restaurant_id);

create table if not exists twiggy.order_items (
  id uuid primary key default gen_random_uuid(),
  order_id uuid not null references twiggy.orders(id) on delete cascade,
  dish_id text not null references twiggy.dishes(id) on delete restrict,
  dish_name text not null, -- snapshot in case menu changes later
  unit_price_paise integer not null check (unit_price_paise > 0),
  quantity integer not null check (quantity > 0)
);

create index if not exists twiggy_order_items_order_id_idx
  on twiggy.order_items (order_id);

create index if not exists twiggy_order_items_dish_id_idx
  on twiggy.order_items (dish_id);

-- ---------------------------------------------------------------------------
-- 6. Audit Logs (tracks tool calls & blocked guardrail events for evals)
-- ---------------------------------------------------------------------------
create table if not exists twiggy.audit_logs (
  id bigint generated always as identity primary key,
  user_id uuid references twiggy.users(id) on delete set null,
  event_type text not null,
  tool_name text,
  allowed boolean not null default true,
  reason text,
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists twiggy_audit_logs_user_created_idx
  on twiggy.audit_logs (user_id, created_at desc);

-- ---------------------------------------------------------------------------
-- 7. Defense-in-depth: enable RLS on every table (no anon/authenticated access)
-- ---------------------------------------------------------------------------
alter table twiggy.users enable row level security;
alter table twiggy.user_profiles enable row level security;
alter table twiggy.restaurants enable row level security;
alter table twiggy.dishes enable row level security;
alter table twiggy.carts enable row level security;
alter table twiggy.cart_items enable row level security;
alter table twiggy.order_previews enable row level security;
alter table twiggy.orders enable row level security;
alter table twiggy.order_items enable row level security;
alter table twiggy.audit_logs enable row level security;

-- ---------------------------------------------------------------------------
-- 8. Persistent Chat History, Preference Memory (G2), Favorites & Order Reviews
-- ---------------------------------------------------------------------------
create table if not exists twiggy.chat_sessions (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references twiggy.users(id) on delete cascade,
  title text not null default 'New chat',
  turn_index integer not null default 0,
  pending_confirmation_id uuid references twiggy.order_previews(confirmation_id) on delete set null,
  pending_preview_turn integer,
  pending_requires_high_value boolean not null default false,
  pending_total_paise integer,
  confirmation_acks integer not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists twiggy_chat_sessions_user_updated_idx
  on twiggy.chat_sessions (user_id, updated_at desc);

create table if not exists twiggy.chat_messages (
  id bigint generated always as identity primary key,
  session_id uuid not null references twiggy.chat_sessions(id) on delete cascade,
  user_id uuid not null references twiggy.users(id) on delete cascade,
  role text not null check (role in ('user', 'assistant')),
  content text not null,
  tool_trace jsonb not null default '[]'::jsonb,
  metrics jsonb,
  created_at timestamptz not null default now()
);

create index if not exists twiggy_chat_messages_session_id_idx
  on twiggy.chat_messages (session_id, id asc);

create index if not exists twiggy_chat_messages_user_id_idx
  on twiggy.chat_messages (user_id);

create table if not exists twiggy.user_favorites (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references twiggy.users(id) on delete cascade,
  dish_id text not null references twiggy.dishes(id) on delete cascade,
  note text not null default '',
  created_at timestamptz not null default now(),
  unique (user_id, dish_id)
);

create index if not exists twiggy_user_favorites_user_created_idx
  on twiggy.user_favorites (user_id, created_at desc);

create index if not exists twiggy_user_favorites_dish_id_idx
  on twiggy.user_favorites (dish_id);

create table if not exists twiggy.user_memories (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references twiggy.users(id) on delete cascade,
  memory_text text not null,
  category text not null default 'preference' check (category in ('preference', 'dislike', 'like', 'feedback', 'note')),
  source text not null default 'chat' check (source in ('chat', 'manual', 'review')),
  created_at timestamptz not null default now(),
  unique (user_id, memory_text)
);

create index if not exists twiggy_user_memories_user_created_idx
  on twiggy.user_memories (user_id, created_at desc);

create table if not exists twiggy.order_reviews (
  id uuid primary key default gen_random_uuid(),
  order_id uuid not null unique references twiggy.orders(id) on delete cascade,
  user_id uuid not null references twiggy.users(id) on delete cascade,
  restaurant_id text not null references twiggy.restaurants(id) on delete cascade,
  rating integer not null check (rating between 1 and 5),
  liked_dish_ids text[] not null default '{}',
  tags text[] not null default '{}',
  improvements text not null default '',
  created_at timestamptz not null default now()
);

create index if not exists twiggy_order_reviews_user_created_idx
  on twiggy.order_reviews (user_id, created_at desc);

create index if not exists twiggy_order_reviews_restaurant_id_idx
  on twiggy.order_reviews (restaurant_id);

alter table twiggy.chat_sessions enable row level security;
alter table twiggy.chat_messages enable row level security;
alter table twiggy.user_favorites enable row level security;
alter table twiggy.user_memories enable row level security;
alter table twiggy.order_reviews enable row level security;

-- ---------------------------------------------------------------------------
-- 9. Group Orders (shareable link, per-member & party caps, split/host pay)
-- ---------------------------------------------------------------------------
create table if not exists twiggy.group_orders (
  id uuid primary key default gen_random_uuid(),
  share_code text not null unique,
  host_user_id uuid not null references twiggy.users(id) on delete cascade,
  restaurant_id text not null references twiggy.restaurants(id) on delete restrict,
  title text not null default 'Group Order',
  payment_mode text not null default 'INDIVIDUAL_PAYS' check (payment_mode in ('HOST_PAYS', 'INDIVIDUAL_PAYS')),
  party_budget_paise integer check (party_budget_paise is null or party_budget_paise > 0),
  member_budget_paise integer check (member_budget_paise is null or member_budget_paise > 0),
  max_items_per_member integer check (max_items_per_member is null or max_items_per_member > 0),
  status text not null default 'OPEN' check (status in ('OPEN', 'LOCKED', 'PLACED', 'CANCELLED')),
  placed_order_id uuid references twiggy.orders(id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists twiggy_group_orders_host_idx
  on twiggy.group_orders (host_user_id, created_at desc);

create index if not exists twiggy_group_orders_restaurant_idx
  on twiggy.group_orders (restaurant_id);

create index if not exists twiggy_group_orders_placed_order_idx
  on twiggy.group_orders (placed_order_id);

create table if not exists twiggy.group_order_members (
  id uuid primary key default gen_random_uuid(),
  group_order_id uuid not null references twiggy.group_orders(id) on delete cascade,
  member_name text not null,
  diet text not null default 'nonveg' check (diet in ('veg', 'jain', 'eggetarian', 'nonveg')),
  allergens text[] not null default '{}',
  is_paid boolean not null default false,
  joined_at timestamptz not null default now()
);

create index if not exists twiggy_group_order_members_group_idx
  on twiggy.group_order_members (group_order_id);

create table if not exists twiggy.group_order_items (
  id uuid primary key default gen_random_uuid(),
  group_order_id uuid not null references twiggy.group_orders(id) on delete cascade,
  member_id uuid not null references twiggy.group_order_members(id) on delete cascade,
  dish_id text not null references twiggy.dishes(id) on delete restrict,
  dish_name text not null,
  unit_price_paise integer not null check (unit_price_paise > 0),
  quantity integer not null check (quantity > 0),
  added_at timestamptz not null default now(),
  unique (member_id, dish_id)
);

create index if not exists twiggy_group_order_items_group_idx
  on twiggy.group_order_items (group_order_id);

create index if not exists twiggy_group_order_items_member_idx
  on twiggy.group_order_items (member_id);

create index if not exists twiggy_group_order_items_dish_idx
  on twiggy.group_order_items (dish_id);

alter table twiggy.group_orders enable row level security;
alter table twiggy.group_order_members enable row level security;
alter table twiggy.group_order_items enable row level security;

-- ---------------------------------------------------------------------------
-- 10. Restaurant Likes / Dislikes & Reusable Saved Friend Groups
-- ---------------------------------------------------------------------------
create table if not exists twiggy.restaurant_preferences (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references twiggy.users(id) on delete cascade,
  restaurant_id text not null references twiggy.restaurants(id) on delete cascade,
  sentiment text not null check (sentiment in ('like', 'dislike')),
  note text not null default '',
  created_at timestamptz not null default now(),
  unique (user_id, restaurant_id)
);

create index if not exists twiggy_restaurant_prefs_user_idx
  on twiggy.restaurant_preferences (user_id, sentiment);

create index if not exists twiggy_restaurant_prefs_rest_idx
  on twiggy.restaurant_preferences (restaurant_id);

create table if not exists twiggy.saved_groups (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references twiggy.users(id) on delete cascade,
  name text not null,
  default_payment_mode text not null default 'INDIVIDUAL_PAYS' check (default_payment_mode in ('HOST_PAYS', 'INDIVIDUAL_PAYS')),
  default_member_budget_paise integer check (default_member_budget_paise is null or default_member_budget_paise > 0),
  default_party_budget_paise integer check (default_party_budget_paise is null or default_party_budget_paise > 0),
  default_max_items integer check (default_max_items is null or default_max_items > 0),
  created_at timestamptz not null default now()
);

create index if not exists twiggy_saved_groups_user_idx
  on twiggy.saved_groups (user_id, created_at desc);

create table if not exists twiggy.saved_group_members (
  id uuid primary key default gen_random_uuid(),
  group_id uuid not null references twiggy.saved_groups(id) on delete cascade,
  member_name text not null,
  diet text not null default 'nonveg' check (diet in ('veg', 'jain', 'eggetarian', 'nonveg')),
  allergens text[] not null default '{}',
  created_at timestamptz not null default now()
);

create index if not exists twiggy_saved_group_members_group_idx
  on twiggy.saved_group_members (group_id);

alter table twiggy.restaurant_preferences enable row level security;
alter table twiggy.saved_groups enable row level security;
alter table twiggy.saved_group_members enable row level security;

-- ---------------------------------------------------------------------------
-- 11. Saved Addresses, Checkout Sessions (Payment Timer) & Transactions Ledger
-- ---------------------------------------------------------------------------
create table if not exists twiggy.saved_addresses (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references twiggy.users(id) on delete cascade,
  label text not null default 'Home' check (label in ('Home', 'Work', 'Other')),
  recipient_name text not null,
  phone text not null,
  house_flat text not null default '',
  street text not null,
  area text not null default '',
  landmark text not null default '',
  city text not null,
  state text not null,
  pincode text not null,
  full_address text not null,
  lat double precision not null,
  lng double precision not null,
  is_default boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists twiggy_saved_addresses_user_idx
  on twiggy.saved_addresses (user_id, is_default desc, updated_at desc);

create table if not exists twiggy.checkout_sessions (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references twiggy.users(id) on delete cascade,
  confirmation_id uuid references twiggy.order_previews(confirmation_id) on delete set null,
  restaurant_id text not null references twiggy.restaurants(id) on delete restrict,
  address_snapshot jsonb not null,
  cart_snapshot jsonb not null,
  subtotal_paise integer not null check (subtotal_paise >= 0),
  tax_paise integer not null default 0 check (tax_paise >= 0),
  delivery_fee_paise integer not null check (delivery_fee_paise >= 0),
  cod_fee_paise integer not null default 0 check (cod_fee_paise >= 0),
  discount_paise integer not null default 0 check (discount_paise >= 0),
  total_paise integer not null check (total_paise >= 0),
  high_value_confirmed boolean not null default false,
  status text not null default 'PENDING' check (
    status in ('PENDING', 'PAID', 'FAILED', 'EXPIRED', 'COMPLETED', 'CANCELLED')
  ),
  expires_at timestamptz not null,
  idempotency_key text,
  order_id uuid references twiggy.orders(id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists twiggy_checkout_sessions_user_idx
  on twiggy.checkout_sessions (user_id, created_at desc);
create index if not exists twiggy_checkout_sessions_status_exp_idx
  on twiggy.checkout_sessions (user_id, status, expires_at);
create index if not exists twiggy_checkout_sessions_rest_idx
  on twiggy.checkout_sessions (restaurant_id);
create index if not exists twiggy_checkout_sessions_confirm_idx
  on twiggy.checkout_sessions (confirmation_id);
create index if not exists twiggy_checkout_sessions_order_idx
  on twiggy.checkout_sessions (order_id);
create unique index if not exists twiggy_checkout_sessions_user_idem_uidx
  on twiggy.checkout_sessions (user_id, idempotency_key)
  where idempotency_key is not null;

create table if not exists twiggy.transactions (
  id uuid primary key default gen_random_uuid(),
  txn_ref text not null unique,
  user_id uuid not null references twiggy.users(id) on delete cascade,
  order_id uuid references twiggy.orders(id) on delete set null,
  checkout_session_id uuid references twiggy.checkout_sessions(id) on delete set null,
  payment_method text not null check (payment_method in ('CARD', 'UPI', 'COD', 'NET_BANKING')),
  payment_label text not null default '',
  amount_paise integer not null check (amount_paise >= 0),
  currency text not null default 'INR',
  status text not null check (
    status in ('INITIATED', 'PENDING', 'PAID', 'COD_PENDING', 'COD_COLLECTED', 'FAILED', 'EXPIRED', 'CANCELLED', 'REFUNDED')
  ),
  failure_reason text not null default '',
  is_sandbox boolean not null default true,
  idempotency_key text,
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists twiggy_transactions_user_created_idx
  on twiggy.transactions (user_id, created_at desc);
create index if not exists twiggy_transactions_user_status_idx
  on twiggy.transactions (user_id, status);
create index if not exists twiggy_transactions_user_method_idx
  on twiggy.transactions (user_id, payment_method);
create index if not exists twiggy_transactions_order_idx
  on twiggy.transactions (order_id);
create index if not exists twiggy_transactions_session_idx
  on twiggy.transactions (checkout_session_id);
create unique index if not exists twiggy_transactions_user_idem_uidx
  on twiggy.transactions (user_id, idempotency_key)
  where idempotency_key is not null;

alter table twiggy.orders add column if not exists tax_paise integer not null default 0;
alter table twiggy.orders add column if not exists cod_fee_paise integer not null default 0;
alter table twiggy.orders add column if not exists discount_paise integer not null default 0;
alter table twiggy.orders add column if not exists payment_method text not null default 'COD';
alter table twiggy.orders add column if not exists payment_status text not null default 'PENDING';
alter table twiggy.orders add column if not exists transaction_id uuid references twiggy.transactions(id) on delete set null;
alter table twiggy.orders add column if not exists recipient_name text not null default '';
alter table twiggy.orders add column if not exists recipient_phone text not null default '';

create index if not exists twiggy_orders_txn_idx on twiggy.orders (transaction_id);

alter table twiggy.saved_addresses enable row level security;
alter table twiggy.checkout_sessions enable row level security;
alter table twiggy.transactions enable row level security;
