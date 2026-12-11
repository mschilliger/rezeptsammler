# Rezeptsammler

Sammle Rezepte von **Instagram** und **Rezept-Webseiten** an einem Ort. Link einfügen oder direkt aus
Instagram teilen. **Claude** liest Zutaten und Zubereitungsschritte aus und schlägt eine Kategorie vor.

- Instagram-Beiträge und Reels: Claude liest die Bildunterschrift **und das Bild**, also auch Rezepte, die nur auf der ersten Folie stehen.
- Webseiten (Chefkoch, Betty Bossi, Foodblogs …): eingebaute Rezeptdaten werden genutzt, sonst wird der Seitentext gelesen.
- Rezepte auf Deutsch: Englische Rezepte werden übersetzt, amerikanische Masse (cups, oz, °F) zusätzlich metrisch angegeben.
- Kategorien frei anlegen, umbenennen und löschen. Ein Rezept kann in mehreren Kategorien sein. Dazu kommen Favoriten und eine Suche nach Titel oder Zutat.
- Kochmodus: Zutaten abhaken, Schritte antippen, Bildschirm anlassen.
- **Personenzahl umrechnen:** Auf jeder Rezeptseite − / + tippen, die Mengen passen sich an. Fehlt die Angabe im Rezept, schätzt Claude sie.
- **Einkaufsliste:** «Auf die Einkaufsliste» beim Rezept. Der **Einkaufszettel** fasst alle Zutaten zusammen, sortiert sie nach Abteilungen und lässt den Vorrat (Salz, Pfeffer, Olivenöl …) weg. Mit «Teilen» geht er per Nachricht, Notizen oder WhatsApp aufs iPhone.
- **Eingekauft und gekocht:** Nach dem Einkauf wandern die Rezepte zu «Bereit zum Kochen», mit «Heute gekocht» verschwinden sie wieder. Die App merkt sich, wann ihr was gekocht habt.
- **Startseite mit Vorschlägen:** «Vorschläge für heute», «Noch nie gekocht», «Lange nicht mehr gekocht» und «Neu gespeichert», damit gespeicherte Rezepte nicht in Vergessenheit geraten.
- **Vegi-Tage:** Jedes Rezept ist als vegan, vegetarisch, Fisch oder Fleisch markiert. An den Vegi-Tagen (Standard: Montag und Dienstag) schlägt die Startseite nur vegetarische und vegane Rezepte vor.
- Standard-Personenzahl, Vegi-Tage und Vorrat lassen sich in den Einstellungen ändern. Sie gelten für alle, die die App nutzen.
- Alles lässt sich von Hand bearbeiten. Rezepte kannst du auch ganz ohne Link erfassen.
- Läuft im Browser und lässt sich auf dem iPhone als App auf den Home-Bildschirm legen.

## Wie kommt ein Instagram-Rezept in die App?

| Weg | So geht's |
|---|---|
| **Teilen (iPhone)** | In Instagram auf *Teilen*, dann *Teilen über …* und den Kurzbefehl *Rezept speichern* wählen (Einrichtung unten). |
| **Link kopieren** | In Instagram *Link kopieren*, in der App auf **+** tippen und einfügen. |
| **Text einfügen** | Falls Instagram den Beitrag nicht herausgibt: die Bildunterschrift kopieren und beim Rezept einfügen. |

> **Wichtig zu Instagram:** Instagram gibt Beiträge ohne Login nur eingeschränkt heraus. Die App liest die
> öffentliche Einbettungs-Ansicht und die Link-Vorschau. Das klappt bei öffentlichen Konten meistens, aber
> nicht garantiert: Instagram blockiert manchmal Anfragen von Cloud-Servern, und private Konten gehen nie.
> Dann zeigt die App beim Rezept ein Feld, in das du die kopierte Bildunterschrift einfügst.

## In der Cloud einrichten (kostenlos, ca. 20 Minuten)

Du brauchst drei Konten: **GitHub** (für den Code), **Neon** (Datenbank, gratis) und **Render** (Server, gratis).
Dazu einen **Anthropic-API-Key** für Claude. Ein Rezept auszulesen kostet etwa 1 bis 5 Rappen.

### 1. Datenbank bei Neon anlegen

Renders eigene Gratis-Datenbank wird nach 30 Tagen gelöscht, deshalb nehmen wir Neon.

