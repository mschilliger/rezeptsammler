"""Zutaten und Zubereitungsschritte mit Claude aus Bildunterschriften und Webseiten auslesen."""
from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass, field

import anthropic

from .db import DIETS
from .fetcher import SourceContent

MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
SUPPORTED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


class ExtractionError(Exception):
    """Das Rezept konnte nicht ausgelesen werden. Die Meldung ist für Nutzer:innen gedacht."""


@dataclass
class ExtractedRecipe:
    title: str
    description: str = ""
    servings: str = ""
    total_time: str = ""
    ingredients: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    notes: str = ""
    categories: list[str] = field(default_factory=list)
    diet: str = ""
    servings_count: int | None = None
    servings_estimated: bool = False


RECIPE_SCHEMA = {
    "type": "object",
    "properties": {
        "is_recipe": {
            "type": "boolean",
            "description": "false, wenn der Inhalt kein Rezept enthält (z. B. nur Werbung oder ein Link ohne Rezept).",
        },
        "title": {"type": "string"},
        "description": {"type": "string", "description": "Ein bis zwei Sätze, worum es geht. Leer, wenn nichts Sinnvolles."},
        "servings": {"type": "string", "description": "z. B. «4 Portionen» oder «1 Blech». Leer, wenn unbekannt."},
        "total_time": {"type": "string", "description": "z. B. «30 Min.» oder «1 Std. 15 Min.». Leer, wenn unbekannt."},
        "ingredient_groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Zwischentitel wie «Für die Sauce»; leer, wenn es nur eine Gruppe gibt."},
                    "items": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "items"],
                "additionalProperties": False,
            },
        },
        "steps": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "string", "description": "Tipps, Varianten, Aufbewahrung. Leer, wenn nichts."},
        "categories": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Passende Kategorien, nur aus der vorgegebenen Liste.",
        },
        "diet": {
            "type": "string",
            "enum": ["vegan", "vegetarisch", "fisch", "fleisch"],
            "description": "vegan = keine tierischen Produkte; vegetarisch = ohne Fleisch und Fisch (Milch, Eier, Honig erlaubt); "
            "fisch = mit Fisch oder Meeresfrüchten, ohne Fleisch; fleisch = mit Fleisch, Geflügel, Speck, Wurst, Gelatine "
            "oder Fleischbrühe. Hinweise wie «optional Speck» zählen mit.",
        },
        "servings_count": {
            "type": "integer",
            "description": "Für wie viele Personen das Rezept mit den angegebenen Mengen reicht. Steht es nicht im Rezept, "
            "schätze es anhand der Mengen (z. B. 500 g Pasta als Hauptgericht ≈ 4). 0, wenn das Rezept nicht nach Personen "
            "gerechnet wird (Kuchen, Brot, Blech, Glas Sauce, Guetzli).",
        },
        "servings_estimated": {"type": "boolean", "description": "true, wenn servings_count geschätzt ist."},
    },
    "required": [
        "is_recipe", "title", "description", "servings", "total_time",
        "ingredient_groups", "steps", "notes", "categories", "diet", "servings_count", "servings_estimated",
    ],
    "additionalProperties": False,
}


def _system_prompt(language: str) -> str:
    if language.strip().lower() in ("", "original"):
        lang_rule = "Behalte die Sprache des Originals bei."
    else:
        lang_rule = (
            f"Schreibe das Rezept auf {language}. Übersetze, wenn das Original in einer anderen Sprache ist, "
            "und rechne amerikanische Masse (cups, oz, °F) zusätzlich in metrische Einheiten um, z. B. «1 cup (240 ml) Milch»."
        )
    return (
        "Du liest Kochrezepte aus Instagram-Bildunterschriften, Webseiten und Bildern aus und gibst sie sauber strukturiert zurück.\n"
        "- Übernimm Mengen und Zutaten genau so, wie sie im Original stehen; erfinde nichts dazu.\n"
        "- Steht das Rezept nur im Bild (z. B. auf der ersten Folie eines Karussells), lies es aus dem Bild.\n"
        "- Lass Hashtags, Emojis als Aufzählungszeichen, Werbung und Aufrufe wie «Folge mir für mehr» weg.\n"
        "- Jede Zutat ist ein eigener Eintrag mit der Menge vorne und in Ziffern, z. B. «200 g Spaghetti», «1 Zwiebel», «½ Zitrone» "
        "(nicht «eine Zwiebel»). Jeder Schritt ist ein eigener, vollständiger Satz oder Absatz ohne Nummer am Anfang.\n"
        "- Fehlen Schritte im Original, leite keine eigenen ab, sondern lass die Liste leer und erwähne es in den Notizen.\n"
        f"- {lang_rule}"
    )


