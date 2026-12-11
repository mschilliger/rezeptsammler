"""Datenbank: SQLite lokal, Postgres (z. B. Neon) in der Cloud über DATABASE_URL."""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    create_engine,
    false,
    inspect,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker
from sqlalchemy.schema import CreateColumn

log = logging.getLogger("rezeptsammler")


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "sqlite:///rezepte.db")
    # Viele Anbieter geben "postgres://" oder "postgresql://" aus; wir nutzen den psycopg-3-Treiber.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


recipe_categories = Table(
    "recipe_categories",
    Base.metadata,
    Column("recipe_id", ForeignKey("recipes.id", ondelete="CASCADE"), primary_key=True),
    Column("category_id", ForeignKey("categories.id", ondelete="CASCADE"), primary_key=True),
)

DIETS = ("vegan", "vegetarisch", "fisch", "fleisch")
VEGGIE_DIETS = ("vegan", "vegetarisch")
# Stand der Einkaufsliste eines Rezepts: "" = nicht geplant
PLAN_SHOPPING = "einkaufen"
PLAN_READY = "bereit"


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    recipes: Mapped[list["Recipe"]] = relationship(secondary=recipe_categories, back_populates="categories")


class Recipe(Base):
    __tablename__ = "recipes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # pending = wird ausgelesen, ready = fertig, error = Auslesen fehlgeschlagen
    status: Mapped[str] = mapped_column(String(20), default="ready")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    title: Mapped[str] = mapped_column(String(300), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    servings: Mapped[str] = mapped_column(String(100), default="")
    total_time: Mapped[str] = mapped_column(String(100), default="")
    # Eine Zeile pro Zutat; Zeilen, die mit "# " beginnen, sind Zwischentitel (z. B. "# Für die Sauce").
    ingredients: Mapped[list] = mapped_column(JSON, default=list)
    steps: Mapped[list] = mapped_column(JSON, default=list)
    notes: Mapped[str] = mapped_column(Text, default="")

    source_url: Mapped[str] = mapped_column(Text, default="")
    source_name: Mapped[str] = mapped_column(String(200), default="")
    # Ursprünglicher Text (Bildunterschrift / eingefügter Text), damit man später erneut auslesen kann.
    raw_text: Mapped[str] = mapped_column(Text, default="")

    image: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    image_type: Mapped[str] = mapped_column(String(50), default="")

    favorite: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)

    # --- ab Version 2: Ernährung, Personenzahl, Einkaufsliste -------------------------------
    # "" = noch nicht bestimmt, sonst einer der Werte aus DIETS
    diet: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Für wie viele Personen das Originalrezept ist; None, wenn es nicht um Personen geht (z. B. «1 Blech»)
    servings_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    servings_estimated: Mapped[bool] = mapped_column(default=False, server_default=false())
    plan_status: Mapped[str] = mapped_column(String(20), default="", server_default="")
    plan_persons: Mapped[int | None] = mapped_column(Integer, nullable=True)
    plan_factor: Mapped[float] = mapped_column(Float, default=1.0, server_default="1")
    plan_added_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    categories: Mapped[list[Category]] = relationship(
        secondary=recipe_categories, back_populates="recipes", order_by="Category.name"
    )
    cook_logs: Mapped[list["CookLog"]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan", passive_deletes=True, order_by="CookLog.cooked_at"
    )


class CookLog(Base):
    """Ein Eintrag pro «Heute gekocht»."""

    __tablename__ = "cook_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    cooked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Stand der Einkaufsliste vor dem Kochen, damit «rückgängig» ihn wiederherstellen kann
    previous_plan_status: Mapped[str] = mapped_column(String(20), default="")
    recipe: Mapped[Recipe] = relationship(back_populates="cook_logs")


class Setting(Base):
    """Gemeinsame Einstellungen des Haushalts (Schlüssel → JSON-Wert)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[dict | list | int | str | None] = mapped_column(JSON, nullable=True)


DEFAULT_CATEGORIES = ["Frühstück", "Vorspeisen", "Hauptgerichte", "Vegetarisch", "Desserts", "Backen", "Getränke"]
DEFAULT_SETTINGS = {
    "default_persons": 4,
    "pantry": ["Salz", "Pfeffer", "Olivenöl", "Zucker", "Mehl"],
    # Wochentage nach Python-Zählung: 0 = Montag … 6 = Sonntag
    "veggie_days": [0, 1],
}

engine = create_engine(_database_url(), pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def _add_missing_columns() -> None:
    """Neue Spalten in bestehenden Tabellen ergänzen (create_all legt nur fehlende Tabellen an)."""
    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        missing = [c for c in table.columns if c.name not in existing]
        if not missing:
            continue
        with engine.begin() as conn:
            for col in missing:
                ddl = CreateColumn(col).compile(dialect=engine.dialect)
                conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {ddl}"))
                log.info("Datenbank: Spalte %s.%s ergänzt", table.name, col.name)


def init_db() -> None:
    Base.metadata.create_all(engine)
    _add_missing_columns()
    with SessionLocal() as s:
        if s.query(Category).count() == 0:
            s.add_all(Category(name=n) for n in DEFAULT_CATEGORIES)
            s.commit()


def get_settings(s: Session) -> dict:
    stored = {row.key: row.value for row in s.query(Setting)}
    return {key: stored.get(key, default) for key, default in DEFAULT_SETTINGS.items()}


def save_settings(s: Session, values: dict) -> dict:
    for key, value in values.items():
        if key not in DEFAULT_SETTINGS:
            continue
        row = s.get(Setting, key)
        if row is None:
            s.add(Setting(key=key, value=value))
        else:
            row.value = value
    s.commit()
    return get_settings(s)
