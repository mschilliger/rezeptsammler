"""Zutatenmengen umrechnen, z. B. «200 g Spaghetti» für 2 statt 4 Personen → «100 g Spaghetti».

Umgerechnet wird die Menge am Zeilenanfang (auch Brüche wie «1½» oder Bereiche wie «2–3») sowie Mengen in
Klammern mit Einheit, z. B. «1 cup (240 ml) Milch». Zeilen ohne Menge («Salz», «etwas Pfeffer») bleiben gleich.
"""
from __future__ import annotations

import re

FRACTIONS = {"½": 0.5, "⅓": 1 / 3, "⅔": 2 / 3, "¼": 0.25, "¾": 0.75, "⅛": 0.125, "⅜": 0.375, "⅝": 0.625, "⅞": 0.875}
_FR = "".join(FRACTIONS)

NUM = rf"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:[.,]\d+)?\s?[{_FR}]|\d+(?:[.,]\d+)?|[{_FR}])"
LEADING = re.compile(
    rf"^(?P<prefix>(?:ca\.?|circa|etwa|ungefähr|ungef\.)\s*)?(?P<a>{NUM})(?:\s*(?P<sep>-|–|bis)\s*(?P<b>{NUM}))?(?P<rest>.*)$",
    re.IGNORECASE,
)
UNIT_AFTER = re.compile(r"^\s*([A-Za-zÄÖÜäöü]+\.?)")
IN_PARENS = re.compile(rf"\((?P<prefix>ca\.?\s*)?(?P<n>{NUM})\s*(?P<unit>g|kg|ml|l|dl|cl|oz|lb|EL|TL)\b", re.IGNORECASE)

# Bei diesen Einheiten wird auf «runde» Werte gerundet (z. B. 333 g → 330 g); sonst in Bruchteilen.
GRAMS_ML = {"g", "gr", "gramm", "ml", "milliliter"}
DECIMAL_UNITS = {"kg", "l", "liter", "dl", "cl"}


def parse_number(text: str) -> float:
    text = text.strip()
    m = re.fullmatch(r"(\d+)\s+(\d+)/(\d+)", text)
    if m:
        return int(m.group(1)) + int(m.group(2)) / int(m.group(3))
    m = re.fullmatch(r"(\d+)/(\d+)", text)
    if m:
        return int(m.group(1)) / int(m.group(2))
    m = re.fullmatch(rf"(\d+(?:[.,]\d+)?)?\s?([{_FR}])", text)
    if m:
        return float((m.group(1) or "0").replace(",", ".")) + FRACTIONS[m.group(2)]
    return float(text.replace(",", "."))


def _nice_fraction(value: float) -> str:
    whole = int(value)
    frac = value - whole
    for symbol, amount in (("", 0.0), ("¼", 0.25), ("⅓", 1 / 3), ("½", 0.5), ("⅔", 2 / 3), ("¾", 0.75), ("", 1.0)):
        if abs(frac - amount) < 0.04:
            if amount == 1.0:
                return str(whole + 1)
            if not symbol:
                return str(whole)
            return f"{whole}{symbol}" if whole else symbol
    return f"{value:.1f}".replace(".", ",").rstrip("0").rstrip(",")


def format_number(value: float, unit: str = "") -> str:
    unit = unit.lower().rstrip(".")
    if value <= 0:
        return "0"
    if unit in GRAMS_ML:
        if value < 10:
            step = 0.5
        elif value < 100:
            step = 1
        elif value < 1000:
            step = 5
        else:
            step = 10
        rounded = round(value / step) * step
        return (f"{rounded:.1f}".replace(".", ",").rstrip("0").rstrip(",")) if step < 1 else str(int(rounded))
    if unit in DECIMAL_UNITS:
        if abs(value - round(value)) < 0.05:
            return str(round(value))
        return f"{value:.2f}".replace(".", ",").rstrip("0").rstrip(",")
    return _nice_fraction(value)


def scale_line(line: str, factor: float) -> str:
    """Eine Zutatenzeile mit dem Faktor umrechnen. Zwischentitel («# …») bleiben unverändert."""
    if abs(factor - 1) < 1e-9 or line.startswith("# "):
        return line

    def scale_parens(text: str) -> str:
        def repl(m: re.Match) -> str:
            value = parse_number(m.group("n")) * factor
            return f"({m.group('prefix') or ''}{format_number(value, m.group('unit'))} {m.group('unit')}"
        return IN_PARENS.sub(repl, text)

    m = LEADING.match(line.strip())
    if not m:
        return scale_parens(line)
    rest = m.group("rest")
    unit_m = UNIT_AFTER.match(rest)
    unit = unit_m.group(1) if unit_m else ""
    # «100g» → Einheit direkt am Zahlende
    a = format_number(parse_number(m.group("a")) * factor, unit)
    out = (m.group("prefix") or "") + a
    if m.group("b"):
        sep = " bis " if m.group("sep") == "bis" else "–"
        out += sep + format_number(parse_number(m.group("b")) * factor, unit)
    return out + scale_parens(rest)


def scale_lines(lines: list[str], factor: float) -> list[str]:
    return [scale_line(line, factor) for line in lines]


def recipe_factor(servings_count: int | None, persons: int | None, factor: float | None) -> float:
    """Faktor aus der gewünschten Personenzahl (personenbezogene Rezepte) oder dem direkten Faktor."""
    if servings_count and persons:
        return persons / servings_count
    return factor or 1.0