def _user_content(src: SourceContent, extra_text: str, categories: list[str]) -> list[dict]:
    parts = [f"Quelle: {src.url or 'eingefügter Text'}"]
    if src.source_name:
        parts.append(f"Von: {src.source_name}")
    if src.title:
        parts.append(f"Seitentitel: {src.title}")
    if src.recipe_jsonld:
        parts.append("Strukturierte Rezeptdaten der Seite (schema.org):\n" + json.dumps(src.recipe_jsonld, ensure_ascii=False)[:50_000])
    if src.text:
        label = "Bildunterschrift" if src.is_instagram else "Text"
        parts.append(f"{label}:\n{src.text}")
    if extra_text:
        parts.append(f"Von der Nutzerin / dem Nutzer eingefügter Text:\n{extra_text}")
    parts.append("Verfügbare Kategorien: " + (", ".join(categories) if categories else "(keine)"))

    content: list[dict] = []
    if src.image and src.image_type in SUPPORTED_IMAGE_TYPES:
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": src.image_type, "data": base64.standard_b64encode(src.image).decode()},
        })
    content.append({"type": "text", "text": "\n\n".join(parts)})
    return content


def _strip_number(step: str) -> str:
    return re.sub(r"^\s*(?:\d+[.)]|Schritt\s+\d+:?)\s*", "", step).strip()


def to_ingredient_lines(groups: list[dict]) -> list[str]:
    lines: list[str] = []
    for g in groups:
        name = (g.get("name") or "").strip().rstrip(":")
        if name and len(groups) > 1:
            lines.append(f"# {name}")
        lines.extend(i.strip() for i in g.get("items", []) if i.strip())
    return lines


def call_claude(
    system: str,
    content: list[dict] | str,
    schema: dict,
    effort: str = "medium",
    client: anthropic.Anthropic | None = None,
) -> dict:
    """Claude mit vorgegebenem JSON-Schema aufrufen und die Antwort als dict zurückgeben."""
    client = client or anthropic.Anthropic()
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            # Lehnt ein Sicherheitsfilter fälschlich ab, übernimmt automatisch ein Ersatzmodell.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.AuthenticationError as e:
        raise ExtractionError("Der Anthropic-API-Key fehlt oder ist ungültig (ANTHROPIC_API_KEY).") from e
    except anthropic.RateLimitError as e:
        raise ExtractionError("Claude ist gerade ausgelastet. Bitte später nochmals versuchen.") from e
    except anthropic.APIStatusError as e:
        raise ExtractionError(f"Claude hat mit Fehler {e.status_code} geantwortet. Bitte später nochmals versuchen.") from e
    except anthropic.APIConnectionError as e:
        raise ExtractionError("Claude war nicht erreichbar. Bitte später nochmals versuchen.") from e

    if response.stop_reason == "refusal":
        raise ExtractionError("Claude hat diese Anfrage abgelehnt.")
    if response.stop_reason == "max_tokens":
        raise ExtractionError("Der Inhalt war zu lang für Claude.")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise ExtractionError("Claude hat eine unlesbare Antwort geliefert. Bitte nochmals versuchen.") from e


