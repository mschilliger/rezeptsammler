"""Einkaufszettel aus mehreren Rezepten: Mengen umrechnen, zusammenfassen und nach Abteilungen sortieren."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import extractor
from .scaling import scale_lines

SECTIONS = [
    "Gemüse & Früchte",
    "Kräuter",
    "Brot & Backwaren",
    "Milchprodukte & Eier",
    "Fleisch & Fisch",
    "Teigwaren, Reis & Getreide",
    "Konserven & Gläser",
    "Backzutaten",
    "Gewürze, Öle & Saucen",
    "Nüsse & Trockenfrüchte",
    "Tiefkühl",
    "Getränke",
    "Sonstiges",
]

SHOPPING_SCHEMA = {
    "type": "object",
    "properties": {
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "enum": SECTIONS},
                    "items": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "items"],
                "additionalProperties": False,
            },
        },
        "pantry": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Vorratszutaten mit Gesamtmenge, z. B. «Mehl: 650 g» oder «Salz» ohne Menge.",
        },
    },
    "required": ["sections", "pantry"],
    "additionalProperties": False,
}

SYSTEM = (
    "Du erstellst aus den Zutaten mehrerer Rezepte einen Einkaufszettel für einen Schweizer Haushalt.\n"
    "- Die Mengen sind schon auf die gewünschte Personenzahl umgerechnet. Übernimm sie, rechne nichts neu.\n"
    "- Fasse gleiche Zutaten zusammen und addiere die Mengen, z. B. «1 Zwiebel» und «2 rote Zwiebeln» bleiben getrennt, "
    "aber «1 Zwiebel» und «2 Zwiebeln» werden «3 Zwiebeln». Lassen sich Einheiten nicht umrechnen, schreib sie zusammen: "
    "«Butter: 50 g + 1 EL».\n"
    "- Runde auf einkaufbare Mengen («1,3 Zitronen» → «2 Zitronen», «0,6 Dosen» → «1 Dose») und schreib korrekte Mehrzahl.\n"
    "- Schreib jede Zeile kurz: Menge, dann Zutat, ohne Zubereitungshinweise wie «fein gehackt».\n"
    "- Lass Wasser weg.\n"
    "- Vorrat: Zutaten aus der Vorratsliste kommen NICHT auf den Zettel, sondern in «pantry», mit der Gesamtmenge "
    "(«Mehl: 650 g»). Zum Vorrat zählt nur die gewöhnliche Variante: Bei «Mehl» nur Weissmehl, Haushaltmehl oder Mehl "
    "ohne Zusatz; Dinkel-, Vollkorn-, Mandel-, Kichererbsen-, Reis- oder Maismehl gehören auf den Zettel. Bei «Zucker» nur "
    "normaler Zucker; Puderzucker, Rohrzucker, Vanillezucker gehören auf den Zettel. Bei «Olivenöl» zählt jedes Olivenöl, "
    "andere Öle nicht. Zutaten wie «Salz und Pfeffer» teilst du auf.\n"
    "- Ordne jede Zutat genau einer Abteilung zu und lass leere Abteilungen weg."
)


@dataclass
class ShoppingRecipe:
    title: str
    label: str  # z. B. «4 P.» oder «×1,5»
    lines: list[str]  # bereits umgerechnet


@dataclass
class ShoppingList:
    sections: list[dict] = field(default_factory=list)
    pantry: list[str] = field(default_factory=list)


def prepare(title: str, ingredients: list[str], factor: float, label: str) -> ShoppingRecipe:
    lines = [ln for ln in scale_lines(ingredients or [], factor) if not ln.startswith("# ")]
    return ShoppingRecipe(title=title, label=label, lines=lines)


def build(recipes: list[ShoppingRecipe], pantry: list[str], client=None) -> ShoppingList:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or client is not None:
        text = "Vorrat (immer zu Hause): " + (", ".join(pantry) if pantry else "(nichts)") + "\n\n"
        for r in recipes:
            text += f"Rezept: {r.title} ({r.label})\n" + "\n".join(f"- {ln}" for ln in r.lines) + "\n\n"
        data = extractor.call_claude(system=SYSTEM, content=text, schema=SHOPPING_SCHEMA, effort="low", client=client)
        order = {name: i for i, name in enumerate(SECTIONS)}
        sections = sorted(
            ({"name": s["name"], "items": [i.strip() for i in s["items"] if i.strip()]} for s in data["sections"]),
            key=lambda s: order.get(s["name"], len(SECTIONS)),
        )
        return ShoppingList(sections=[s for s in sections if s["items"]], pantry=[p.strip() for p in data["pantry"] if p.strip()])
    return simple_list(recipes, pantry)


def simple_list(recipes: list[ShoppingRecipe], pantry: list[str]) -> ShoppingList:
    """Notlösung ohne Claude: Zeilen pro Rezept, Vorratszutaten nach Namen erkennen."""
    pantry_lower = [p.lower() for p in pantry]
    result = ShoppingList()
    for r in recipes:
        items = []
        for line in r.lines:
            words = {w.strip(",.()").lower() for w in line.split()}
            if any(p in words for p in pantry_lower):
                result.pantry.append(line)
            else:
                items.append(line)
        if items:
            result.sections.append({"name": r.title, "items": items})
    return result

