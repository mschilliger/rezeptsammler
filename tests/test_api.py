import os
import tempfile
import time

import pytest

# Eine Datenbankdatei mit normalem Verbindungs-Pool, wie im echten Betrieb (mehrere Threads)
_DB_FILE = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_FILE}"
os.environ["APP_PASSWORD"] = "geheim"
os.environ["ANTHROPIC_API_KEY"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from rezeptsammler import db, extractor, fetcher, main  # noqa: E402


@pytest.fixture()
def client(monkeypatch):
    main.executor.shutdown(wait=True)  # Hintergrund-Aufträge des vorherigen Tests abschliessen
    main.executor = main.ThreadPoolExecutor(max_workers=2)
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
            diet="vegetarisch", servings_count=2, servings_estimated=True,
        )

    def fake_classify(title, servings, ingredients, **_):
        meat = any("speck" in i.lower() or "poulet" in i.lower() for i in ingredients)
        return extractor.Classification(diet="fleisch" if meat else "vegetarisch", servings_count=4, servings_estimated=True)

    def fake_claude(system, content, schema, **_):
        calls["shopping_prompt"] = content
        return {
            "sections": [
                {"name": "Milchprodukte & Eier", "items": ["100 g Parmesan"]},
                {"name": "Gemüse & Früchte", "items": ["3 Zwiebeln"]},
            ],
            "pantry": ["Mehl: 650 g"],
        }

    monkeypatch.setattr(fetcher, "fetch_source", fake_fetch)
    monkeypatch.setattr(extractor, "extract_recipe", fake_extract)
    monkeypatch.setattr(extractor, "classify_recipe", fake_classify)
    monkeypatch.setattr(extractor, "call_claude", fake_claude)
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


def wait_for(fn, what):
    for _ in range(60):
        if fn():
            return
        time.sleep(0.05)
    raise AssertionError(what)


def test_import_saves_diet_and_servings(client):
    login(client)
    rid = client.post("/api/import", json={"url": "https://www.instagram.com/p/ABC/"}).json()["id"]
    r = wait_ready(client, rid)
    assert r["diet"] == "vegetarisch" and r["servings_count"] == 2 and r["servings_estimated"]
    scaled = client.get(f"/api/recipes/{rid}/scaled?persons=4").json()
    assert scaled["factor"] == 2 and scaled["ingredients"] == ["400 g Spaghetti", "2 Zitrone"]


def test_manual_recipe_is_classified_in_background(client):
    login(client)
    rid = client.post("/api/recipes", json={"title": "Carbonara", "ingredients": ["100 g Speck"]}).json()["id"]
    wait_for(lambda: client.get(f"/api/recipes/{rid}").json()["diet"] == "fleisch", "nicht eingeordnet")
    r = client.get(f"/api/recipes/{rid}").json()
    assert r["servings_count"] == 4
    # Eigene Angaben haben Vorrang
    r = client.put(f"/api/recipes/{rid}", json={"diet": "fisch", "servings_count": 3}).json()
    assert r["diet"] == "fisch" and r["servings_count"] == 3 and not r["servings_estimated"]
    r = client.put(f"/api/recipes/{rid}", json={"servings_count": 0}).json()
    assert r["servings_count"] is None
    assert client.put(f"/api/recipes/{rid}", json={"diet": "pescetarisch"}).status_code == 400


def test_shopping_flow(client):
    login(client)
    pasta = client.post("/api/recipes", json={"title": "Pasta", "diet": "vegetarisch", "servings_count": 2,
                                              "ingredients": ["# Teig", "200 g Mehl", "1 Zwiebel"]}).json()["id"]
    cake = client.post("/api/recipes", json={"title": "Kuchen", "diet": "vegetarisch",
                                             "ingredients": ["250 g Mehl"]}).json()["id"]

    r = client.put(f"/api/recipes/{pasta}/plan", json={"status": "einkaufen"}).json()
    assert r["plan_status"] == "einkaufen" and r["plan_persons"] == 4  # Standard: 4 Personen
    client.put(f"/api/recipes/{cake}/plan", json={"status": "einkaufen", "factor": 2})
    assert [x["title"] for x in client.get("/api/home").json()["shopping"]] == ["Pasta", "Kuchen"]

    res = client.post("/api/shopping-list", json={"items": [{"recipe_id": pasta, "persons": 6}, {"recipe_id": cake}]})
    assert res.status_code == 200, res.text
    data = res.json()
    assert [sec["name"] for sec in data["sections"]] == ["Gemüse & Früchte", "Milchprodukte & Eier"]
    assert data["pantry"] == ["Mehl: 650 g"]
    assert [x["label"] for x in data["recipes"]] == ["6 P.", "×2"]
    prompt = client.calls["shopping_prompt"]
    assert "600 g Mehl" in prompt and "3 Zwiebel" in prompt and "500 g Mehl" in prompt and "# Teig" not in prompt
    assert "Vorrat (immer zu Hause): Salz, Pfeffer, Olivenöl, Zucker, Mehl" in prompt
    assert client.get(f"/api/recipes/{pasta}").json()["plan_persons"] == 6

    assert client.post("/api/plan/bought", json={"recipe_ids": [pasta, cake]}).json() == {"updated": 2}
    home = client.get("/api/home").json()
    assert home["shopping"] == [] and len(home["ready"]) == 2

    r = client.post(f"/api/recipes/{pasta}/cooked").json()
    assert r["plan_status"] == "" and r["cook_count"] == 1 and r["last_cooked"]
    r = client.delete(f"/api/recipes/{pasta}/cooked").json()
    assert r["plan_status"] == "bereit" and r["cook_count"] == 0


def test_home_suggestions_respect_veggie_days(client):
    login(client)
    veg = [client.post("/api/recipes", json={"title": f"Vegi {i}", "diet": "vegetarisch"}).json()["id"] for i in range(2)]
    client.post("/api/recipes", json={"title": "Vegan", "diet": "vegan"})
    for i in range(3):
        client.post("/api/recipes", json={"title": f"Fleisch {i}", "diet": "fleisch"})
    client.post("/api/recipes", json={"title": "Fisch", "diet": "fisch"})

    for seed in range(5):
        monday = client.get(f"/api/home?weekday=0&seed={seed}").json()
        assert monday["veggie_day"] is True
        assert len(monday["today"]) == 3
        assert all(x["diet"] in ("vegan", "vegetarisch") for x in monday["today"])
    friday = client.get("/api/home?weekday=4").json()
    assert friday["veggie_day"] is False and len(friday["today"]) == 3
    assert len(friday["new"]) == 7 and friday["never_cooked"] == []

    client.post(f"/api/recipes/{veg[0]}/cooked")
    assert veg[0] not in [x["id"] for x in client.get("/api/home").json()["new"] if x["cook_count"] == 0]
    assert len(client.get("/api/recipes?veggie=true").json()) == 3


def test_household_settings(client):
    login(client)
    h = client.get("/api/household").json()
    assert h == {"default_persons": 4, "pantry": ["Salz", "Pfeffer", "Olivenöl", "Zucker", "Mehl"], "veggie_days": [0, 1]}
    h = client.put("/api/household", json={"default_persons": 2, "pantry": ["Salz", " salz ", "", "Reis"], "veggie_days": [1, 0, 9]}).json()
    assert h == {"default_persons": 2, "pantry": ["Salz", "Reis"], "veggie_days": [0, 1]}
