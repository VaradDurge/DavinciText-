from fastapi.testclient import TestClient

from davtext.server import app

client = TestClient(app)
BUILD = {"fps": "24", "start_tc": "01:00:00:00", "captions": [{"text": "hi", "start": 1.0, "end": 2.0}]}


def test_hosted_origin_gets_cors_and_private_network_headers():
    pre = client.options("/api/build", headers={
        "Origin": "https://opendavinci.vercel.app",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Private-Network": "true",
    })
    assert pre.status_code == 204
    assert pre.headers["access-control-allow-origin"] == "https://opendavinci.vercel.app"
    assert pre.headers["access-control-allow-private-network"] == "true"
    r = client.post("/api/build", json=BUILD, headers={"Origin": "https://opendavinci.vercel.app"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "https://opendavinci.vercel.app"


def test_other_websites_are_refused():
    for origin in ("https://evil.example", "https://opendavinci-evil.vercel.app", "http://127.0.0.1.evil.example"):
        assert client.post("/api/build", json=BUILD, headers={"Origin": origin}).status_code == 403


def test_local_page_and_no_origin_work():
    assert client.post("/api/build", json=BUILD, headers={"Origin": "http://127.0.0.1:8765"}).status_code == 200
    assert client.post("/api/build", json=BUILD).status_code == 200
