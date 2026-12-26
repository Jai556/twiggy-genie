"""Typed Pydantic output schemas for all 8 Twiggy MCP tools (M3).

Returning Pydantic models from FastMCP automatically publishes a strict JSON
`outputSchema` and returns structured JSON in `structuredContent` alongside
human-readable text, which satisfies MCP Inspector, Claude/Cursor, and typed tests.
"""

from __future__ import annotations

from pydantic import BaseModel


class RestaurantSummary(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    untrusted_content_stripped: bool = False
    address: str = ""
    phone: str = ""
    lat: float | None = None
    lng: float | None = None
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float
    is_deliverable: bool = True
    max_delivery_km: float = 15.0
    travel_minutes: int
    eta_minutes: int
    min_eta_minutes: int
    delivery_fee: float
    matching_dish_count: int
    safe_dish_count: int = 0
    min_dish_price: float


class SearchRestaurantsOutput(BaseModel):
    city: str
    count: int
    restaurants: list[RestaurantSummary]


class RestaurantDetail(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    untrusted_content_stripped: bool = False
    address: str = ""
    phone: str = ""
    lat: float | None = None
    lng: float | None = None
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float
    is_deliverable: bool = True
    max_delivery_km: float = 15.0
    travel_minutes: int
    delivery_fee: float


class DishOutput(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: float
    price_paise: int
    prep_minutes: int
    eta_minutes: int
    rating: float
    serves_label: str = "Serves 1"
    image_url: str = ""
    is_safe_for_user: bool = True
    safety_warnings: list[str] = []


class MenuOutput(BaseModel):
    restaurant: RestaurantDetail
    count: int
    dishes: list[DishOutput]


class CartRestaurant(BaseModel):
    id: str
    name: str
    city: str
    is_open: bool


class CartItemOutput(BaseModel):
    dish_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    quantity: int
    unit_price: float
    line_total: float
    serves_label: str = "Serves 1"
    image_url: str = ""


class CartOutput(BaseModel):
    restaurant: CartRestaurant | None
    items: list[CartItemOutput]
    item_count: int
    subtotal: float
    delivery_fee: float
    total: float
    total_paise: int
    eta_minutes: int
    distance_km: float
    exceeds_default_budget: bool = False
    budget_warning: str | None = None


class PreviewOrderOutput(BaseModel):
    confirmation_id: str
    expires_at: str
    delivery_address: str
    requires_high_value_confirm: bool
    high_value_threshold: float
    high_value_warning: str | None = None
    cart: CartOutput


class OrderItemOutput(BaseModel):
    dish_id: str
    name: str
    unit_price: float
    quantity: int
    line_total: float


class DeliveryPartnerOutput(BaseModel):
    name: str
    phone: str
    vehicle: str
    rating: float
    lat: float
    lng: float
    progress: float
    remaining_km: float
    status_note: str
    is_demo_contact: bool = True


class OrderOutput(BaseModel):
    order_id: str
    restaurant_id: str
    restaurant_name: str
    restaurant_address: str = ""
    restaurant_phone: str = ""
    customer_phone: str = ""
    restaurant_lat: float | None = None
    restaurant_lng: float | None = None
    status: str
    delivery_address: str
    delivery_lat: float | None = None
    delivery_lng: float | None = None
    delivery_partner: DeliveryPartnerOutput | None = None
    subtotal: float
    delivery_fee: float
    total: float
    eta_minutes: int
    items: list[OrderItemOutput]
    created_at: str
    updated_at: str
    can_cancel: bool
