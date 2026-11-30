"""Regression tests for the 2026-11 security review: each one is an attack that used to work or a guard
that must stay in place."""
import io
import os
import zipfile

import pytest

import accounts
import cloud
import cleaning
from app import create_app

from test_cloud import MemoryStore

SALES = "date,store,category,product,orders,units,revenue,cost\n2026-01-01,{store},Snacks,Gum,1,1,2,1\n"


def client(app):
    c = app.test_client()
    c.post("/api/consent", json={"accept": True})
    return c


def sign_up(c, email):
    r = c.post("/api/auth/register", json={"email": email, "name": "N", "password": "correct horse",
                                           "accept_policy": True})
    assert r.status_code == 200
    return r


def upload(c, store):
    r = c.post("/api/upload", data={"file": (io.BytesIO(SALES.format(store=store).encode()), "s.csv")},
               content_type="multipart/form-data")
    assert r.status_code == 200


@pytest.fixture(name="app")
def app_fixture(tmp_path):
    return create_app(db_path=str(tmp_path / "main.db"), consent=True, auth=True)


def test_old_cookie_of_a_deleted_account_cannot_open_a_new_account_with_the_same_number(app, monkeypatch):
    monkeypatch.setattr(accounts, "new_user_id", lambda: 42)       # force the worst case: the number is reused
    alice = client(app)
    sign_up(alice, "alice@example.com")
    stolen = alice.get_cookie("rsd_session").value
    assert alice.post("/api/account/delete", json={"password": "correct horse"}).status_code == 200

    bob = client(app)
    sign_up(bob, "bob@example.com")
    upload(bob, "BobPrivate")

    old = client(app)
    old.set_cookie("rsd_session", stolen)
    assert old.get("/api/meta").status_code == 401
    assert old.get("/api/auth/me").get_json()["user"] is None
    assert bob.get("/api/meta").get_json()["stores"] == ["BobPrivate"]


def test_account_numbers_are_random_not_counting_up(app):
    seen = set()
    for n in range(3):
        sign_up(client(app), f"u{n}@example.com")
    for row in __import__("sqlite3").connect(os.path.join(os.path.dirname(app.config["DB_PATH"]),
                                                          "userdata", "accounts.db")).execute("SELECT id FROM users"):
        seen.add(row[0])
    assert len(seen) == 3 and all(i > 1000 for i in seen)


def test_a_server_drops_its_copy_of_a_file_deleted_on_another_server(tmp_path):
    store = MemoryStore()
    path = tmp_path / "shop_7.db"
    path.write_bytes(b"old shop data")
    store.put("shop_7.db", b"old shop data")
    sync = cloud.Sync(store)
    assert sync.ensure("shop_7.db", str(path))           # this server has seen and cached the file
    store.delete("shop_7.db")                             # another server deletes the account
    assert sync.ensure("shop_7.db", str(path)) is False
    assert not path.exists()                              # a new account with this number starts empty


def test_a_new_local_file_not_yet_stored_is_kept(tmp_path):
    path = tmp_path / "shop_8.db"
    path.write_bytes(b"just created")
    assert cloud.Sync(MemoryStore()).ensure("shop_8.db", str(path)) is False
    assert path.exists()


def zip_bomb():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/sharedStrings.xml", "A" * (70 * 1024 * 1024))
    return buf.getvalue()


def test_excel_zip_bomb_is_refused_before_unpacking():
    data = zip_bomb()
    assert len(data) < 1024 * 1024
    with pytest.raises(cleaning.CleaningError, match="unpacks to more than"):
        cleaning.read_table("bomb.xlsx", data)


def test_security_headers_on_pages_and_api(app):
    c = client(app)
    for path in ("/welcome", "/api/status"):
        h = c.get(path).headers
        assert "script-src 'self'" in h["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in h["Content-Security-Policy"]
        assert h["X-Frame-Options"] == "DENY" and h["X-Content-Type-Options"] == "nosniff"


def test_pages_have_no_inline_or_third_party_scripts():
    """The CSP allows only the site's own script files, so a page with inline code or a CDN script breaks."""
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
    for name in os.listdir(folder):
        if name.endswith(".html"):
            html = open(os.path.join(folder, name), encoding="utf-8").read()
            assert "<script>" not in html and "https://cdn" not in html, name


@pytest.mark.parametrize("sql", ["ATTACH DATABASE '/tmp/x.db' AS x", "PRAGMA table_info(sales)", "DELETE FROM sales",
                                 "SELECT * FROM sqlite_master", "SELECT load_extension('/tmp/x')",
                                 "SELECT * FROM datasets", "VACUUM INTO '/tmp/copy.db'", "CREATE TABLE t(x)"])
def test_sql_workbench_refuses_anything_but_reading_your_tables(app, sql):
    c = client(app)
    sign_up(c, "sql@example.com")
    assert c.post("/api/sql/run", json={"sql": sql}).status_code == 400


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://2130706433/",
                                 "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://10.0.0.1/", "file:///etc/passwd",
                                 "http://example.com:22/", "http://user:pw@example.com/"])
def test_linked_sources_cannot_reach_private_addresses(app, url):
    c = client(app)
    sign_up(c, "link@example.com")
    assert c.post("/api/datasets/from-url", json={"url": url, "hours": 0}).status_code == 400