1. Auf [neon.tech](https://neon.tech) registrieren und ein Projekt anlegen (Region z. B. *Frankfurt*).
2. Im Dashboard auf **Connect** klicken und den **Connection String** kopieren
   (beginnt mit `postgresql://…`). Den brauchst du gleich als `DATABASE_URL`.

### 2. Anthropic-API-Key holen

1. Auf [console.anthropic.com](https://console.anthropic.com) anmelden, unter *Billing* etwas Guthaben aufladen (5 $ reichen lange).
2. Unter *API Keys* einen Schlüssel erstellen und kopieren (`sk-ant-…`).

### 3. Server bei Render starten

1. Auf [render.com](https://render.com) mit deinem GitHub-Konto anmelden.
2. **New → Blueprint** wählen und dieses Repository auswählen. Render liest die Datei `render.yaml`.
3. Render fragt nach drei Werten:
   - `DATABASE_URL`: der Connection String von Neon
   - `ANTHROPIC_API_KEY`: dein Claude-Schlüssel
   - `APP_PASSWORD`: ein Passwort deiner Wahl. Damit meldest du dich in der App an, und niemand sonst kann deine Rezepte sehen oder dein Claude-Guthaben verbrauchen.
4. **Apply** klicken. Nach 2 bis 3 Minuten läuft die App unter `https://rezeptsammler-xxxx.onrender.com`.

> Der Gratis-Server von Render schläft nach 15 Minuten ohne Nutzung ein. Der erste Aufruf danach
> dauert bis zu einer Minute. Deine Rezepte bleiben in der Datenbank bei Neon erhalten.

### 4. Auf dem iPhone einrichten

1. Die Adresse in **Safari** öffnen und mit deinem `APP_PASSWORD` anmelden.
2. **Teilen → Zum Home-Bildschirm**: Jetzt hast du ein App-Symbol.
3. In der App auf ⚙︎ (**Einstellungen**) tippen. Dort steht die Anleitung für den Kurzbefehl, mit deiner
   Adresse und deinem Schlüssel zum Kopieren:
   - Kurzbefehl **Rezept speichern**, *Im Share-Sheet anzeigen*, empfängt *URLs und Text*
   - Aktion **Inhalte von URL abrufen**: `POST` an `https://…/api/import`,
     Header `Authorization: Bearer <Schlüssel>`, JSON-Feld `text` = *Kurzbefehleingabe*
   - Aktion **Mitteilung anzeigen**: «Rezept wird gespeichert»

Falls der Kurzbefehl nach längerer Pause mit einer Zeitüberschreitung abbricht, hat der Server noch
geschlafen. Teile den Beitrag einfach nochmals.

## Gemeinsam nutzen

Alle, die das Passwort kennen, teilen dieselbe Sammlung, Einkaufsliste und Einstellungen. Für eine zweite Person:
Adresse und `APP_PASSWORD` weitergeben, als App auf den Home-Bildschirm legen und denselben Kurzbefehl einrichten
(Adresse und Schlüssel stehen in den Einstellungen).

## Lokal ausprobieren

```bash
python -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -e ".[dev]"
```

```bash
export ANTHROPIC_API_KEY=sk-ant-…
```

```bash
uvicorn rezeptsammler.main:app --reload
```

Dann <http://localhost:8000> öffnen. Ohne `DATABASE_URL` landet alles in der Datei `rezepte.db`.
Ohne `APP_PASSWORD` ist keine Anmeldung nötig. Das ist nur für den eigenen Rechner gedacht.

Tests laufen ohne Internet und ohne API-Key:

```bash
pytest
```

## Einstellungen (Umgebungsvariablen)

| Variable | Bedeutung | Standard |
|---|---|---|
| `DATABASE_URL` | Postgres-Verbindung (Neon, Supabase …) | lokale SQLite-Datei `rezepte.db` |
| `ANTHROPIC_API_KEY` | Schlüssel für Claude | keiner: dann werden nur Webseiten mit eingebauten Rezeptdaten gelesen |
| `APP_PASSWORD` | Passwort für App und Kurzbefehl | keins: App ist offen |
| `REZEPT_SPRACHE` | Sprache der gespeicherten Rezepte, `original` behält die Sprache bei | `Deutsch` |
| `CLAUDE_MODEL` | verwendetes Claude-Modell | `claude-opus-5-5` |

Ändert sich `APP_PASSWORD`, ändert sich auch der Schlüssel für den Kurzbefehl. Trag dort dann den neuen Schlüssel aus den Einstellungen ein.

## Aufbau

```
rezeptsammler/
  main.py        Web-Server (FastAPI): API, Anmeldung, Auslesen im Hintergrund
  fetcher.py     Instagram-Beiträge und Webseiten abrufen
  extractor.py   Rezept mit Claude auslesen und einordnen (strukturierte JSON-Antwort)
  scaling.py     Mengen auf eine andere Personenzahl umrechnen
  shopping.py    Einkaufszettel mit Claude zusammenfassen und sortieren
  db.py          Datenbank (SQLAlchemy): Rezepte, Kategorien, Einstellungen; ergänzt neue Spalten beim Start
  static/        Web-App (HTML, CSS, JavaScript, ohne Build-Schritt)
tests/           Tests mit Beispielseiten und simuliertem Claude
render.yaml      Konfiguration für Render
```
