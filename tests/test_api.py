from fastapi.testclient import TestClient

from app.api import app
from conftest import drain, sample


def test_upload_index_ask_over_http(settings, conn):
    with TestClient(app) as client:
        r = client.post("/api/documents", files=[
            ("files", ("data-retention-policy.pdf", sample("data-retention-policy.pdf"), "application/pdf")),
            ("files", ("notes.exe", b"x", "application/octet-stream")),
        ])
        assert r.status_code == 202
        outcomes = r.json()["results"]
        assert outcomes[0]["outcome"] == "queued" and "error" in outcomes[1]

        assert client.get("/api/documents").json()["documents"][0]["status"] == "queued"
        drain(conn, settings)
        assert client.get("/api/documents").json()["documents"][0]["status"] == "ready"

        again = client.post("/api/documents", files=[("files", ("data-retention-policy.pdf", sample("data-retention-policy.pdf")))])
        assert again.json()["results"][0]["outcome"] == "duplicate"

        a = client.post("/api/ask", json={"question": "How long are backups kept?"}).json()
        assert a["supported"] and a["answer"] == "Backups are retained for 35 days."
        assert a["passages"][0]["location"] == "Page 1 · §2.3"

        assert client.post("/api/ask", json={"question": ""}).status_code == 422
        assert client.get("/api/health").json()["jobs"] == {"done": 1}
        assert client.get("/").status_code == 200

        assert client.delete("/api/documents/data-retention-policy.pdf").status_code == 200
        assert client.get("/api/documents").json()["documents"] == []
        assert client.delete("/api/documents/data-retention-policy.pdf").status_code == 404


def test_optional_basic_login(settings, monkeypatch):
    monkeypatch.setenv("DOCQA_BASIC_AUTH", "team:secret")
    with TestClient(app) as client:
        assert client.get("/api/documents").status_code == 401
        assert client.get("/api/documents", auth=("team", "secret")).status_code == 200
        assert client.get("/api/health").status_code == 200
