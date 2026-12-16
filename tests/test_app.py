import gzip
import json
import os
import re

import pytest
from werkzeug.security import generate_password_hash

TOKEN = "t" * 40


def _summary(**over):
    s = {
        "kind": "unscatter-retail-sales", "version": 1, "asOf": "2026-12-16",
        "dataThrough": "2026-10-19", "months": 12, "rowLimit": 2000, "truncated": [],
        "metrics": {"open_order_count": 2, "left_to_invoice": 230.0, "invoiced_short_count": 1,
                    "invoiced_short_amount": 10.0, "receivables": 160.0, "past_due": 120.0,
                    "over_90": 0.0, "period_ordered": 450.0, "period_invoiced": 260.0,
                    "period_invoice_count": 3, "linked_share": 0.667, "orders_without_invoice": 1,
                    "invoices_unlinked_reference": 1},
        "openOrders": [{"order": "SO-2", "customer": "The Cafe <b>", "reason": "Partly invoiced",
                        "status": "partially_invoiced", "date": "2026-10-01", "daysOpen": 76,
                        "total": 300.0, "invoiced": 120.0, "left": 180.0, "invoices": 1}],
        "aging": [{"bucket": "Current", "balance": 40.0, "invoices": 1},
                  {"bucket": "61-90", "balance": 120.0, "invoices": 1}],
        "unpaid": [{"invoice": "INV-2", "customer": "The Cafe", "status": "Overdue",
                    "date": "2026-10-02", "due": "2026-10-02", "daysPastDue": 75,
                    "bucket": "61-90", "total": 120.0, "balance": 120.0}],
        "topBalances": [{"customer": "The Cafe", "balance": 120.0, "invoices": 1,
                         "oldestDaysPastDue": 75}],
        "trend": [{"month": "2026-11-01", "ordered": 50.0, "orders": 1, "invoiced": 0.0,
                   "invoices": 0},
                  {"month": "2026-12-01", "ordered": 0.0, "orders": 0, "invoiced": 40.0,
                   "invoices": 1}],
        "topCustomers": [{"customer": "Corner Shop", "invoiced": 140.0, "invoices": 2}],
        "topProducts": [{"item": "Gadget", "sku": None, "quantity": 1, "sales": 120.0,
                         "invoices": 1}],
        "ordersWithoutInvoice": [{"order": "SO-3", "customer": "Corner Shop",
                                  "status": "confirmed", "date": "2026-11-01", "total": 50.0}],
        "invoicesUnlinked": [{"invoice": "INV-3", "customer": "Corner Shop",
                              "date": "2026-12-01", "orderNumber": "SO-99", "total": 40.0}],
    }
    s.update(over)
    return s


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("RS_SECRET_KEY", "k" * 40)
    monkeypatch.setenv("RS_INSECURE_DEV", "1")
    monkeypatch.setenv("RS_PUSH_TOKEN_CRS", TOKEN)
    monkeypatch.setenv("RS_PUSH_TOKEN_ACME", "a" * 40)
    inst = tmp_path / "instance"
    inst.mkdir()
    (inst / "clients.json").write_text(json.dumps({"clients": {
        "crs": {"name": "CRS", "push_token_env": "RS_PUSH_TOKEN_CRS"},
        "acme": {"name": "Acme", "push_token_env": "RS_PUSH_TOKEN_ACME"},
    }}))
    (inst / "users.json").write_text(json.dumps({"users": {
        "owner@crs.com": {"name": "Owner", "clients": ["crs"],
                          "hash": generate_password_hash("correct horse battery")},
        "tammy@unscatterllc.com": {"name": "Tammy", "clients": ["*"], "admin": True,
                                   "hash": generate_password_hash("another long password")},
    }}))
    from rs import create_app
    a = create_app(instance_path=str(inst))
    a.config["TESTING"] = True
    return a


def _base():
    return {"SCRIPT_NAME": "/rs"}


def _client(app):
    return app.test_client()


