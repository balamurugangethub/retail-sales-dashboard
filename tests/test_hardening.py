"""Rate limits, safe CSV export and changing the password (January 2027 follow-up to the security review)."""
import io

import pytest

from app import create_app, safe_cell

PW = "correct horse"


@pytest.fixture(name="app")
def app_fixture(tmp_path):
    return create_app(db_path=str(tmp_path / "main.db"), consent=True, auth=True)


def client(app):
    c = app.test_client()
    c.post("/api/consent", json={"accept": True})
    return c


def sign_up(c, email="o@shop.com"):
    return c.post("/api/auth/register", json={"email": email, "name": "O", "password": PW, "accept_policy": True})


def test_sign_up_is_limited_per_address(app):
    codes = [sign_up(client(app), f"u{n}@shop.com").status_code for n in range(7)]
    assert codes[:5] == [200] * 5 and codes[5:] == [429, 429]


def test_assistant_is_limited_per_account_and_accounts_do_not_share_the_limit(app):
    a, b = client(app), client(app)
    sign_up(a, "a@shop.com")
    sign_up(b, "b@shop.com")
    codes = [a.post("/api/assistant", json={"message": "top stores"}).status_code for _ in range(22)]
    assert codes.count(429) == 2 and codes[0] == 200
    assert b.post("/api/assistant", json={"message": "top stores"}).status_code == 200


def test_link_downloads_are_limited(app):
    c = client(app)
    sign_up(c)
    codes = [c.post("/api/datasets/from-url", json={"url": "http://127.0.0.1/", "hours": 0}).status_code
             for _ in range(12)]
    assert codes[:10] == [400] * 10 and codes[10:] == [429, 429]          # refused as private, then limited


def test_limit_lifts_after_the_window(app):
    now = [0.0]
    app.config["LIMITER"].clock = lambda: now[0]
    for n in range(5):
        sign_up(client(app), f"w{n}@shop.com")
    assert sign_up(client(app), "late@shop.com").status_code == 429
    now[0] = 3601
    assert sign_up(client(app), "late@shop.com").status_code == 200


@pytest.mark.parametrize("value,expected", [("=HYPERLINK(\"http://x\")", "'=HYPERLINK(\"http://x\")"),
                                            ("+1", "'+1"), ("-2", "'-2"), ("@SUM(A1)", "'@SUM(A1)"),
                                            ("\tx", "'\tx"), ("Store A", "Store A"), ("", "")])
def test_safe_cell(value, expected):
    assert safe_cell(value) == expected


def test_export_does_not_carry_formulas(app):
    c = client(app)
    sign_up(c)
    csv = "date,store,category,product,orders,units,revenue,cost\n2026-01-01,=cmd|' /C calc'!A0,Snacks,Gum,1,1,2,1\n"
    assert c.post("/api/upload", data={"file": (io.BytesIO(csv.encode()), "x.csv")},
                  content_type="multipart/form-data").status_code == 200
    body = c.get("/api/export.csv").get_data(as_text=True)
    assert ",'=cmd|" in body and ",=cmd|" not in body


def test_change_password_signs_out_other_devices_but_not_this_one(app):
    here, other = client(app), client(app)
    sign_up(here)
    assert other.post("/api/auth/login", json={"email": "o@shop.com", "password": PW}).status_code == 200
    assert here.post("/api/account/password", json={"current": "wrong", "new": "new password 1"}).status_code == 401
    assert here.post("/api/account/password", json={"current": PW, "new": "short"}).status_code == 400
    assert here.post("/api/account/password", json={"current": PW, "new": PW}).status_code == 400
    assert here.post("/api/account/password", json={"current": PW, "new": "new password 1"}).status_code == 200
    assert here.get("/api/meta").status_code == 200
    assert other.get("/api/meta").status_code == 401
    fresh = client(app)
    assert fresh.post("/api/auth/login", json={"email": "o@shop.com", "password": PW}).status_code == 401
    assert fresh.post("/api/auth/login", json={"email": "o@shop.com", "password": "new password 1"}).status_code == 200


def test_demo_accounts_cannot_set_a_password(tmp_path):
    app = create_app(db_path=str(tmp_path / "main.db"), consent=True, auth=True)
    c = client(app)
    assert c.post("/api/auth/demo").status_code == 200
    assert c.post("/api/account/password", json={"current": "", "new": "new password 1"}).status_code == 400
