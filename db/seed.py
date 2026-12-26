"""Seed `twiggy.restaurants` and `twiggy.dishes` from `data/*.json`.

Safe to re-run (uses ON CONFLICT (id) DO NOTHING so IDs R001..R120 and D0001..D3000 stay intact).
Usage:
    python db/seed.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.config import get_settings  # noqa: E402
import psycopg  # noqa: E402


def main() -> None:
    settings = get_settings()
    data_dir = ROOT_DIR / "data"
    restaurants = json.loads((data_dir / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((data_dir / "dishes.json").read_text(encoding="utf-8"))

    schema_sql = (ROOT_DIR / "db" / "schema.sql").read_text(encoding="utf-8")

    with psycopg.connect(settings.database_url, prepare_threshold=None) as conn:
        with conn.cursor() as cur:
            cur.execute(schema_sql)

            cur.executemany(
                """
                INSERT INTO twiggy.restaurants (
                    id, name, city, cuisine, description,
                    lat, lng, rating, open_hours, is_open, price_band
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                [
                    (
                        r["id"],
                        r["name"],
                        r["city"],
                        r["cuisine"],
                        r["description"],
                        r["lat"],
                        r["lng"],
                        r["rating"],
                        r["open_hours"],
                        r["is_open"],
                        r["price_band"],
                    )
                    for r in restaurants
                ],
            )

            cur.executemany(
                """
                INSERT INTO twiggy.dishes (
                    id, restaurant_id, name, veg_type, jain_friendly,
                    spice_level, allergens, price_paise, prep_minutes, rating
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                [
                    (
                        d["id"],
                        d["restaurant_id"],
                        d["name"],
                        d["veg_type"],
                        d["jain_friendly"],
                        d["spice_level"],
                        d["allergens"],
                        int(round(d["price"] * 100)),  # rupees -> integer paise
                        d["prep_minutes"],
                        d["rating"],
                    )
                    for d in dishes
                ],
            )

        conn.commit()

    print(f"Seeded {len(restaurants)} restaurants and {len(dishes)} dishes into schema `twiggy`.")


if __name__ == "__main__":
    main()