def _login(c, email, pw):
    page = c.get("/login", environ_base=_base())
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True)).group(1)
    return c.post("/login", data={"email": email, "password": pw, "csrf_token": token},
                  environ_base=_base())


def _publish(c, slug="crs", token=TOKEN, body=None, gz=True):
    raw = json.dumps(body if body is not None else _summary()).encode()
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    if gz:
        raw = gzip.compress(raw)
        headers["Content-Encoding"] = "gzip"
    return c.post("/api/%s/publish" % slug, data=raw, headers=headers, environ_base=_base())


def test_publish_requires_the_clients_token(app):
    c = _client(app)
    assert _publish(c, token="wrong" * 10).status_code == 401
    assert _publish(c, slug="acme").status_code == 401  # CRS token can't publish Acme
    assert _publish(c, slug="nobody").status_code == 401
    assert _publish(c, body={"kind": "something-else"}).status_code == 400
    r = _publish(c)
    assert r.status_code == 200 and r.get_json()["ok"]
    assert os.path.exists(os.path.join(app.instance_path, "rs_crs.json"))
    assert _publish(c, gz=False).status_code == 200
    assert os.path.exists(os.path.join(app.instance_path, "rs_crs.prev.json"))


def test_pages_need_sign_in_and_stay_under_rs(app):
    c = _client(app)
    r = c.get("/c/crs/", environ_base=_base())
    assert r.status_code == 302
    assert r.headers["Location"].startswith("/rs/login?next=/rs/c/crs/")
    assert c.get("/robots.txt").get_data(as_text=True).startswith("User-agent")


def test_client_user_sees_only_their_business(app):
    c = _client(app)
    _publish(c)
    r = _login(c, "owner@crs.com", "correct horse battery")
    assert r.status_code == 302
    assert r.headers["Location"] == "/rs/"
    assert c.get("/", environ_base=_base()).headers["Location"] == "/rs/c/crs/"
    html = c.get("/c/crs/", environ_base=_base()).get_data(as_text=True)
    assert "$230.00" in html and "Ordered vs invoiced" in html and "<svg" in html
    for page in ("open-orders", "receivables", "trend", "match"):
        assert c.get("/c/crs/" + page, environ_base=_base()).status_code == 200
    oo = c.get("/c/crs/open-orders", environ_base=_base()).get_data(as_text=True)
    assert "The Cafe &lt;b&gt;" in oo  # names from the data are escaped
    assert c.get("/c/acme/", environ_base=_base()).status_code == 404
    assert c.get("/c/crs/nope", environ_base=_base()).status_code == 404
    csv = c.get("/c/crs/open-orders?format=csv&table=open-orders", environ_base=_base())
    assert csv.mimetype == "text/csv" and "SO-2" in csv.get_data(as_text=True)


def test_admin_sees_every_business_and_empty_state(app):
    c = _client(app)
    _login(c, "tammy@unscatterllc.com", "another long password")
    home = c.get("/", environ_base=_base()).get_data(as_text=True)
    assert "CRS" in home and "Acme" in home
    assert "Nothing has been published" in c.get("/c/acme/", environ_base=_base()).get_data(as_text=True)


def test_bad_password_locks_after_five_tries(app):
    c = _client(app)
    for _ in range(5):
        assert _login(c, "owner@crs.com", "nope").status_code == 401
    assert _login(c, "owner@crs.com", "correct horse battery").status_code == 429


def test_posts_without_csrf_are_refused(app):
    c = _client(app)
    _login(c, "owner@crs.com", "correct horse battery")
    assert c.post("/logout", environ_base=_base()).status_code == 400


def test_password_change_ends_old_sessions(app):
    c = _client(app)
    _login(c, "owner@crs.com", "correct horse battery")
    assert c.get("/c/crs/", environ_base=_base()).status_code == 200
    path = os.path.join(app.instance_path, "users.json")
    with open(path) as f:
        d = json.load(f)
    d["users"]["owner@crs.com"]["hash"] = generate_password_hash("a brand new password")
    with open(path, "w") as f:
        json.dump(d, f)
    assert c.get("/c/crs/", environ_base=_base()).status_code == 302
