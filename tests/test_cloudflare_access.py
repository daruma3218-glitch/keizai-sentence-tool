"""旧入口・過去のセッションを拒否し、新入口と機械の診断口を維持する。"""
import sys
import time
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as appmod
import cloudflare_access as ca

TEAM = "https://apprendre.cloudflareaccess.com"
AUD = "aud-for-studios"
ORIGIN = "https://keizai-sentence-tool-kouta.onrender.com"
CANONICAL = "https://sozai.apprendre.jp"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(aud=AUD, iss=TEAM, exp=None, key=KEY, email="someone@example.com"):
    now = int(time.time())
    return jwt.encode({"email": email, "aud": [aud], "iss": iss, "iat": now,
                       "exp": exp if exp is not None else now + 600}, key, algorithm="RS256")


class _Keys:
    def get_signing_key_from_jwt(self, _token):
        return type("K", (), {"key": KEY.public_key()})()


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("CF_ACCESS_AUD", AUD)
    monkeypatch.setattr(ca, "_jwks", lambda team: _Keys())
    monkeypatch.setattr(appmod, "APP_PASSWORD", "test-password")
    appmod.app.config["TESTING"] = True
    return appmod.app.test_client()


@pytest.mark.parametrize("path, mime", [
    ("/howto", "text/html"), ("/howto/", "text/html"),
    ("/howto/guide.css", "text/css"), ("/howto/guide.js", "text/javascript"),
    ("/howto/video.mp4", "video/mp4"), ("/howto/manual.pdf", "application/pdf"),
    ("/howto/practice", "text/html"),
])
def test_tutorial_is_read_only_and_has_no_session(client, path, mime):
    with client.head(path, base_url=ORIGIN) as response:
        assert response.status_code == 200
        assert response.mimetype == mime
        assert response.content_length > 0
        assert "noindex" in response.headers["X-Robots-Tag"]
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert "Set-Cookie" not in response.headers
    assert client.post(path, base_url=ORIGIN).status_code == 401


def test_tutorial_reading_never_grants_studio_access(client):
    with client.get("/howto?channel=sample", base_url=ORIGIN) as response:
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'href="' + ORIGIN + '/howto"' in html
        assert "channel=sample" not in html
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
        assert "Set-Cookie" not in response.headers
    for path in ("/materials", "/materials/guide", "/howto/other"):
        assert client.get(path, base_url=ORIGIN).headers["Location"] == CANONICAL + path
        assert client.get(path, base_url=CANONICAL).status_code == 401
    assert client.get("/api/key-attribution", base_url=ORIGIN).status_code == 401


@pytest.mark.parametrize("name, signature", [("manual.pdf", b"%PDF"), ("video.mp4", b"ftyp")])
def test_lesson_can_seek_without_fetching_entire_file(client, name, signature):
    with client.get("/howto/" + name, base_url=ORIGIN, headers={"Range": "bytes=0-15"}) as response:
        assert response.status_code == 206
        assert response.headers["Content-Range"].startswith("bytes 0-15/")
        assert len(response.data) == 16 and signature in response.data


def test_valid_proof_is_required_on_each_request(client):
    headers = {ca.HEADER: token()}
    assert client.get("/", base_url=CANONICAL, headers=headers).status_code == 200
    assert client.get("/api/key-attribution", base_url=CANONICAL, headers=headers).status_code == 200
    assert client.get("/api/key-attribution", base_url=CANONICAL).status_code == 401


@pytest.mark.parametrize("bad", [lambda: token(aud="another-app"),
    lambda: token(iss="https://other.cloudflareaccess.com"),
    lambda: token(exp=int(time.time()) - 3600), lambda: token(key=OTHER),
    lambda: token(email=""), lambda: "forged"])
def test_invalid_proof_cannot_reuse_an_old_session(client, bad):
    with client.session_transaction(base_url=CANONICAL) as session:
        session["authenticated"] = True
    response = client.get("/api/key-attribution", base_url=CANONICAL, headers={ca.HEADER: bad()})
    assert response.status_code == 401 and response.is_json


def test_old_password_and_session_no_longer_grant_access(client):
    assert client.post("/login", base_url=ORIGIN, data={"password": "test-password"}).status_code == 401
    with client.session_transaction(base_url=ORIGIN) as session:
        session["authenticated"] = True
    assert client.get("/api/key-attribution", base_url=ORIGIN).status_code == 401
    assert client.post("/start", base_url=ORIGIN).status_code == 401


def test_old_links_preserve_path_and_query_but_go_to_the_protected_host(client):
    response = client.get("/progress/example?channel=otona", base_url=ORIGIN)
    assert response.status_code == 302
    assert response.headers["Location"] == CANONICAL + "/progress/example?channel=otona"
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get("/login", base_url=ORIGIN).headers["Location"] == CANONICAL


