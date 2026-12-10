import os
import time

import pytest

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["APP_PASSWORD"] = "geheim"
os.environ["ANTHROPIC_API_KEY"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

from rezeptsammler import db, extractor, fetcher, main  # noqa: E402

# Eine gemeinsame In-Memory-Datenbank für alle Threads
db.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
db.SessionLocal.configure(bind=db.engine)


@pytest.fixture()
def client(monkeypatch):
    db.Base.metadata.drop_all(db.engine)
    calls = {}

    def fake_fetch(url, client=None):
        if "kaputt" in url:
            raise fetcher.FetchError("Instagram hat die Bildunterschrift nicht herausgegeben.")
        return fetcher.SourceContent(
            url=url, is_instagram=True, source_name="@koch.mit.anna",
            text="Zitronenpasta\n200 g Spaghetti", image=b"\xff\xd8jpeg", image_type="image/jpeg",
        )

    def fake_extract(src, categories, extra_text="", **_):
        calls["categories"] = categories
        calls["extra_text"] = extra_text
        return extractor.ExtractedRecipe(
            title="Zitronenpasta", ingredients=["200 g Spaghetti", "1 Zitrone"],
            steps=["Pasta kochen.", "Mischen."], total_time="20 Min.", categories=["Hauptgerichte"],
        )

    monkeypatch.setattr(fetcher, "fetch_source", fake_fetch)
    monkeypatch.setattr(extractor, "extract_recipe", fake_extract)
    with TestClient(main.app) as c:
        c.calls = calls
        yield c


def wait_ready(c, rid):
    for _ in range(50):
        r = c.get(f"/api/recipes/{rid}").json()
        if r["status"] != "pending":
            return r
        time.sleep(0.05)
    raise AssertionError("Rezept wurde nicht fertig")


def login(c):
    assert c.post("/api/login", json={"password": "geheim"}).status_code == 200


def test_requires_login(client):
    assert client.get("/api/recipes").status_code == 401
    assert client.post("/api/login", json={"password": "falsch"}).status_code == 401
    assert client.get("/api/me").json() == {"auth_required": True, "logged_in": False}


def test_shortcut_import_with_bearer_token(client):
    headers = {"Authorization": f"Bearer {main.api_token()}"}
    shared = "https://www.instagram.com/reel/C1a2B3c4D5e/?igsh=xyz"
    res = client.post("/api/import", json={"text": shared}, headers=headers)
    assert res.status_code == 202
    login(client)
    recipe = wait_ready(client, res.json()["id"])
    assert recipe["status"] == "ready"
    assert recipe["title"] == "Zitronenpasta"
    assert recipe["source_url"] == "https://www.instagram.com/reel/C1a2B3c4D5e/"
    assert recipe["source_name"] == "@koch.mit.anna"
    assert recipe["raw_text"].startswith("Zitronenpasta")
    assert [c["name"] for c in recipe["categories"]] == ["Hauptgerichte"]
    assert recipe["has_image"]
    img = client.get(f"/api/recipes/{recipe['id']}/image")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    assert "Hauptgerichte" in client.calls["categories"]


def test_failed_fetch_then_paste_text(client):
    login(client)
    rid = client.post("/api/import", json={"url": "https://www.instagram.com/p/kaputt/"}).json()["id"]
    recipe = wait_ready(client, rid)
    assert recipe["status"] == "error"
    assert "Bildunterschrift" in recipe["error"]

    assert client.post(f"/api/recipes/{rid}/reimport", json={"text": "Zitronenpasta …"}).status_code == 202
    recipe = wait_ready(client, rid)
    assert recipe["status"] == "ready"
    assert client.calls["extra_text"] == "Zitronenpasta …"
    assert recipe["raw_text"] == "Zitronenpasta …"


def test_chosen_categories_are_kept(client):
    login(client)
    cats = {c["name"]: c["id"] for c in client.get("/api/categories").json()}
    rid = client.post("/api/import", json={"url": "https://www.instagram.com/p/ABC/", "category_ids": [cats["Backen"]]}).json()["id"]
    recipe = wait_ready(client, rid)
    assert [c["name"] for c in recipe["categories"]] == ["Backen"]


def test_categories_crud_and_filter(client):
    login(client)
    pasta = client.post("/api/categories", json={"name": "Pasta"}).json()
    assert client.post("/api/categories", json={"name": "pasta"}).status_code == 409
    rid = client.post("/api/recipes", json={"title": "Carbonara", "ingredients": ["Spaghetti", " "], "category_ids": [pasta["id"]]}).json()["id"]
    client.post("/api/recipes", json={"title": "Porridge"})

    listed = client.get(f"/api/recipes?category={pasta['id']}").json()
    assert [r["title"] for r in listed] == ["Carbonara"]
    assert [r["title"] for r in client.get("/api/recipes?q=spaghetti").json()] == ["Carbonara"]
    assert client.get(f"/api/recipes/{rid}").json()["ingredients"] == ["Spaghetti"]

    client.put(f"/api/categories/{pasta['id']}", json={"name": "Nudeln"})
    counts = {c["name"]: c["count"] for c in client.get("/api/categories").json()}
    assert counts["Nudeln"] == 1

    client.put(f"/api/recipes/{rid}", json={"favorite": True})
    assert [r["title"] for r in client.get("/api/recipes?favorites=true").json()] == ["Carbonara"]

    client.delete(f"/api/categories/{pasta['id']}")
    assert client.get(f"/api/recipes/{rid}").json()["categories"] == []


def test_import_needs_input(client):
    login(client)
    assert client.post("/api/import", json={}).status_code == 400


def test_settings_show_shortcut_data(client):
    login(client)
    s = client.get("/api/settings").json()
    assert s["token"] == main.api_token()
    assert s["import_url"].endswith("/api/import")


def test_pages_served(client):
    assert "Rezepte" in client.get("/").text
    assert client.get("/teilen?url=x").status_code == 200
    assert client.get("/manifest.webmanifest").json()["share_target"]["action"] == "/teilen"
