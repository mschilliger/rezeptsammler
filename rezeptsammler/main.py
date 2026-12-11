"""Web-App und API des Rezeptsammlers."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import random
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from . import extractor, fetcher, shopping
from .db import (
    DIETS,
    PLAN_READY,
    PLAN_SHOPPING,
    VEGGIE_DIETS,
    Category,
    CookLog,
    Recipe,
    SessionLocal,
    get_settings,
    init_db,
    save_settings,
)
from .scaling import recipe_factor, scale_lines

log = logging.getLogger("rezeptsammler")
logging.basicConfig(level=logging.INFO)

STATIC = Path(__file__).parent / "static"
COOKIE = "rs_token"
executor = ThreadPoolExecutor(max_workers=2)


@asynccontextmanager
async def lifespan(_: FastAPI):
    _startup()
    yield


app = FastAPI(title="Rezeptsammler", docs_url=None, redoc_url=None, lifespan=lifespan)


# --------------------------------------------------------------------------------------------
# Anmeldung: ein Passwort (APP_PASSWORD) für die Web-App, ein daraus abgeleiteter Schlüssel
# für den iPhone-Kurzbefehl. Ohne APP_PASSWORD ist die App offen (nur für den Betrieb zu Hause).
# --------------------------------------------------------------------------------------------
def _password() -> str:
    return os.environ.get("APP_PASSWORD", "")


def api_token() -> str:
    return hmac.new(_password().encode(), b"rezeptsammler-api-token", hashlib.sha256).hexdigest()


def _is_authorized(request: Request) -> bool:
    if not _password():
        return True
    expected = api_token()
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer ") and hmac.compare_digest(header[7:].strip(), expected):
        return True
    cookie = request.cookies.get(COOKIE, "")
    return bool(cookie) and hmac.compare_digest(cookie, expected)


def require_auth(request: Request) -> None:
    if not _is_authorized(request):
        raise HTTPException(401, "Bitte zuerst anmelden.")


def get_db():
    with SessionLocal() as s:
        yield s


# --------------------------------------------------------------------------------------------
# Hintergrund-Verarbeitung
# --------------------------------------------------------------------------------------------
def process_recipe(recipe_id: int, extra_text: str = "") -> None:
    """Link abrufen, Rezept mit Claude auslesen und speichern. Läuft in einem Hintergrund-Thread."""
    with SessionLocal() as s:
        recipe = s.get(Recipe, recipe_id)
        if recipe is None:
            return
        url, raw_text = recipe.source_url, recipe.raw_text
        keep_categories = bool(recipe.categories)
        all_categories = [c.name for c in s.scalars(select(Category).order_by(Category.name))]

    src = fetcher.SourceContent(url=url)
    fetch_error = ""
    if url:
        try:
            src = fetcher.fetch_source(url)
        except fetcher.FetchError as e:
            fetch_error = str(e)
        except Exception:  # noqa: BLE001 – unerwartete Fehler sollen den Thread nicht still beenden
            log.exception("Abrufen von %s fehlgeschlagen", url)
            fetch_error = "Der Link konnte nicht abgerufen werden."
    if fetch_error and not extra_text:
        _fail(recipe_id, fetch_error)
        return

    # Gespeichert wird der Text, aus dem gelesen wurde: eingefügter Text oder die Instagram-Bildunterschrift.
    raw_text = extra_text or (src.text if src.is_instagram else raw_text)

    result: extractor.ExtractedRecipe | None = None
    error = ""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        try:
            result = extractor.extract_recipe(src, all_categories, extra_text=extra_text)
        except extractor.ExtractionError as e:
            error = str(e)
        except Exception:  # noqa: BLE001
            log.exception("Auslesen von Rezept %s fehlgeschlagen", recipe_id)
            error = "Beim Auslesen ist ein unerwarteter Fehler passiert."
    else:
        error = "Kein Anthropic-API-Key eingerichtet (ANTHROPIC_API_KEY)."
    if result is None and src.recipe_jsonld:
        result = extractor.recipe_from_jsonld(src.recipe_jsonld)  # Notlösung ohne Claude
        error = ""

    with SessionLocal() as s:
        recipe = s.get(Recipe, recipe_id)
        if recipe is None:
            return
        recipe.raw_text = raw_text
        if src.source_name:
            recipe.source_name = src.source_name
        if src.image:
            recipe.image, recipe.image_type = src.image, src.image_type
        if result is None:
            recipe.status, recipe.error = "error", error
            if not recipe.title:
                recipe.title = src.title or src.source_name or "Unbenanntes Rezept"
        else:
            recipe.status, recipe.error = "ready", None
            recipe.title = result.title
            recipe.description = result.description
            recipe.servings = result.servings
            recipe.total_time = result.total_time
            recipe.ingredients = result.ingredients
            recipe.steps = result.steps
            recipe.notes = result.notes
            if result.diet:
                recipe.diet = result.diet
                recipe.servings_count = result.servings_count
                recipe.servings_estimated = result.servings_estimated
            if not keep_categories and result.categories:
                recipe.categories = list(s.scalars(select(Category).where(Category.name.in_(result.categories))))
        s.commit()
        needs_classification = result is not None and not recipe.diet
    if needs_classification:
        classify(recipe_id)


def _claude_configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def classify(recipe_id: int) -> None:
    """Ernährung und Personenzahl eines Rezepts nachtragen, falls noch nicht bestimmt."""
    if not _claude_configured():
        return
    with SessionLocal() as s:
        recipe = s.get(Recipe, recipe_id)
        if recipe is None or recipe.diet or recipe.status != "ready":
            return
        title, servings, ingredients = recipe.title, recipe.servings, list(recipe.ingredients or [])
    try:
        c = extractor.classify_recipe(title, servings, ingredients)
    except extractor.ExtractionError as e:  # beim nächsten Start wird es erneut versucht
        log.warning("Einordnen von Rezept %s fehlgeschlagen: %s", recipe_id, e)
        return
    except Exception:  # noqa: BLE001
        log.exception("Einordnen von Rezept %s fehlgeschlagen", recipe_id)
        return
    with SessionLocal() as s:
        recipe = s.get(Recipe, recipe_id)
        if recipe is None or recipe.diet:
            return
        recipe.diet = c.diet
        if recipe.servings_count is None and c.servings_count:
            recipe.servings_count = c.servings_count
            recipe.servings_estimated = c.servings_estimated
        s.commit()


def queue_classify(recipe_id: int) -> None:
    executor.submit(classify, recipe_id)


def _fail(recipe_id: int, message: str) -> None:
    with SessionLocal() as s:
        recipe = s.get(Recipe, recipe_id)
        if recipe:
            recipe.status, recipe.error = "error", message
            if not recipe.title:
                recipe.title = "Rezept konnte nicht geladen werden"
            s.commit()


def queue(recipe_id: int, extra_text: str = "") -> None:
    def run():
        try:
            process_recipe(recipe_id, extra_text)
        except Exception:  # noqa: BLE001
            log.exception("Verarbeitung von Rezept %s abgebrochen", recipe_id)
            _fail(recipe_id, "Beim Verarbeiten ist ein unerwarteter Fehler passiert.")

    executor.submit(run)


def _startup() -> None:
    init_db()
    if not _password():
        log.warning("APP_PASSWORD ist nicht gesetzt: Die App ist ohne Anmeldung erreichbar.")
    # Nach einem Neustart unterbrochene Aufträge wieder aufnehmen.
    with SessionLocal() as s:
        pending = list(s.scalars(select(Recipe.id).where(Recipe.status == "pending")))
        unclassified = list(s.scalars(select(Recipe.id).where(Recipe.status == "ready", Recipe.diet == "")))
    for rid in pending:
        queue(rid)
    # Rezepte aus der Zeit vor dem Vegi-Merkmal einmalig einordnen.
    for rid in unclassified:
        queue_classify(rid)


# --------------------------------------------------------------------------------------------
# Datenformate
# --------------------------------------------------------------------------------------------
class LoginIn(BaseModel):
    password: str


class ImportIn(BaseModel):
    url: str = ""
    text: str = ""
    category_ids: list[int] = Field(default_factory=list)


class RecipeIn(BaseModel):
    title: str | None = None
    description: str | None = None
    servings: str | None = None
    total_time: str | None = None
    ingredients: list[str] | None = None
    steps: list[str] | None = None
    notes: str | None = None
    source_url: str | None = None
    favorite: bool | None = None
    category_ids: list[int] | None = None
    diet: str | None = None
    servings_count: int | None = None


class PlanIn(BaseModel):
    status: str = Field(pattern=f"^({PLAN_SHOPPING}|{PLAN_READY}|)$")
    persons: int | None = Field(default=None, ge=1, le=50)
    factor: float | None = Field(default=None, gt=0, le=20)


class BoughtIn(BaseModel):
    recipe_ids: list[int]


class ShoppingItemIn(BaseModel):
    recipe_id: int
    persons: int | None = Field(default=None, ge=1, le=50)
    factor: float | None = Field(default=None, gt=0, le=20)


class ShoppingIn(BaseModel):
    items: list[ShoppingItemIn] = Field(min_length=1)


class HouseholdIn(BaseModel):
    default_persons: int | None = Field(default=None, ge=1, le=50)
    pantry: list[str] | None = None
    veggie_days: list[int] | None = None


class ReimportIn(BaseModel):
    text: str = ""


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


def _category_json(c: Category) -> dict:
    return {"id": c.id, "name": c.name}


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _last_cooked(r: Recipe) -> datetime | None:
    return _aware(r.cook_logs[-1].cooked_at) if r.cook_logs else None


def _recipe_summary(r: Recipe, has_image: bool) -> dict:
    last = _last_cooked(r)
    return {
        "id": r.id,
        "title": r.title,
        "status": r.status,
        "source_name": r.source_name,
        "total_time": r.total_time,
        "favorite": r.favorite,
        "has_image": has_image,
        "updated": int(r.updated_at.timestamp()) if r.updated_at else 0,
        "categories": [_category_json(c) for c in r.categories],
        "diet": r.diet,
        "servings_count": r.servings_count,
        "plan_status": r.plan_status,
        "plan_persons": r.plan_persons,
        "plan_factor": r.plan_factor,
        "cook_count": len(r.cook_logs),
        "last_cooked": last.isoformat() if last else None,
    }


def _recipe_full(r: Recipe, has_image: bool) -> dict:
    return {
        **_recipe_summary(r, has_image),
        "error": r.error,
        "description": r.description,
        "servings": r.servings,
        "servings_estimated": r.servings_estimated,
        "ingredients": r.ingredients or [],
        "steps": r.steps or [],
        "notes": r.notes,
        "source_url": r.source_url,
        "raw_text": r.raw_text,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def _recipes_query():
    return select(Recipe).options(selectinload(Recipe.categories), selectinload(Recipe.cook_logs))


def _has_image_ids(s: Session, ids: list[int]) -> set[int]:
    if not ids:
        return set()
    return set(s.scalars(select(Recipe.id).where(Recipe.id.in_(ids), Recipe.image.is_not(None))))


def _get_recipe(s: Session, recipe_id: int) -> Recipe:
    recipe = s.get(Recipe, recipe_id, options=[selectinload(Recipe.categories), selectinload(Recipe.cook_logs)])
    if recipe is None:
        raise HTTPException(404, "Rezept nicht gefunden.")
    return recipe


def _categories_by_ids(s: Session, ids: list[int]) -> list[Category]:
    return list(s.scalars(select(Category).where(Category.id.in_(ids)))) if ids else []


# --------------------------------------------------------------------------------------------
# API: Anmeldung und Einstellungen
# --------------------------------------------------------------------------------------------
@app.get("/api/me")
def me(request: Request):
    return {"auth_required": bool(_password()), "logged_in": _is_authorized(request)}


@app.post("/api/login")
def login(body: LoginIn, request: Request, response: Response):
    if not _password() or not hmac.compare_digest(body.password, _password()):
        raise HTTPException(401, "Falsches Passwort.")
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(COOKIE, api_token(), max_age=400 * 24 * 3600, httponly=True, samesite="lax", secure=secure)
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/settings", dependencies=[Depends(require_auth)])
def settings(request: Request):
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", ""))
    return {
        "import_url": f"{proto}://{host}/api/import",
        "token": api_token() if _password() else "",
        "claude_configured": bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")),
        "language": os.environ.get("REZEPT_SPRACHE", "Deutsch"),
    }


# --------------------------------------------------------------------------------------------
# API: Kategorien
# --------------------------------------------------------------------------------------------
@app.get("/api/categories", dependencies=[Depends(require_auth)])
def list_categories(s: Session = Depends(get_db)):
    counts = dict(
        s.execute(
            select(Category.id, func.count(Recipe.id))
            .join(Category.recipes, isouter=True)
            .group_by(Category.id)
        ).all()
    )
    cats = s.scalars(select(Category).order_by(func.lower(Category.name)))
    return [{**_category_json(c), "count": counts.get(c.id, 0)} for c in cats]


@app.post("/api/categories", dependencies=[Depends(require_auth)], status_code=201)
def create_category(body: CategoryIn, s: Session = Depends(get_db)):
    name = body.name.strip()
    if s.scalar(select(Category).where(func.lower(Category.name) == name.lower())):
        raise HTTPException(409, "Diese Kategorie gibt es schon.")
    cat = Category(name=name)
    s.add(cat)
    s.commit()
    return _category_json(cat)


@app.put("/api/categories/{cat_id}", dependencies=[Depends(require_auth)])
def rename_category(cat_id: int, body: CategoryIn, s: Session = Depends(get_db)):
    cat = s.get(Category, cat_id) or _not_found()
    name = body.name.strip()
    clash = s.scalar(select(Category).where(func.lower(Category.name) == name.lower(), Category.id != cat_id))
    if clash:
        raise HTTPException(409, "Diese Kategorie gibt es schon.")
    cat.name = name
    s.commit()
    return _category_json(cat)


@app.delete("/api/categories/{cat_id}", dependencies=[Depends(require_auth)])
def delete_category(cat_id: int, s: Session = Depends(get_db)):
    cat = s.get(Category, cat_id) or _not_found()
    s.delete(cat)
    s.commit()
    return {"ok": True}


def _not_found():
    raise HTTPException(404, "Nicht gefunden.")


# --------------------------------------------------------------------------------------------
# API: Rezepte
# --------------------------------------------------------------------------------------------
@app.get("/api/recipes", dependencies=[Depends(require_auth)])
def list_recipes(
    q: str = "", category: int | None = None, favorites: bool = False, veggie: bool = False, s: Session = Depends(get_db)
):
    stmt = _recipes_query().order_by(Recipe.created_at.desc(), Recipe.id.desc())
    if veggie:
        stmt = stmt.where(Recipe.diet.in_(VEGGIE_DIETS))
    if category is not None:
        stmt = stmt.where(Recipe.categories.any(Category.id == category))
    if favorites:
        stmt = stmt.where(Recipe.favorite.is_(True))
    recipes = list(s.scalars(stmt))
    if q.strip():
        needle = q.strip().lower()
        recipes = [
            r for r in recipes
            if needle in r.title.lower()
            or needle in r.source_name.lower()
            or any(needle in str(i).lower() for i in (r.ingredients or []))
        ]
    with_image = _has_image_ids(s, [r.id for r in recipes])
    return [_recipe_summary(r, r.id in with_image) for r in recipes]


@app.get("/api/recipes/{recipe_id}", dependencies=[Depends(require_auth)])
def get_recipe(recipe_id: int, s: Session = Depends(get_db)):
    r = _get_recipe(s, recipe_id)
    return _recipe_full(r, r.id in _has_image_ids(s, [r.id]))


@app.post("/api/import", dependencies=[Depends(require_auth)], status_code=202)
def import_recipe(body: ImportIn, s: Session = Depends(get_db)):
    """Link oder Text übernehmen. Das Auslesen läuft im Hintergrund; die App zeigt den Fortschritt an."""
    url = (body.url or "").strip()
    text = (body.text or "").strip()
    if url and not url.startswith(("http://", "https://")):
        url = fetcher.find_url(url) or ""
    if not url and text:
        found = fetcher.find_url(text)
        # Besteht der Text praktisch nur aus einem Link (typisch beim Teilen), ist es ein Link-Import.
        if found and len(text.replace(found, "").strip()) < 80:
            url, text = found, ""
    if not url and not text:
        raise HTTPException(400, "Bitte einen Link oder einen Rezepttext angeben.")
    if fetcher.instagram_shortcode(url):
        url = url.split("?")[0]

    recipe = Recipe(
        status="pending",
        title="",
        source_url=url,
        source_name="Instagram" if fetcher.instagram_shortcode(url) else "",
        raw_text=text,
        categories=_categories_by_ids(s, body.category_ids),
    )
    s.add(recipe)
    s.commit()
    queue(recipe.id, text)
    return {"id": recipe.id, "status": recipe.status}


@app.post("/api/recipes", dependencies=[Depends(require_auth)], status_code=201)
def create_recipe(body: RecipeIn, s: Session = Depends(get_db)):
    recipe = Recipe(status="ready", title=(body.title or "").strip() or "Neues Rezept")
    _apply(s, recipe, body)
    s.add(recipe)
    s.commit()
    if not recipe.diet:
        queue_classify(recipe.id)
    return _recipe_full(_get_recipe(s, recipe.id), False)


@app.put("/api/recipes/{recipe_id}", dependencies=[Depends(require_auth)])
def update_recipe(recipe_id: int, body: RecipeIn, s: Session = Depends(get_db)):
    recipe = _get_recipe(s, recipe_id)
    _apply(s, recipe, body)
    if recipe.status == "error" and body.title is not None:
        recipe.status, recipe.error = "ready", None  # von Hand vervollständigt
    s.commit()
    return _recipe_full(recipe, recipe.id in _has_image_ids(s, [recipe.id]))


def _apply(s: Session, recipe: Recipe, body: RecipeIn) -> None:
    data = body.model_dump(exclude_unset=True)
    for key in ("title", "description", "servings", "total_time", "notes", "source_url", "favorite"):
        if key in data and data[key] is not None:
            setattr(recipe, key, data[key].strip() if isinstance(data[key], str) else data[key])
    for key in ("ingredients", "steps"):
        if data.get(key) is not None:
            setattr(recipe, key, [x.strip() for x in data[key] if x.strip()])
    if data.get("category_ids") is not None:
        recipe.categories = _categories_by_ids(s, data["category_ids"])
    if data.get("diet") is not None:
        if data["diet"] not in DIETS and data["diet"] != "":
            raise HTTPException(400, "Unbekannte Ernährungsform.")
        recipe.diet = data["diet"]
    if "servings_count" in data:
        count = data["servings_count"]
        recipe.servings_count = count if count and count > 0 else None
        recipe.servings_estimated = False


@app.get("/api/recipes/{recipe_id}/scaled", dependencies=[Depends(require_auth)])
def scaled_ingredients(recipe_id: int, persons: int | None = None, factor: float | None = None, s: Session = Depends(get_db)):
    r = _get_recipe(s, recipe_id)
    f = recipe_factor(r.servings_count, persons, factor)
    return {"factor": f, "ingredients": scale_lines(r.ingredients or [], f)}


# --------------------------------------------------------------------------------------------
# API: Einkaufsliste und «Gekocht»
# --------------------------------------------------------------------------------------------
@app.put("/api/recipes/{recipe_id}/plan", dependencies=[Depends(require_auth)])
def set_plan(recipe_id: int, body: PlanIn, s: Session = Depends(get_db)):
    r = _get_recipe(s, recipe_id)
    if body.status and not r.plan_status:
        r.plan_added_at = datetime.now(timezone.utc)
        r.plan_persons = get_settings(s)["default_persons"] if r.servings_count else None
        r.plan_factor = 1.0
    r.plan_status = body.status
    if body.persons is not None:
        r.plan_persons = body.persons
    if body.factor is not None:
        r.plan_factor = body.factor
    s.commit()
    return _recipe_full(r, r.id in _has_image_ids(s, [r.id]))


@app.post("/api/plan/bought", dependencies=[Depends(require_auth)])
def mark_bought(body: BoughtIn, s: Session = Depends(get_db)):
    recipes = s.scalars(select(Recipe).where(Recipe.id.in_(body.recipe_ids), Recipe.plan_status == PLAN_SHOPPING))
    count = 0
    for r in recipes:
        r.plan_status = PLAN_READY
        count += 1
    s.commit()
    return {"updated": count}


@app.post("/api/recipes/{recipe_id}/cooked", dependencies=[Depends(require_auth)])
def mark_cooked(recipe_id: int, s: Session = Depends(get_db)):
    r = _get_recipe(s, recipe_id)
    r.cook_logs.append(CookLog(previous_plan_status=r.plan_status))
    r.plan_status = ""
    s.commit()
    return _recipe_full(r, r.id in _has_image_ids(s, [r.id]))


@app.delete("/api/recipes/{recipe_id}/cooked", dependencies=[Depends(require_auth)])
def undo_cooked(recipe_id: int, s: Session = Depends(get_db)):
    """Den letzten «Gekocht»-Eintrag zurücknehmen (z. B. aus Versehen getippt)."""
    r = _get_recipe(s, recipe_id)
    if r.cook_logs:
        last = r.cook_logs.pop()
        if last.previous_plan_status and not r.plan_status:
            r.plan_status = last.previous_plan_status
        s.commit()
    return _recipe_full(r, r.id in _has_image_ids(s, [r.id]))


@app.post("/api/shopping-list", dependencies=[Depends(require_auth)])
def shopping_list(body: ShoppingIn, s: Session = Depends(get_db)):
    """Einkaufszettel: Mengen umrechnen, mit Claude zusammenfassen und nach Abteilungen sortieren."""
    recipes = {r.id: r for r in s.scalars(_recipes_query().where(Recipe.id.in_([i.recipe_id for i in body.items])))}
    prepared, info = [], []
    for item in body.items:
        r = recipes.get(item.recipe_id)
        if r is None:
            continue
        if r.servings_count:
            persons = item.persons or r.plan_persons or get_settings(s)["default_persons"]
            factor, label = persons / r.servings_count, f"{persons} P."
            r.plan_persons = persons
        else:
            factor = item.factor or r.plan_factor or 1.0
            label = "×" + f"{factor:g}".replace(".", ",")
            r.plan_factor = factor
        prepared.append(shopping.prepare(r.title, r.ingredients or [], factor, label))
        info.append({"id": r.id, "title": r.title, "label": label})
    s.commit()
    if not prepared:
        raise HTTPException(400, "Keine gültigen Rezepte ausgewählt.")
    try:
        result = shopping.build(prepared, get_settings(s)["pantry"])
    except extractor.ExtractionError as e:
        raise HTTPException(502, str(e)) from e
    return {"sections": result.sections, "pantry": result.pantry, "recipes": info}


# --------------------------------------------------------------------------------------------
# API: Startseite mit Vorschlägen
# --------------------------------------------------------------------------------------------
@app.get("/api/home", dependencies=[Depends(require_auth)])
def home(weekday: int = 0, seed: int = 0, s: Session = Depends(get_db)):
    """Bereiche der Startseite. weekday kommt vom iPhone (0 = Montag), damit die Zeitzone stimmt."""
    settings = get_settings(s)
    now = datetime.now(timezone.utc)
    recipes = list(s.scalars(_recipes_query().where(Recipe.status == "ready")))
    with_image = _has_image_ids(s, [r.id for r in recipes])
    summary = lambda r: _recipe_summary(r, r.id in with_image)  # noqa: E731

    planned = [r for r in recipes if r.plan_status]
    plan_order = lambda r: _aware(r.plan_added_at) or now  # noqa: E731
    free = [r for r in recipes if not r.plan_status]
    is_new = lambda r: (_aware(r.created_at) or now) >= now - timedelta(days=14)  # noqa: E731

    veggie_day = weekday in settings["veggie_days"]
    pool = [r for r in free if not veggie_day or r.diet in VEGGIE_DIETS]
    rested = [r for r in pool if not r.cook_logs or _last_cooked(r) < now - timedelta(days=14)]
    rng = random.Random(seed)
    today = rng.sample(rested, min(3, len(rested)))
    if len(today) < 3:
        rest = [r for r in pool if r not in today]
        today += rng.sample(rest, min(3 - len(today), len(rest)))

    never = sorted((r for r in free if not r.cook_logs and not is_new(r)), key=lambda r: _aware(r.created_at) or now)
    long_ago = sorted(
        (r for r in free if r.cook_logs and _last_cooked(r) < now - timedelta(days=28)), key=_last_cooked
    )
    new = sorted((r for r in recipes if is_new(r)), key=lambda r: _aware(r.created_at) or now, reverse=True)

    return {
        "veggie_day": veggie_day,
        "shopping": [summary(r) for r in sorted((r for r in planned if r.plan_status == PLAN_SHOPPING), key=plan_order)],
        "ready": [summary(r) for r in sorted((r for r in planned if r.plan_status == PLAN_READY), key=plan_order)],
        "today": [summary(r) for r in today],
        "never_cooked": [summary(r) for r in never[:12]],
        "long_ago": [summary(r) for r in long_ago[:12]],
        "new": [summary(r) for r in new[:12]],
        "total": len(recipes),
    }


# --------------------------------------------------------------------------------------------
# API: Haushalt (Standard-Personenzahl, Vorrat, Vegi-Tage)
# --------------------------------------------------------------------------------------------
@app.get("/api/household", dependencies=[Depends(require_auth)])
def get_household(s: Session = Depends(get_db)):
    return get_settings(s)


@app.put("/api/household", dependencies=[Depends(require_auth)])
def put_household(body: HouseholdIn, s: Session = Depends(get_db)):
    values = body.model_dump(exclude_none=True)
    if "pantry" in values:
        seen, pantry = set(), []
        for item in (p.strip() for p in values["pantry"]):
            if item and item.lower() not in seen:
                seen.add(item.lower())
                pantry.append(item)
        values["pantry"] = pantry
    if "veggie_days" in values:
        values["veggie_days"] = sorted({d for d in values["veggie_days"] if 0 <= d <= 6})
    return save_settings(s, values)


@app.post("/api/recipes/{recipe_id}/reimport", dependencies=[Depends(require_auth)], status_code=202)
def reimport_recipe(recipe_id: int, body: ReimportIn, s: Session = Depends(get_db)):
    recipe = _get_recipe(s, recipe_id)
    if not recipe.source_url and not (body.text or recipe.raw_text):
        raise HTTPException(400, "Es gibt keinen Link und keinen Text zum Auslesen.")
    recipe.status, recipe.error = "pending", None
    s.commit()
    queue(recipe.id, body.text.strip() or (recipe.raw_text if not recipe.source_url else ""))
    return {"id": recipe.id, "status": recipe.status}


@app.delete("/api/recipes/{recipe_id}", dependencies=[Depends(require_auth)])
def delete_recipe(recipe_id: int, s: Session = Depends(get_db)):
    recipe = _get_recipe(s, recipe_id)
    s.delete(recipe)
    s.commit()
    return {"ok": True}


@app.get("/api/recipes/{recipe_id}/image", dependencies=[Depends(require_auth)])
def recipe_image(recipe_id: int, s: Session = Depends(get_db)):
    row = s.execute(select(Recipe.image, Recipe.image_type).where(Recipe.id == recipe_id)).first()
    if not row or not row.image:
        raise HTTPException(404, "Kein Bild.")
    return Response(row.image, media_type=row.image_type or "image/jpeg", headers={"Cache-Control": "private, max-age=604800"})


# --------------------------------------------------------------------------------------------
# Web-App
# --------------------------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/")
@app.get("/teilen")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.exception_handler(HTTPException)
def _http_error(_: Request, exc: HTTPException):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
