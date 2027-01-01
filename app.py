"""StarTill (retail sales analytics) - Flask + SQLite backend.

Run:  python app.py        then open http://127.0.0.1:5000
"""
import csv
import io
import os
import sqlite3
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from flask import Flask, Response, g, jsonify, request, send_from_directory

import accounts
import cloud
import datasets
import forecast
import marts
import ratelimit
import sqlbench
import workspace
from ai import Assistant, ChatClient

HERE = os.path.dirname(os.path.abspath(__file__))
REQUIRED_COLUMNS = ["date", "store", "category", "product", "orders", "units", "revenue", "cost"]
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
# Requests that never change stored data, so the public read-only demo still allows them
# (method, path or path prefix ending in "/"): (limit, seconds, key). "ip" counts per visitor address,
# "account" per signed-in account (falling back to the address). See ratelimit.py.
RATE_LIMITS = [
    ("POST", "/api/auth/register", 5, 3600, "ip"),
    ("POST", "/api/auth/demo", 5, 3600, "ip"),
    ("POST", "/api/auth/login", 20, 600, "ip"),
    ("POST", "/api/account/password", 5, 600, "account"),
    ("POST", "/api/assistant", 20, 60, "account"),
    ("POST", "/api/datasets/from-url", 10, 60, "account"),
    ("POST", "/api/datasets/*/refresh", 10, 60, "account"),
]
READ_ONLY_ALLOWED = {"/api/assistant", "/api/import/preview", "/api/consent", "/api/auth/logout", "/api/sql/run"}

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
       "frame-ancestors 'none'")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,            -- ISO date YYYY-MM-DD
    store TEXT NOT NULL,
    category TEXT NOT NULL,
    product TEXT NOT NULL,
    orders INTEGER NOT NULL,
    units INTEGER NOT NULL,
    revenue_cents INTEGER NOT NULL,
    cost_cents INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sales_day ON sales(day);
