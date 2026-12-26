"""Lookup helper for default city coordinates from the seeded restaurants table."""

from __future__ import annotations

from psycopg import Connection


def get_city_center(conn: Connection[dict], city: str) -> tuple[float, float]:
    """Compute the average lat/lng of restaurants in `city` for default ETA math."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT AVG(lat) AS lat, AVG(lng) AS lng
            FROM restaurants
            WHERE LOWER(city) = LOWER(%s)
            """,
            (city,),
        )
        row = cur.fetchone()
    if not row or row["lat"] is None or row["lng"] is None:
        raise ValueError(f"Unknown city: {city}")
    return float(row["lat"]), float(row["lng"])