def extract_recipe(
    src: SourceContent,
    categories: list[str],
    extra_text: str = "",
    language: str | None = None,
    client: anthropic.Anthropic | None = None,
) -> ExtractedRecipe:
    language = language if language is not None else os.environ.get("REZEPT_SPRACHE", "Deutsch")
    if not (src.text or src.recipe_jsonld or src.image or extra_text):
        raise ExtractionError("Es gibt keinen Text, aus dem ein Rezept gelesen werden könnte.")

    data = call_claude(
        system=_system_prompt(language),
        content=_user_content(src, extra_text, categories),
        schema=RECIPE_SCHEMA,
        client=client,
    )

    if not data.get("is_recipe"):
        raise ExtractionError("In diesem Beitrag wurde kein Rezept gefunden. Du kannst es von Hand ergänzen.")

    allowed = {c.lower(): c for c in categories}
    return ExtractedRecipe(
        title=data["title"].strip() or src.title or "Rezept",
        description=data["description"].strip(),
        servings=data["servings"].strip(),
        total_time=data["total_time"].strip(),
        ingredients=to_ingredient_lines(data["ingredient_groups"]),
        steps=[s for s in (_strip_number(x) for x in data["steps"]) if s],
        notes=data["notes"].strip(),
        categories=[allowed[c.lower()] for c in data["categories"] if c.lower() in allowed],
        diet=data["diet"] if data["diet"] in DIETS else "",
        servings_count=data["servings_count"] if data["servings_count"] > 0 else None,
        servings_estimated=bool(data["servings_estimated"]) and data["servings_count"] > 0,
    )


# --------------------------------------------------------------------------------------------
# Bestehende Rezepte einordnen: Ernährung und Personenzahl nachtragen
# --------------------------------------------------------------------------------------------
CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {k: RECIPE_SCHEMA["properties"][k] for k in ("diet", "servings_count", "servings_estimated")},
    "required": ["diet", "servings_count", "servings_estimated"],
    "additionalProperties": False,
}


@dataclass
class Classification:
    diet: str
    servings_count: int | None
    servings_estimated: bool


def classify_recipe(
    title: str, servings: str, ingredients: list[str], client: anthropic.Anthropic | None = None
) -> Classification:
    """Ernährungsform und Personenzahl eines gespeicherten Rezepts bestimmen."""
    text = (
        f"Rezept: {title}\n"
        f"Angabe zur Menge im Rezept: {servings or '(keine)'}\n"
        "Zutaten:\n" + "\n".join(ingredients or ["(keine)"])
    )
    data = call_claude(
        system="Du ordnest Kochrezepte ein: Ernährungsform und für wie viele Personen die Mengen reichen.",
        content=text,
        schema=CLASSIFY_SCHEMA,
        effort="low",
        client=client,
    )
    count = data["servings_count"] if data["servings_count"] > 0 else None
    return Classification(
        diet=data["diet"] if data["diet"] in DIETS else "",
        servings_count=count,
        servings_estimated=bool(data["servings_estimated"]) and count is not None,
    )


# --------------------------------------------------------------------------------------------
# Ohne Claude: schema.org-Daten direkt übernehmen (Notlösung, wenn kein API-Key gesetzt ist)
# --------------------------------------------------------------------------------------------
def _iso_duration(value) -> str:
    if not isinstance(value, str):
        return ""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?", value.strip())
    if not m:
        return ""
    days, hours, mins = (int(x or 0) for x in m.groups())
    hours += days * 24
    out = []
    if hours:
        out.append(f"{hours} Std.")
    if mins:
        out.append(f"{mins} Min.")
    return " ".join(out)


def _instructions(value) -> list[str]:
    if isinstance(value, str):
        return [ln.strip() for ln in re.split(r"\n+", value) if ln.strip()]
    steps: list[str] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                steps.append(item.strip())
            elif isinstance(item, dict):
                if "itemListElement" in item:
                    steps.extend(_instructions(item["itemListElement"]))
                elif item.get("text"):
                    steps.append(str(item["text"]).strip())
    return [s for s in steps if s]


def _clean_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()


def recipe_from_jsonld(data: dict) -> ExtractedRecipe:
    yield_ = data.get("recipeYield")
    if isinstance(yield_, list):
        yield_ = next((y for y in yield_ if isinstance(y, str) and not y.isdigit()), yield_[0] if yield_ else "")
    return ExtractedRecipe(
        title=_clean_html(str(data.get("name") or "Rezept")),
        description=_clean_html(str(data.get("description") or "")),
        servings=str(yield_ or ""),
        total_time=_iso_duration(data.get("totalTime")) or _iso_duration(data.get("cookTime")),
        ingredients=[_clean_html(str(i)) for i in data.get("recipeIngredient") or [] if str(i).strip()],
        steps=[_clean_html(s) for s in _instructions(data.get("recipeInstructions"))],
    )
