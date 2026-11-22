"""Web app tests: auth, CSRF, portfolio ownership and validation. The risk engine is stubbed."""
import importlib.util
import os
import re
import sys
from pathlib import Path

import pytest

pytest.importorskip("flask")      # web dependencies are not in the data-processor test image
pytest.importorskip("requests")

ROOT = Path(__file__).resolve().parents[1]
STOCKS = [{"symbol": s, "sector": "IT"} for s in ("TCS", "INFY", "WIPRO", "RELIANCE", "HDFCBANK", "ITC")]


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    os.environ["DB_PATH"] = str(tmp_path_factory.mktemp("db") / "fintel.db")
    os.environ["SECRET_KEY"] = "test"
    spec = importlib.util.spec_from_file_location("fintel_web", ROOT / "services" / "web" / "app.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["fintel_web"] = module   # Flask locates templates through the registered module
    spec.loader.exec_module(module)
    module.app.config["TESTING"] = True

    def fake_engine(method, path, payload=None, timeout=20):
        if path == "/stocks":
            return 200, STOCKS
        if path == "/analyze":
            return 200, {"stub": True, "holdings": payload["holdings"]}
        return 404, {"error": "not stubbed"}
    module.engine = fake_engine
    return module


def client(web):
    c = web.app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "token"
    return c


def refresh_csrf(c):
    with c.session_transaction() as s:   # login/signup clear the session, as a real page load would re-issue it
        s["csrf"] = "token"


def signup(c, username, password="password123"):
    r = c.post("/signup", data={"username": username, "password": password, "confirm": password, "csrf": "token"})
    refresh_csrf(c)
    return r


def test_post_without_csrf_token_is_rejected(web):
    r = web.app.test_client().post("/signup", data={"username": "nocsrf", "password": "password123", "confirm": "password123"})
    assert r.status_code == 400


def test_signup_adds_a_sample_portfolio(web):
    c = client(web)
    assert signup(c, "alice").status_code == 302
    assert "Sample Portfolio" in c.get("/dashboard").get_data(as_text=True)


def test_signup_validation(web):
    c = client(web)
    assert signup(c, "ab").status_code == 400                      # username too short
    assert signup(c, "bobby", "short").status_code == 400         # password too short
    signup(c, "carol")
    assert signup(client(web), "carol").status_code == 400        # taken


def test_login_and_safe_redirect(web):
    signup(client(web), "dave")
    c = client(web)
    assert c.post("/login", data={"username": "dave", "password": "wrong", "csrf": "token"}).status_code == 401
    r = c.post("/login?next=//evil.example", data={"username": "dave", "password": "password123", "csrf": "token"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/dashboard")


def new_portfolio(c, symbols, amounts):
    return c.post("/portfolios/new", data={"name": "Test", "symbol": symbols, "amount": amounts, "csrf": "token"})


def test_portfolio_validation(web):
    c = client(web)
    signup(c, "erin")
    assert new_portfolio(c, ["NOPE"], ["1000"]).status_code == 400
    assert new_portfolio(c, ["TCS"], ["0"]).status_code == 400
    assert new_portfolio(c, ["TCS"], ["abc"]).status_code == 400
    r = new_portfolio(c, ["TCS", "INFY", "TCS"], ["1,000", "2000", "500"])
    assert r.status_code == 302
    case_id = int(re.search(r"/portfolios/(\d+)", r.headers["Location"]).group(1))
    holdings = c.get(f"/api/portfolios/{case_id}/analysis").get_json()["holdings"]
    assert {h["symbol"]: h["amount"] for h in holdings} == {"TCS": 1500.0, "INFY": 2000.0}   # duplicates merged


def test_users_cannot_see_each_others_portfolios(web):
    owner = client(web)
    signup(owner, "frank")
    case_id = int(re.search(r"/portfolios/(\d+)", new_portfolio(owner, ["ITC"], ["5000"]).headers["Location"]).group(1))
    other = client(web)
    signup(other, "grace")
    assert other.get(f"/portfolios/{case_id}").status_code == 404
    assert other.get(f"/api/portfolios/{case_id}/analysis").status_code == 404
    assert other.post(f"/portfolios/{case_id}/delete", data={"csrf": "token"}).status_code == 404


def test_pages_require_login(web):
    r = web.app.test_client().get("/dashboard")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_health(web):
    assert web.app.test_client().get("/health").status_code == 200
