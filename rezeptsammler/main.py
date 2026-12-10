"""Web-App und API des Rezeptsammlers."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from . import extractor, fetcher
from .db import Category, Recipe, SessionLocal, init_db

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
            if not keep_categories and result.categories:
                recipe.categories = list(s.scalars(select(Category).where(Category.name.in_(result.categories))))
        s.commit()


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
    for rid in pending:
        queue(rid)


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


class ReimportIn(BaseModel):
    text: str = ""


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


def _category_json(c: Category) -> dict:
    return {"id": c.id, "name": c.name}


def _recipe_summary(r: Recipe, has_image: bool) -> dict:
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
    }


def _recipe_full(r: Recipe, has_image: bool) -> dict:
    return {
        **_recipe_summary(r, has_image),
        "error": r.error,
        "description": r.description,
        "servings": r.servings,
        "ingredients": r.ingredients or [],
        "steps": r.steps or [],
        "notes": r.notes,
        "source_url": r.source_url,
        "raw_text": r.raw_text,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def _has_image_ids(s: Session, ids: list[int]) -> set[int]:
    if not ids:
        return set()
    return set(s.scalars(select(Recipe.id).where(Recipe.id.in_(ids), Recipe.image.is_not(None))))


def _get_recipe(s: Session, recipe_id: int) -> Recipe:
    recipe = s.get(Recipe, recipe_id, options=[selectinload(Recipe.categories)])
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
def list_recipes(q: str = "", category: int | None = None, favorites: bool = False, s: Session = Depends(get_db)):
    stmt = select(Recipe).options(selectinload(Recipe.categories)).order_by(Recipe.created_at.desc(), Recipe.id.desc())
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
    return _recipe_full(recipe, False)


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