def test_api_is_denied_instead_of_redirecting_even_with_a_forged_host(client):
    response = client.get("/api/key-attribution", base_url=CANONICAL)
    assert response.status_code == 401 and response.is_json


def test_non_secret_read_only_version_stays_available(client):
    response = client.get("/version", base_url=ORIGIN)
    assert response.status_code == 200 and response.is_json
    assert client.post("/version", base_url=ORIGIN).status_code == 401


def test_render_probe_checks_local_storage_without_waiting_for_worker(client, monkeypatch, tmp_path):
    import subsk_gateway
    calls = []
    monkeypatch.setattr(subsk_gateway, "_conf", lambda: ("unused", "unused"))
    monkeypatch.setattr(subsk_gateway, "_worker_alive", lambda: calls.append("heartbeat") or True)
    monkeypatch.setattr(appmod, "OUTPUT_DIR", tmp_path)
    headers = {"User-Agent": "Render/1.0"}
    probe = client.get("/version", base_url=ORIGIN, headers=headers)
    assert probe.status_code == 200 and not calls and probe.cache_control.no_store
    assert probe.get_json()["ready"] is True
    assert client.get("/api/key-attribution", base_url=ORIGIN, headers=headers).status_code == 401
    assert client.post("/version", base_url=ORIGIN, headers=headers).status_code == 401
    assert client.get("/version", base_url=ORIGIN).get_json()["subsk_worker_alive"] is True
    assert calls == ["heartbeat"]
    monkeypatch.setattr(appmod, "OUTPUT_DIR", tmp_path / "unavailable")
    assert client.get("/version", base_url=ORIGIN, headers=headers).status_code == 503


def test_google_privacy_is_static_public_get_only_without_granting_access(client):
    response = client.get("/google-privacy", base_url=ORIGIN)
    assert response.status_code == 200
    assert "Google連携のプライバシーポリシー" in response.get_data(as_text=True)
    assert "drive.file" in response.get_data(as_text=True)
    assert not response.headers.get("Set-Cookie")
    assert client.post("/google-privacy", base_url=ORIGIN).status_code == 401
    assert client.get("/google-privacy/anything", base_url=CANONICAL).status_code == 401
    assert client.get("/api/key-attribution", base_url=ORIGIN).status_code == 401


def test_production_missing_audience_fails_closed_even_without_password(client, monkeypatch):
    monkeypatch.setenv("RENDER_SERVICE_ID", "srv-offline-test")
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    monkeypatch.setattr(appmod, "APP_PASSWORD", "")
    assert client.get("/", base_url=CANONICAL, headers={ca.HEADER: token()}).status_code == 401
    assert client.post("/login", base_url=ORIGIN, data={"password": ""}).status_code == 401


def test_local_development_without_cloudflare_keeps_password_login(client, monkeypatch):
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    response = client.get("/")
    assert response.status_code == 302 and "/login" in response.headers["Location"]
    assert client.post("/login", data={"password": "test-password"}).status_code == 302
    assert client.get("/").status_code == 200


@pytest.mark.parametrize("extra", [
    {"Origin": "https://outside.example"},
    {"Origin": "https://other.apprendre.jp"},
    {"Origin": "null"},
    {"Origin": "null", "Sec-Fetch-Site": "same-site"},
    {"Origin": "null", "Sec-Fetch-Site": "cross-site"},
    {"Origin": CANONICAL.replace("https:", "http:")},
    {"Origin": CANONICAL + ":444"},
    {"Origin": CANONICAL + ":0"},
    {"Origin": CANONICAL + ".outside.example"},
    {"Origin": CANONICAL + "/path"},
    {"Origin": CANONICAL + "?query"},
    {"Origin": CANONICAL.replace("https://", "https://someone@")},
    {"Origin": CANONICAL + ":invalid"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
    {"Origin": CANONICAL, "Sec-Fetch-Site": "cross-site"},
])
def test_foreign_browser_cannot_start_work_with_valid_login(client, monkeypatch, extra):
    called = []
    monkeypatch.setitem(appmod.app.view_functions, "start_job", lambda: (called.append(True) or "", 204))
    response = client.post("/start", base_url=CANONICAL,
                           headers={ca.HEADER: token(), **extra})
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    assert not called


@pytest.mark.parametrize("extra", [
    {"Origin": CANONICAL, "Sec-Fetch-Site": "same-origin"},
    {"Origin": "null", "Sec-Fetch-Site": "same-origin"},  # 送信元を隠すブラウザー（2026-12-23）
    {"Origin": CANONICAL + ":443"},
    {"Sec-Fetch-Site": "same-origin"},
    {},
])
def test_same_origin_and_authenticated_machine_requests_still_work(client, monkeypatch, extra):
    called = []
    monkeypatch.setitem(appmod.app.view_functions, "start_job", lambda: (called.append(True) or "", 204))
    response = client.post("/start", base_url=CANONICAL,
                           headers={ca.HEADER: token(), **extra})
    assert response.status_code == 204
    assert called == [True]
