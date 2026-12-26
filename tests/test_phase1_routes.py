"""Route-level tests for Phase 1 auth and POST /api/eval/token using a fake DB."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any

from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost:5432/unused")
os.environ.setdefault("JWT_SECRET", "test-only-secret-key-that-is-longer-than-32-chars")

import app.main as main_mod  # noqa: E402
import app.routes.auth as auth_mod  # noqa: E402
import app.routes.eval_token as eval_mod  # noqa: E402
import app.auth.dependencies as deps_mod  # noqa: E402


class _FakeDB:
    """Minimal in-memory stand-in for Postgres to verify HTTP contracts offline."""

    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.profiles: dict[str, dict[str, Any]] = {}
        self.seq = 0

    def reset(self) -> None:
        self.users.clear()
        self.profiles.clear()
        self.seq = 0

    def next_uuid(self) -> str:
        self.seq += 1
        return f"00000000-0000-4000-8000-{self.seq:012d}"


class _FakeCursor:
    def __init__(self, db: _FakeDB) -> None:
        self.db = db
        self._one: dict[str, Any] | None = None

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        q = " ".join(sql.split()).upper()
        self._one = None
        if q.startswith("SELECT AVG(LAT)"):
            self._one = {"lat": 12.97, "lng": 77.59}
        elif q.startswith("INSERT INTO USERS"):
            is_eval = "TRUE" in q
            email = params[0]
            pw_hash = None if is_eval else params[1]
            if any(u["email"] == email for u in self.db.users.values()):
                from psycopg import errors as pg_errors

                raise pg_errors.UniqueViolation("duplicate email")
            uid = self.db.next_uuid()
            self.db.users[uid] = {
                "id": uid,
                "email": email,
                "password_hash": pw_hash if not is_eval else None,
                "is_eval": is_eval,
            }
            self._one = {"id": uid}
        elif q.startswith("INSERT INTO USER_PROFILES"):
            phone = ""
            avatar_url = ""
            if len(params) == 16:
                (
                    uid, address, house_flat, street, area, landmark,
                    pincode, address_label, city, lat, lng, diet, allergens, budget,
                    phone, avatar_url,
                ) = params
            elif len(params) == 14:
                (
                    uid, address, house_flat, street, area, landmark,
                    pincode, address_label, city, lat, lng, diet, allergens, budget,
                ) = params
            else:
                uid, address, city, lat, lng, diet, allergens, budget = params
                house_flat = street = area = landmark = pincode = ""
                address_label = "Home"
            self.db.profiles[uid] = {
                "address": address,
                "house_flat": house_flat,
                "street": street,
                "area": area,
                "landmark": landmark,
                "pincode": pincode,
                "address_label": address_label,
                "city": city,
                "lat": lat,
                "lng": lng,
                "diet": diet,
                "allergens": allergens,
                "default_budget_paise": budget,
                "phone": phone,
                "avatar_url": avatar_url,
            }
        elif "FROM USERS WHERE EMAIL" in q:
            email = params[0]
            self._one = next((u for u in self.db.users.values() if u["email"] == email), None)
        elif "FROM USERS U JOIN USER_PROFILES P" in q:
            uid = params[0]
            u = self.db.users.get(uid)
            p = self.db.profiles.get(uid)
            if u and p:
                self._one = {**u, **p}
        elif q.startswith("UPDATE USER_PROFILES"):
            (
                address, house_flat, street, area, landmark,
                pincode, address_label, city, lat, lng, diet, allergens, budget,
                phone, avatar_url, uid,
            ) = params
            self.db.profiles[uid] = {
                "address": address,
                "house_flat": house_flat,
                "street": street,
                "area": area,
                "landmark": landmark,
                "pincode": pincode,
                "address_label": address_label,
                "city": city,
                "lat": lat,
                "lng": lng,
                "diet": diet,
                "allergens": allergens,
                "default_budget_paise": budget,
                "phone": phone,
                "avatar_url": avatar_url,
            }

    def fetchone(self) -> dict[str, Any] | None:
        return self._one


class _FakeConn:
    def __init__(self, db: _FakeDB) -> None:
        self.db = db

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.db)

    def commit(self) -> None:
        return None


def _make_client(fake_db: _FakeDB) -> TestClient:
    @contextmanager
    def _fake_get_conn():
        yield _FakeConn(fake_db)

    main_mod.init_pool = lambda: None
    main_mod.close_pool = lambda: None
    auth_mod.get_conn = _fake_get_conn
    eval_mod.get_conn = _fake_get_conn
    deps_mod.get_conn = _fake_get_conn
    return TestClient(main_mod.app)


def test_eval_token_contract_and_isolation() -> None:
    db = _FakeDB()
    with _make_client(db) as client:
        # 1. Valid request with budget
        res1 = client.post(
            "/api/eval/token",
            json={
                "diet": "jain",
                "allergens": ["Peanuts", "tree nuts"],
                "city": "Bengaluru",
                "budget": 500,
            },
        )
        assert res1.status_code == 200
        tok1 = res1.json()["token"]

        # 2. Valid request omitting budget (matches intents.json)
        res2 = client.post(
            "/api/eval/token",
            json={"diet": "eggetarian", "allergens": [], "city": "Mumbai"},
        )
        assert res2.status_code == 200
        tok2 = res2.json()["token"]
        assert tok1 != tok2
        assert len(db.users) == 2

        # 3. Authenticated /me returns normalized profile from DB
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok1}"})
        assert me.status_code == 200
        data = me.json()
        assert data["is_eval"] is True
        assert data["profile"]["diet"] == "jain"
        assert data["profile"]["allergens"] == ["peanut", "tree_nut"]
        assert data["profile"]["default_budget"] == 500.0

        # 4. Missing or invalid token returns 401
        assert client.get("/api/auth/me").status_code == 401
        assert (
            client.get("/api/auth/me", headers={"Authorization": "Bearer not-a-jwt"}).status_code
            == 401
        )

        # 5. Invalid diet returns 400
        bad = client.post(
            "/api/eval/token",
            json={"diet": "carnivore", "allergens": [], "city": "Bengaluru"},
        )
        assert bad.status_code == 400


def test_register_login_and_update_profile() -> None:
    db = _FakeDB()
    with _make_client(db) as client:
        reg = client.post(
            "/api/auth/register",
            json={
                "email": "Praveen@Example.com",
                "password": "StrongPassword123",
                "city": "Pune",
                "address": "FC Road, Pune",
                "diet": "veg",
                "allergens": ["peanuts"],
                "default_budget": 350,
            },
        )
        assert reg.status_code == 201
        token = reg.json()["token"]

        # Duplicate email blocked with 409
        dup = client.post(
            "/api/auth/register",
            json={
                "email": "praveen@example.com",
                "password": "StrongPassword123",
                "city": "Pune",
                "diet": "veg",
            },
        )
        assert dup.status_code == 409

        # Wrong password -> 401
        bad_login = client.post(
            "/api/auth/login",
            json={"email": "praveen@example.com", "password": "wrong"},
        )
        assert bad_login.status_code == 401

        # Correct login -> 200
        ok_login = client.post(
            "/api/auth/login",
            json={"email": "praveen@example.com", "password": "StrongPassword123"},
        )
        assert ok_login.status_code == 200

        # Profile update persists and reflects immediately
        upd = client.put(
            "/api/auth/profile",
            headers={"Authorization": f"Bearer {token}"},
            json={"diet": "jain", "allergens": ["dairy"], "default_budget": 600},
        )
        assert upd.status_code == 200
        assert upd.json()["profile"]["diet"] == "jain"
        assert upd.json()["profile"]["allergens"] == ["dairy"]
        assert upd.json()["profile"]["default_budget"] == 600.0
