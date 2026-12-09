import smtplib
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from aura.api import build_state, create_app

ADMIN = "unit-test-admin-token-0001"


def make_client(settings, **overrides):
    settings = replace(settings, **overrides)
    app = create_app(settings=settings, state=build_state(settings))
    return TestClient(app), settings


@pytest.fixture
def client(settings):
    c, _ = make_client(settings, admin_token=ADMIN, allowed_origins=["https://shop.example.com"])
    return c


def ask(client, message, session_id="api-session-1", **headers):
    return client.post("/chat", json={"message": message, "session_id": session_id}, headers=headers)


def test_health_and_pages(client):
    health = client.get("/health").json()
    assert health["status"] == "Running" and health["products"] == 17 and health["llm"] == "offline"
    for path in ["/", "/demo", "/admin", "/static/widget/aura-widget.js", "/static/widget/example.html"]:
        assert client.get(path).status_code == 200, path
    page = client.get("/demo")
    assert "Content-Security-Policy" in page.headers and page.headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy" not in client.get("/docs").headers  # Swagger UI needs its CDN assets


def test_public_config_has_no_secrets(client, settings):
    body = client.get("/api/config").text.lower()
    assert "groq" not in body and "token" not in body and "password" not in body


def test_chat_contract_is_backwards_compatible(client):
    data = ask(client, "What is your return policy?").json()
    assert data["response"] and data["session_id"] == "api-session-1"
    assert data["sources"][0]["doc_id"] == "return-policy" and data["intent"] == "policy"


def test_chat_issues_session_when_missing_or_invalid(client):
    a = client.post("/chat", json={"message": "hi"}).json()["session_id"]
    b = client.post("/chat", json={"message": "hi", "session_id": "../../etc"}).json()["session_id"]
    assert a != b and len(a) >= 16 and "/" not in b


def test_product_prices_in_response_match_catalog(client, catalog):
    data = ask(client, "Do you have accessories under $100?").json()
    assert data["products"]
    for card in data["products"]:
        assert card["price_label"] == catalog.get(card["id"]).price_label()
        assert float(card["price_min"]) <= 100


def test_input_validation(client):
    assert ask(client, "x" * 801).status_code == 422
    assert ask(client, "   ").status_code == 422
    assert client.post("/chat", json={}).status_code == 422


