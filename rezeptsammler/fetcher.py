"""Inhalte von Instagram-Beiträgen und Rezept-Webseiten abrufen.

Instagram gibt Beiträge ohne Login nur eingeschränkt heraus. Wir probieren deshalb nacheinander:
1. die öffentliche Einbettungs-Seite (/embed/captioned/), die die ganze Bildunterschrift enthält,
2. die normale Beitragsseite mit Vorschau-Tags (og:description), wie sie Link-Vorschauen bekommen.
Klappt beides nicht, kann man die Bildunterschrift in der App von Hand einfügen.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import httpx2 as httpx
from bs4 import BeautifulSoup

BROWSER_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)
PREVIEW_UA = "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)"

MAX_PAGE_CHARS = 150_000
MAX_IMAGE_BYTES = 5 * 1024 * 1024

URL_RE = re.compile(r"https?://[^\s<>\"']+")
INSTAGRAM_RE = re.compile(
    r"https?://(?:www\.|m\.)?instagram\.com/(?:[A-Za-z0-9_.]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)"
)


class FetchError(Exception):
    """Der Inhalt konnte nicht abgerufen werden. Die Meldung ist für Nutzer:innen gedacht."""


@dataclass
class SourceContent:
    url: str
    source_name: str = ""
    title: str = ""
    text: str = ""
    recipe_jsonld: dict | None = None
    image_url: str = ""
    image: bytes | None = None
    image_type: str = ""
    is_instagram: bool = False
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------------------------
# Hilfsfunktionen
# --------------------------------------------------------------------------------------------
def find_url(text: str) -> str | None:
    """Erste URL in einem Text finden (Instagram teilt oft «Schau dir diesen Beitrag an … https://…»)."""
    m = URL_RE.search(text or "")
    if not m:
        return None
    return m.group(0).rstrip(".,;:!?)]}»\"'")


def instagram_shortcode(url: str) -> str | None:
    m = INSTAGRAM_RE.match(url.strip())
    return m.group(1) if m else None


def _clean_text(text: str) -> str:
    lines = [ln.strip() for ln in text.replace("\r", "").split("\n")]
    out: list[str] = []
    for ln in lines:
        if not ln and (not out or not out[-1]):
            continue
        out.append(ln)
    return "\n".join(out).strip()


def _text_with_breaks(node) -> str:
    for br in node.find_all("br"):
        br.replace_with("\n")
    return node.get_text()


def _meta(soup: BeautifulSoup, *names: str) -> str:
    for name in names:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if tag and tag.get("content"):
            return tag["content"].strip()
    return ""


def _decode_json_string(raw: str) -> str:
    """Einen JSON-String-Inhalt dekodieren, auch wenn er doppelt escaped im Seitenquelltext steht."""
    text = raw
    for _ in range(3):
        try:
            decoded = json.loads(f'"{text}"')
        except json.JSONDecodeError:
            break
        if decoded == text:
            break
        text = decoded
        if "\\n" not in text and '\\"' not in text and "\\u" not in text:
            break
    return text


# --------------------------------------------------------------------------------------------
# Instagram
# --------------------------------------------------------------------------------------------
_CAPTION_JSON_RE = re.compile(
    r'edge_media_to_caption\\*"\s*:\s*\{\\*"edges\\*"\s*:\s*\[\s*\{\\*"node\\*"\s*:\s*\{\\*"text\\*"\s*:\s*\\*"(.*?)(?<!\\)\\*"\s*\}'
)
_OG_CAPTION_RE = re.compile(r':\s*["“](.*)["”]\s*\.?\s*$', re.DOTALL)


def parse_instagram_embed(html: str) -> tuple[str, str, str]:
    """Aus der Einbettungs-Seite (username, bildunterschrift, bild_url) lesen."""
    soup = BeautifulSoup(html, "html.parser")
    username = ""
    caption = ""

    user_tag = soup.select_one(".CaptionUsername") or soup.select_one(".UsernameText")
    if user_tag:
        username = user_tag.get_text(strip=True)

    cap = soup.select_one("div.Caption")
    if cap:
        for junk in cap.select(".CaptionUsername, .CaptionComments"):
            junk.decompose()
        caption = _clean_text(_text_with_breaks(cap))

    if not caption:
        m = _CAPTION_JSON_RE.search(html)
        if m:
            caption = _clean_text(_decode_json_string(m.group(1)))

    image_url = ""
    img = soup.select_one("img.EmbeddedMediaImage")
    if img and img.get("src"):
        image_url = img["src"]
    if not image_url:
        image_url = _meta(soup, "og:image")
    return username, caption, image_url


def parse_instagram_preview(html: str) -> tuple[str, str, str]:
    """Aus den Vorschau-Tags der Beitragsseite (username, bildunterschrift, bild_url) lesen.

    og:description sieht etwa so aus: «1,234 likes, 56 comments - koch.mit.anna on March 1, 2025: "Text …"».
    """
    soup = BeautifulSoup(html, "html.parser")
    desc = _meta(soup, "og:description", "description")
    title = _meta(soup, "og:title")
    caption = ""
    username = ""
    for candidate in (desc, title):
        m = _OG_CAPTION_RE.search(candidate)
        if m:
            caption = _clean_text(m.group(1))
            break
    um = re.search(r"-\s*([A-Za-z0-9_.]+)\s+(?:on|am)\s", desc)
    if um:
        username = um.group(1)
    if not caption and desc and "likes" not in desc.lower():
        caption = _clean_text(desc)
    return username, caption, _meta(soup, "og:image")


def fetch_instagram(url: str, client: httpx.Client) -> SourceContent:
    code = instagram_shortcode(url)
    if not code:
        raise FetchError("Das sieht nicht nach einem Instagram-Beitrag aus.")
    src = SourceContent(url=f"https://www.instagram.com/p/{code}/", is_instagram=True)

    username = caption = image_url = ""
    try:
        r = client.get(f"https://www.instagram.com/p/{code}/embed/captioned/", headers={"User-Agent": BROWSER_UA})
        if r.status_code == 200:
            username, caption, image_url = parse_instagram_embed(r.text)
    except httpx.HTTPError:
        pass

    if not caption:
        try:
            r = client.get(src.url, headers={"User-Agent": PREVIEW_UA})
            if r.status_code == 200:
                u2, caption, img2 = parse_instagram_preview(r.text)
                username = username or u2
                image_url = image_url or img2
        except httpx.HTTPError:
            pass

    if not caption:
        raise FetchError(
            "Instagram hat die Bildunterschrift nicht herausgegeben (oft bei privaten Konten oder wenn "
            "Instagram Anfragen blockiert). Öffne den Beitrag, kopiere die Bildunterschrift und füge sie "
            "beim Rezept unter «Text einfügen» ein."
        )

    src.source_name = f"@{username}" if username else "Instagram"
    src.text = caption
    src.image_url = image_url
    return src


# --------------------------------------------------------------------------------------------
# Normale Webseiten
# --------------------------------------------------------------------------------------------
def _is_recipe_type(obj: dict) -> bool:
    t = obj.get("@type")
    types = t if isinstance(t, list) else [t]
    return any(isinstance(x, str) and x.lower() == "recipe" for x in types)


def find_recipe_jsonld(data) -> dict | None:
    """Ein schema.org-Recipe-Objekt in (verschachtelten) JSON-LD-Daten finden."""
    if isinstance(data, list):
        for item in data:
            found = find_recipe_jsonld(item)
            if found:
                return found
    elif isinstance(data, dict):
        if _is_recipe_type(data):
            return data
        for key in ("@graph", "mainEntity", "mainEntityOfPage", "itemListElement", "item"):
            if key in data:
                found = find_recipe_jsonld(data[key])
                if found:
                    return found
    return None


def _jsonld_image(image) -> str:
    if isinstance(image, str):
        return image
    if isinstance(image, list) and image:
        return _jsonld_image(image[0])
    if isinstance(image, dict):
        return image.get("url") or image.get("contentUrl") or ""
    return ""


def parse_webpage(html: str, url: str) -> SourceContent:
    soup = BeautifulSoup(html, "html.parser")
    src = SourceContent(url=url)

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text() or ""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        recipe = find_recipe_jsonld(data)
        if recipe:
            src.recipe_jsonld = recipe
            break

    src.title = _meta(soup, "og:title") or (soup.title.get_text(strip=True) if soup.title else "")
    src.source_name = _meta(soup, "og:site_name") or urlparse(url).netloc.removeprefix("www.")
    image = _jsonld_image(src.recipe_jsonld.get("image")) if src.recipe_jsonld else ""
    image = image or _meta(soup, "og:image", "twitter:image")
    src.image_url = urljoin(url, image) if image else ""

    for tag in soup(["script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form", "iframe"]):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    text = _clean_text(main.get_text("\n"))
    if len(text) > MAX_PAGE_CHARS:
        text = text[:MAX_PAGE_CHARS]
        src.notes.append("Seitentext wurde gekürzt, weil die Seite sehr lang ist.")
    src.text = text
    return src


def fetch_webpage(url: str, client: httpx.Client) -> SourceContent:
    try:
        r = client.get(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "de,en;q=0.8"})
    except httpx.HTTPError as e:
        raise FetchError(f"Die Seite konnte nicht geladen werden ({e.__class__.__name__}).") from e
    if r.status_code >= 400:
        raise FetchError(f"Die Seite antwortet mit Fehler {r.status_code}.")
    ctype = r.headers.get("content-type", "")
    if "html" not in ctype and "xml" not in ctype and ctype:
        raise FetchError("Unter diesem Link liegt keine Webseite.")
    return parse_webpage(r.text, str(r.url))


# --------------------------------------------------------------------------------------------
# Einstieg
# --------------------------------------------------------------------------------------------
def download_image(url: str, client: httpx.Client) -> tuple[bytes, str] | None:
    try:
        r = client.get(url, headers={"User-Agent": BROWSER_UA})
    except httpx.HTTPError:
        return None
    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
    if r.status_code != 200 or not ctype.startswith("image/") or len(r.content) > MAX_IMAGE_BYTES:
        return None
    return r.content, ctype


def make_client() -> httpx.Client:
    return httpx.Client(follow_redirects=True, timeout=httpx.Timeout(20.0))


def fetch_source(url: str, client: httpx.Client | None = None) -> SourceContent:
    own = client is None
    client = client or make_client()
    try:
        if instagram_shortcode(url):
            src = fetch_instagram(url, client)
        else:
            src = fetch_webpage(url, client)
        if src.image_url:
            img = download_image(src.image_url, client)
            if img:
                src.image, src.image_type = img
        return src
    finally:
        if own:
            client.close()