CREATE INDEX IF NOT EXISTS idx_sales_store ON sales(store);
CREATE INDEX IF NOT EXISTS idx_sales_category ON sales(category);
"""


DEMO_FILES = [("4_hospital_visits.csv", "Hospital visits"), ("5_school_results.csv", "School results"),
              ("3_retail_chain_trends.csv", "Retail chain")]


def seed_database(db_path):
    import seed
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA)
    con.execute("DELETE FROM sales")
    con.executemany(
        "INSERT INTO sales(day, store, category, product, orders, units, revenue_cents, cost_cents)"
        " VALUES (?,?,?,?,?,?,?,?)", seed.generate_rows())
    con.commit()
    con.close()


def create_app(db_path=None, seed_if_missing=True, read_only=None, assistant=None,  # pylint: disable=too-many-arguments
               consent=False, auth=False, sync=None):
    """read_only=True disables upload/reset (used for the public hosted demo).
    Defaults to the READ_ONLY=1 environment variable. assistant overrides the
    AI assistant (tests pass a fake AI client). consent=True asks visitors to
    accept the privacy policy and cookies first; auth=True adds sign-in with a
    separate database per account (see accounts.py). sync (see cloud.py) keeps those
    account databases in an online store when the host has no permanent disk."""
    app = Flask(__name__, static_folder=os.path.join(HERE, "static"), static_url_path="/static")
    app.config["DB_PATH"] = db_path or os.path.join(HERE, "retail.db")
    app.config["READ_ONLY"] = (os.environ.get("READ_ONLY") == "1") if read_only is None else read_only
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
    # Browsers must check the scripts and styles on every visit (a cheap 304 when unchanged).
    # Without this they guess a lifetime from Last-Modified and can keep an old theme.js or
    # app.js after a deploy, which leaves the new pages without their buttons and charts.
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

    if seed_if_missing and not os.path.exists(app.config["DB_PATH"]):
        seed_database(app.config["DB_PATH"])
    else:
        con = sqlite3.connect(app.config["DB_PATH"]); con.executescript(SCHEMA); con.close()

    @app.after_request
    def security_headers(resp):
        """Browser-side protections: only this site's own scripts run, the app can't be framed by
        another site (clickjacking), and files are never guessed as another type."""
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return resp

    @app.route("/api/status")
    def status():
        """Which hosting features are switched on (no secrets), to diagnose a deployment."""
        return jsonify({"online_storage": sync is not None, "sign_in": bool(auth),
                        "read_only": bool(app.config["READ_ONLY"])})

    def current_db_path():
        # Signed-in users each have their own database; accounts.gate sets g.db_path
        return g.get("db_path") or app.config["DB_PATH"]

    def prepare_db(path):
        # A new account starts empty so the owner can bring their own data; the Data page
        # still offers the sample data and sample files to practise with.
        con = sqlite3.connect(path)
        for script in (SCHEMA, workspace.SCHEMA, datasets.SCHEMA):
            con.executescript(script)
        con.close()

    def db():
        if "db" not in g:
            g.db = sqlite3.connect(current_db_path())
            g.db.row_factory = sqlite3.Row
        return g.db

    def seed_demo(path):
        """A demo account starts with the sample sales and the three sample files."""
        import seed
        con = sqlite3.connect(path)
        con.executemany(
            "INSERT INTO sales(day, store, category, product, orders, units, revenue_cents, cost_cents)"
            " VALUES (?,?,?,?,?,?,?,?)", seed.generate_rows())
        con.commit()
        for filename, title in DEMO_FILES:
            with open(os.path.join(HERE, "static", "samples", filename), "rb") as f:
                datasets.create_dataset(con, filename, f.read(), title)
        con.close()

    accounts.register(app, prepare_db, consent=consent, auth=auth, sync=sync, seed_demo=seed_demo)
    app.config["LIMITER"] = ratelimit.Limiter()

    @app.before_request
    def rate_limit():
        for method, path, limit, seconds, per in RATE_LIMITS:
            head, _, tail = path.partition("*")
            matches = request.path == path if not tail else (
                request.path.startswith(head) and request.path.endswith(tail))
            if request.method == method and matches:
                key = (g.get("db_path") if per == "account" else None) or ratelimit.client_address()
                if not app.config["LIMITER"].allow(path, key, limit, seconds):
                    return ratelimit.too_many()
        return None

    @app.teardown_appcontext
    def close_db(_exc):
        con = g.pop("db", None)
        if con is not None:
            con.close()

    # ---- helpers -------------------------------------------------------
    def parse_date(value, default):
        if not value:
            return default
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ApiError(f"Invalid date '{value}', expected YYYY-MM-DD")

    def bounds():
        row = db().execute("SELECT MIN(day) lo, MAX(day) hi FROM sales").fetchone()
        if row["lo"] is None:
            return None, None
        return date.fromisoformat(row["lo"]), date.fromisoformat(row["hi"])

    def filters(with_dates=True, override=None, source=None):
        """Returns (where_sql, params, start, end) from the query string (or another dict)."""
        args = request.args if source is None else source
        lo, hi = bounds()
        if lo is None:
            return "1=0", [], date.today(), date.today()
        start = parse_date(args.get("start"), lo)
        end = parse_date(args.get("end"), hi)
        if override:
            start, end = override
        if start > end:
            raise ApiError("start must not be after end")
        where, params = [], []
        if with_dates:
            where += ["day >= ?", "day <= ?"]
            params += [start.isoformat(), end.isoformat()]
        for col in ("store", "category", "product"):
            v = args.get(col)
            if v:
                where.append(f"{col} = ?")
                params.append(str(v))
        return " AND ".join(where) or "1=1", params, start, end

    def money(cents):
        return round((cents or 0) / 100, 2)

    def totals(where, params):
        r = db().execute(
            f"SELECT COALESCE(SUM(revenue_cents),0) rev, COALESCE(SUM(cost_cents),0) cost,"
            f" COALESCE(SUM(orders),0) orders FROM sales WHERE {where}", params).fetchone()
        profit = r["rev"] - r["cost"]
        basket = (r["rev"] / 100 / r["orders"]) if r["orders"] else 0
        return {"sales": money(r["rev"]), "profit": money(profit), "orders": r["orders"],
                "basket": round(basket, 2)}

    def prev_period(start, end):
        """Whole calendar months compare with the preceding whole months; otherwise equal-length days."""
        next_day = end + timedelta(days=1)
        if start.day == 1 and next_day.day == 1:
            months = (end.year - start.year) * 12 + end.month - start.month + 1
            idx = start.year * 12 + start.month - 1 - months
            return date(idx // 12, idx % 12 + 1, 1), start - timedelta(days=1)
        length = (end - start).days + 1
        prev_end = start - timedelta(days=1)
        return prev_end - timedelta(days=length - 1), prev_end

    def pct_change(cur, prev):
        return None if not prev else round((cur - prev) / prev * 100, 1)

    # ---- pages ---------------------------------------------------------
    @app.get("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    # ---- API -----------------------------------------------------------
    @app.get("/api/meta")
    def meta():
        lo, hi = bounds()
        d = db()
        return jsonify({
            "min_date": lo.isoformat() if lo else None,
            "max_date": hi.isoformat() if hi else None,
            "stores": [r[0] for r in d.execute("SELECT DISTINCT store FROM sales ORDER BY store")],
            "categories": [r[0] for r in d.execute("SELECT DISTINCT category FROM sales ORDER BY category")],
            "rows": d.execute("SELECT COUNT(*) FROM sales").fetchone()[0],
            "read_only": app.config["READ_ONLY"],
        })

    @app.get("/api/kpis")
    def kpis():
        where, params, start, end = filters()
        cur = totals(where, params)
        prev_start, prev_end = prev_period(start, end)
        pw, pp, _, _ = filters(override=(prev_start, prev_end))
        prev = totals(pw, pp)
        return jsonify({
            "period": {"start": start.isoformat(), "end": end.isoformat(),
                       "prev_start": prev_start.isoformat(), "prev_end": prev_end.isoformat()},
            "current": cur, "previous": prev,
            "change_pct": {k: pct_change(cur[k], prev[k]) for k in cur},
        })

    @app.get("/api/by-store")
    def by_store():
        where, params, _, _ = filters()
        rows = db().execute(
            f"SELECT store, SUM(revenue_cents) rev, SUM(cost_cents) cost, SUM(orders) orders"
            f" FROM sales WHERE {where} GROUP BY store ORDER BY store", params).fetchall()
        return jsonify([{"store": r["store"], "sales": money(r["rev"]),
                         "profit": money(r["rev"] - r["cost"]), "orders": r["orders"]} for r in rows])

    @app.get("/api/trend")
    def trend():
        grain = request.args.get("grain", "month")
        fmt = {"month": "%Y-%m", "week": "%Y-W%W", "day": "%Y-%m-%d"}.get(grain)
        if not fmt:
            raise ApiError("grain must be month, week or day")
        where, params, _, _ = filters()
        rows = db().execute(
            f"SELECT strftime('{fmt}', day) period, SUM(revenue_cents) rev, SUM(cost_cents) cost,"
            f" SUM(orders) orders FROM sales WHERE {where} GROUP BY period ORDER BY period", params).fetchall()
        return jsonify([{"period": r["period"], "sales": money(r["rev"]),
                         "profit": money(r["rev"] - r["cost"]), "orders": r["orders"]} for r in rows])

    @app.get("/api/categories")
    def categories():
        where, params, _, _ = filters()
        rows = db().execute(
            f"SELECT category, SUM(revenue_cents) rev FROM sales WHERE {where}"
            f" GROUP BY category ORDER BY rev DESC", params).fetchall()
        return jsonify([{"category": r["category"], "sales": money(r["rev"])} for r in rows])

    @app.get("/api/top-products")
    def top_products():
        try:
            limit = max(1, min(int(request.args.get("limit", 8)), 50))
        except ValueError:
            raise ApiError("limit must be an integer")
        where, params, _, _ = filters()
        rows = db().execute(
            f"SELECT product, category, SUM(revenue_cents) rev, SUM(cost_cents) cost, SUM(units) units"
            f" FROM sales WHERE {where} GROUP BY product, category ORDER BY rev DESC LIMIT ?",
            params + [limit]).fetchall()
        return jsonify([{"product": r["product"], "category": r["category"], "sales": money(r["rev"]),
                         "profit": money(r["rev"] - r["cost"]), "units": r["units"]} for r in rows])

    @app.get("/api/heatmap")
    def heatmap():
        where, params, _, _ = filters()
        rows = db().execute(
            f"SELECT store, strftime('%Y-%m', day) period, SUM(revenue_cents) rev FROM sales"
            f" WHERE {where} GROUP BY store, period ORDER BY store, period", params).fetchall()
        return jsonify([{"store": r["store"], "period": r["period"], "sales": money(r["rev"])} for r in rows])

    @app.get("/api/insights")
    def insights():
        return jsonify(compute_insights())

    def compute_insights(source=None):
        where, params, start, end = filters(source=source)
        d = db()
        out = []
        stores = d.execute(
            f"SELECT store, SUM(revenue_cents) rev FROM sales WHERE {where} GROUP BY store ORDER BY rev DESC",
            params).fetchall()
        if not stores:
            return []
        total = sum(r["rev"] for r in stores)
        if len(stores) > 1:
            top, low = stores[0], stores[-1]
            gap = (top["rev"] - low["rev"]) / top["rev"] * 100
            out.append({"level": "info", "text":
                        f"{top['store']} leads with ${top['rev']/100000:.1f}K ({top['rev']/total*100:.0f}% of sales). "
                        f"{low['store']} is lowest at ${low['rev']/100000:.1f}K, {gap:.0f}% below the leader."})
            avg = total / len(stores)
            for r in stores:
                if r["rev"] < 0.85 * avg:
                    out.append({"level": "warn", "text":
                                f"{r['store']} is {100 - r['rev']/avg*100:.0f}% below the store average "
                                f"(${r['rev']/100000:.1f}K vs ${avg/100000:.1f}K). Review staffing and promotions."})
        # growth vs previous period, per store
        prev_start, prev_end = prev_period(start, end)
        pw, pp, _, _ = filters(override=(prev_start, prev_end), source=source)
        prev = {r["store"]: r["rev"] for r in d.execute(
            f"SELECT store, SUM(revenue_cents) rev FROM sales WHERE {pw} GROUP BY store", pp)}
        growth = [(r["store"], pct_change(r["rev"], prev.get(r["store"]))) for r in stores]
        growth = [(s, g_) for s, g_ in growth if g_ is not None]
        if growth:
            best, worst = max(growth, key=lambda x: x[1]), min(growth, key=lambda x: x[1])
            out.append({"level": "good", "text": f"Fastest growth vs previous period: {best[0]} ({best[1]:+.1f}%)."})
            if worst[1] < 0:
                out.append({"level": "warn", "text": f"{worst[0]} is declining vs previous period ({worst[1]:+.1f}%)."})
        cat = d.execute(
            f"SELECT category, SUM(revenue_cents) rev FROM sales WHERE {where} GROUP BY category ORDER BY rev DESC LIMIT 1",
            params).fetchone()
        if cat:
            out.append({"level": "info", "text": f"{cat['category']} is the top category at {cat['rev']/total*100:.0f}% of sales."})
        peak = d.execute(
            f"SELECT strftime('%Y-%m', day) p, SUM(revenue_cents) rev FROM sales WHERE {where}"
            f" GROUP BY p ORDER BY rev DESC LIMIT 1", params).fetchone()
        if peak:
            out.append({"level": "info", "text": f"Peak month: {peak['p']} with ${peak['rev']/100000:.1f}K in sales."})
        return out

    @app.get("/api/export.csv")
    def export_csv():
        where, params, _, _ = filters()
        rows = db().execute(
            f"SELECT day, store, category, product, orders, units, revenue_cents, cost_cents"
            f" FROM sales WHERE {where} ORDER BY day, store, product", params).fetchall()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(REQUIRED_COLUMNS)
        for r in rows:
            w.writerow([r["day"], safe_cell(r["store"]), safe_cell(r["category"]), safe_cell(r["product"]),
                        r["orders"], r["units"],
                        f"{r['revenue_cents']/100:.2f}", f"{r['cost_cents']/100:.2f}"])
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=retail_sales_export.csv"})

    @app.before_request
    def block_writes_when_read_only():
        if app.config["READ_ONLY"] and request.method in ("POST", "PUT", "PATCH", "DELETE") \
                and request.path not in READ_ONLY_ALLOWED:
            return jsonify({"error": "This public demo is read-only. Run it locally to upload data."}), 403

    @app.post("/api/upload")
    def upload():
        f = request.files.get("file")
        if not f:
            raise ApiError("No file uploaded (field name must be 'file')")
        mode = request.form.get("mode", "replace")
        if mode not in ("replace", "append"):
            raise ApiError("mode must be replace or append")
        try:
            text = f.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ApiError("File must be UTF-8 encoded CSV")
        reader = csv.DictReader(io.StringIO(text))
        header = [h.strip().lower() for h in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if missing:
            raise ApiError("Missing columns: " + ", ".join(missing))
        good, errors = [], []
        for n, raw in enumerate(reader, start=2):
            r = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
            try:
                day = date.fromisoformat(r["date"]).isoformat()
                if not (r["store"] and r["category"] and r["product"]):
                    raise ValueError("store, category and product are required")
                orders, units = int(r["orders"]), int(r["units"])
                rev, cost = Decimal(r["revenue"]), Decimal(r["cost"])
                if orders < 0 or units < 0 or rev < 0 or cost < 0:
                    raise ValueError("numbers must not be negative")
                good.append((day, r["store"], r["category"], r["product"], orders, units,
                             int(rev * 100), int(cost * 100)))
            except (ValueError, InvalidOperation) as e:
                errors.append(f"line {n}: {e}")
        if errors:
            raise ApiError(f"{len(errors)} invalid row(s); nothing imported. " + "; ".join(errors[:5]))
        if not good:
            raise ApiError("File has no data rows")
        d = db()
        with d:
            if mode == "replace":
                d.execute("DELETE FROM sales")
            d.executemany(
                "INSERT INTO sales(day, store, category, product, orders, units, revenue_cents, cost_cents)"
                " VALUES (?,?,?,?,?,?,?,?)", good)
        return jsonify({"imported": len(good), "mode": mode})

    @app.post("/api/reset")
    def reset():
        seed_database(current_db_path())
        return jsonify({"ok": True})

    @app.errorhandler(413)
    def too_large(_e):
        return jsonify({"error": "File too large (max 10 MB)"}), 413

    @app.errorhandler(404)
    def not_found(_e):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Not found"}), 404
        return send_from_directory(app.static_folder, "notfound.html"), 404

    @app.errorhandler(ApiError)
    def api_error(e):
        return jsonify({"error": str(e)}), 400

    workspace.register(app, db=db, filters=filters, insights=compute_insights, error_cls=ApiError,
                       assistant=assistant or Assistant(ChatClient.from_env()))
    forecast.register(app, db=db, filters=filters, error_cls=ApiError)
    datasets.register(app, db=db, error_cls=ApiError)
    sqlbench.register(app, db=db, error_cls=ApiError)
    marts.register(app, error_cls=ApiError)
    return app


def safe_cell(value):
    """Spreadsheet apps run a cell that starts with = + - @ (or a tab/return) as a formula, so a store
    name like '=HYPERLINK(...)' in an upload could run when someone opens the export. A leading
    apostrophe makes Excel and Sheets show it as plain text."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


class ApiError(Exception):
    pass


_sync = cloud.from_env()
if os.environ.get("VERCEL"):
    # Hosted on Vercel: the filesystem is read-only except /tmp. With an online store set up
    # (see cloud.py) people sign in and keep their own data; without one it is a read-only demo.
    _db_path, _read_only = "/tmp/retail.db", _sync is None
else:
    _db_path, _read_only = None, None            # local: ./retail.db, READ_ONLY env var

# Top-level WSGI app (Vercel and gunicorn look for this name). Visitors always
# accept the privacy policy first; sign-in needs a writable disk, so the hosted
# read-only demo skips it. AUTH=0 switches sign-in off for a single-user setup.
# With an online store set up, a leftover READ_ONLY=1 setting is ignored on Vercel.
_demo = _read_only or (os.environ.get("READ_ONLY") == "1" and not (_sync and os.environ.get("VERCEL")))
app = create_app(db_path=_db_path, read_only=False if _sync and os.environ.get("VERCEL") else _read_only,
                 consent=True, sync=_sync, auth=not _demo and os.environ.get("AUTH") != "0")

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