def test_rate_limit_per_session(settings):
    c, _ = make_client(settings, rate_limit_session_per_minute=3, rate_limit_ip_per_minute=100)
    codes = [ask(c, "hi", session_id="limited-session").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert ask(c, "hi", session_id="other-session-1").status_code == 200


def test_rate_limit_per_ip(settings):
    c, _ = make_client(settings, rate_limit_session_per_minute=100, rate_limit_ip_per_minute=2)
    codes = [ask(c, "hi", session_id=f"ip-session-{i:03d}").status_code for i in range(3)]
    assert codes[-1] == 429


def test_cors_allows_only_configured_origins(client):
    ok = client.options("/chat", headers={"Origin": "https://shop.example.com", "Access-Control-Request-Method": "POST"})
    bad = client.options("/chat", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert ok.headers.get("access-control-allow-origin") == "https://shop.example.com"
    assert "access-control-allow-origin" not in bad.headers


def test_session_isolation_over_api(client):
    ask(client, "Tell me about the Sahara Suede Tote", session_id="alice-api-01")
    alice = ask(client, "Is this item available in another color?", session_id="alice-api-01").json()
    bob = ask(client, "Is this item available in another color?", session_id="bobby-api-01").json()
    assert alice["products"][0]["id"] == "A102"
    assert bob["products"] == []
    preview = client.post("/handoff/preview", json={"session_id": "bobby-api-01"}).json()["transcript"]
    assert all("Sahara Suede Tote" not in t["text"] for t in preview if t["role"] == "customer")


def test_unexpected_error_is_generic(client):
    client.app.state.aura.chat.chat = lambda *a: (_ for _ in ()).throw(RuntimeError("secret path /etc/x"))
    with TestClient(client.app, raise_server_exceptions=False) as safe:
        resp = ask(safe, "hello")
    assert resp.status_code == 500 and "secret" not in resp.text and "error_id" in resp.json()


# ---------------------------------------------------------------- hand-off
def handoff_body(**overrides):
    body = {"session_id": "handoff-session", "email": "jane@example.com", "name": "Jane",
            "message": "My order arrived damaged.", "include_transcript": True, "consent": True}
    body.update(overrides)
    return body


def test_handoff_requires_consent_and_valid_email(client):
    assert client.post("/handoff", json=handoff_body(consent=False)).status_code == 422
    assert client.post("/handoff", json=handoff_body(email="not-an-email")).status_code == 422
    assert client.post("/handoff", json=handoff_body(message="hi")).status_code == 422


def test_handoff_demo_mode_sends_nothing(client, monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **k: pytest.fail("SMTP must not be used in demo mode"))
    ask(client, "What is your return policy?", session_id="handoff-session")
    data = client.post("/handoff", json=handoff_body()).json()
    assert data["delivered"] is False and data["mode"] == "demo" and data["ticket_id"].startswith("AURA-")
    assert "What is your return policy?" in data["preview"]


def test_handoff_respects_transcript_choice(client):
    ask(client, "private question about rings", session_id="handoff-session")
    data = client.post("/handoff", json=handoff_body(include_transcript=False)).json()
    assert "private question" not in data["preview"] and "chose not to share" in data["preview"]


def test_handoff_honeypot_and_rate_limit(settings):
    c, _ = make_client(settings, handoff_limit_per_hour=2)
    assert c.post("/handoff", json=handoff_body(website="http://spam")).json()["delivered"] is False
    codes = [c.post("/handoff", json=handoff_body()).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_handoff_smtp_mode_uses_configured_server(settings, monkeypatch):
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent["host"] = host

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            sent["tls"] = True

        def login(self, user, password):
            sent["user"] = user

        def send_message(self, msg):
            sent["to"] = msg["To"]
            sent["reply_to"] = msg["Reply-To"]

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    c, _ = make_client(settings, handoff_mode="smtp", smtp_host="smtp.test", support_email="help@store.test",
                       smtp_username="bot")
    data = c.post("/handoff", json=handoff_body()).json()
    assert data["delivered"] is True and "preview" not in data
    assert sent == {"host": "smtp.test", "tls": True, "user": "bot", "to": "help@store.test",
                    "reply_to": "jane@example.com"}


def test_handoff_smtp_failure_is_reported(settings, monkeypatch):
    def broken(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(smtplib, "SMTP", broken)
    c, _ = make_client(settings, handoff_mode="smtp", smtp_host="smtp.test", support_email="help@store.test")
    resp = c.post("/handoff", json=handoff_body())
    assert resp.status_code == 502 and "couldn't send" in resp.json()["detail"]


def test_handoff_disabled(settings):
    c, _ = make_client(settings, handoff_mode="disabled")
    assert c.post("/handoff", json=handoff_body()).status_code == 503


# ---------------------------------------------------------------- admin
def auth():
    return {"Authorization": f"Bearer {ADMIN}"}


def test_admin_disabled_without_token(settings):
    c, _ = make_client(settings, admin_token="")
    assert c.get("/admin/api/status", headers=auth()).status_code == 403


def test_admin_rejects_bad_token_and_legacy_upload(client):
    assert client.get("/admin/api/status").status_code == 401
    assert client.get("/admin/api/status", headers={"Authorization": "Bearer wrong-token-xxxxxxxx"}).status_code == 401
    assert client.post("/upload", files={"file": ("a.txt", b"hello world policy", "text/plain")}).status_code == 401


def test_admin_catalog_validate_then_publish(client, settings):
    good = settings.catalog_path.read_text().replace("245.00", "260.00")
    dry = client.post("/admin/api/catalog", headers=auth(), data={"dry_run": "true"},
                      files={"file": ("products.csv", good, "text/csv")}).json()
    assert dry["ok"] and not dry["published"]
    assert ask(client, "How much is the Midnight Onyx Crossbody?").json()["products"][0]["price_label"] == "$245.00"
    pub = client.post("/admin/api/catalog", headers=auth(), data={"dry_run": "false"},
                      files={"file": ("products.csv", good, "text/csv")}).json()
    assert pub["published"]
    assert ask(client, "How much is the Midnight Onyx Crossbody?").json()["products"][0]["price_label"] == "$260.00"
    assert "260.00" in settings.catalog_path.read_text()


def test_admin_catalog_rejects_invalid_file(client):
    bad = client.post("/admin/api/catalog", headers=auth(), data={"dry_run": "false"},
                      files={"file": ("products.csv", "product_id,name\nX,Y\n", "text/csv")}).json()
    assert not bad["ok"] and not bad["published"]
    assert client.get("/health").json()["products"] == 17
    exe = client.post("/admin/api/catalog", headers=auth(), files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert exe.status_code == 400


def test_admin_knowledge_upload_and_delete(client):
    doc = b"## Gift cards\nAura gift cards are valid for 12 months and can be used on any product."
    up = client.post("/admin/api/knowledge", headers=auth(), data={"title": "Gift Cards", "category": "faq"},
                     files={"file": ("gift-cards.md", doc, "text/markdown")}).json()
    assert up["doc_id"] == "gift-cards"
    answer = ask(client, "How long are gift cards valid?").json()
    assert "12 months" in answer["response"] and answer["sources"][0]["doc_id"] == "gift-cards"
    assert client.post("/admin/api/knowledge/gift-cards/delete", headers=auth()).json()["status"] == "deleted"
    assert client.post("/admin/api/knowledge/../../etc/delete", headers=auth()).status_code == 404
