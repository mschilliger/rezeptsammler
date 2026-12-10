from rezeptsammler import fetcher
from rezeptsammler.extractor import recipe_from_jsonld, to_ingredient_lines

EMBED_HTML = """
<html><body>
<div class="Embed">
  <img class="EmbeddedMediaImage" alt="Pasta" src="https://scontent.cdninstagram.com/v/t51/abc.jpg?x=1">
  <div class="Caption">
    <a class="CaptionUsername" href="https://www.instagram.com/koch.mit.anna/">koch.mit.anna</a>
    <br /><br />Cremige Zitronenpasta 🍋<br /><br />Zutaten:<br />200 g Spaghetti<br />1 Zitrone<br /><br />
    1. Pasta kochen<br />2. Mit Zitrone mischen<br />#pasta #rezept
    <div class="CaptionComments"><a href="#">Alle 12 Kommentare ansehen</a></div>
  </div>
</div>
</body></html>
"""

EMBED_JSON_ONLY = r"""
<html><body><script>window.__additionalDataLoaded('extra', {"shortcode_media":{"edge_media_to_caption":{"edges":[{"node":{"text":"Linsen-Dal\n\n250 g rote Linsen\n1 Dose Kokosmilch \"cremig\""}}]}}});</script></body></html>
"""

PREVIEW_HTML = """
<html><head>
<meta property="og:image" content="https://scontent.cdninstagram.com/preview.jpg">
<meta property="og:description" content="1,234 likes, 56 comments - koch.mit.anna on March 1, 2025: &quot;Bananenbrot\n3 Bananen\n200 g Mehl&quot;. ">
</head><body></body></html>
"""

JSONLD_HTML = """
<html><head><title>Bestes Brot | Backblog</title>
<meta property="og:site_name" content="Backblog">
<script type="application/ld+json">
{"@context":"https://schema.org","@graph":[{"@type":"WebPage","name":"x"},
 {"@type":["Recipe"],"name":"Bestes Brot","image":[{"url":"/img/brot.jpg"}],
  "recipeYield":["1","1 Laib"],"totalTime":"PT1H30M",
  "recipeIngredient":["500 g Mehl","10 g Salz"],
  "recipeInstructions":[{"@type":"HowToSection","itemListElement":[{"@type":"HowToStep","text":"Teig kneten."},{"@type":"HowToStep","text":"Backen."}]}]}]}
</script></head>
<body><nav>Menü</nav><main><h1>Bestes Brot</h1><p>Ein tolles Brot.</p></main><footer>Impressum</footer></body></html>
"""


def test_find_url_in_shared_text():
    text = "Schau dir diesen Beitrag an https://www.instagram.com/reel/C1a2B3c4D5e/?igsh=abc123."
    assert fetcher.find_url(text) == "https://www.instagram.com/reel/C1a2B3c4D5e/?igsh=abc123"


def test_instagram_shortcode_variants():
    assert fetcher.instagram_shortcode("https://www.instagram.com/p/ABC_123-x/") == "ABC_123-x"
    assert fetcher.instagram_shortcode("https://instagram.com/reel/XyZ/?igsh=1") == "XyZ"
    assert fetcher.instagram_shortcode("https://www.instagram.com/koch.mit.anna/p/QQQ/") == "QQQ"
    assert fetcher.instagram_shortcode("https://www.chefkoch.de/rezepte/1") is None


def test_parse_instagram_embed_caption():
    user, caption, image = fetcher.parse_instagram_embed(EMBED_HTML)
    assert user == "koch.mit.anna"
    assert caption.startswith("Cremige Zitronenpasta")
    assert "200 g Spaghetti\n1 Zitrone" in caption
    assert "Kommentare" not in caption and "koch.mit.anna" not in caption
    assert image.startswith("https://scontent.cdninstagram.com/")


def test_parse_instagram_embed_json_fallback():
    _, caption, _ = fetcher.parse_instagram_embed(EMBED_JSON_ONLY)
    assert caption == 'Linsen-Dal\n\n250 g rote Linsen\n1 Dose Kokosmilch "cremig"'


def test_parse_instagram_preview():
    user, caption, image = fetcher.parse_instagram_preview(PREVIEW_HTML)
    assert user == "koch.mit.anna"
    assert caption.startswith("Bananenbrot")
    assert "200 g Mehl" in caption
    assert image.endswith("preview.jpg")


def test_parse_webpage_with_jsonld():
    src = fetcher.parse_webpage(JSONLD_HTML, "https://backblog.example/brot")
    assert src.recipe_jsonld["name"] == "Bestes Brot"
    assert src.source_name == "Backblog"
    assert src.image_url == "https://backblog.example/img/brot.jpg"
    assert "Ein tolles Brot." in src.text and "Impressum" not in src.text

    recipe = recipe_from_jsonld(src.recipe_jsonld)
    assert recipe.ingredients == ["500 g Mehl", "10 g Salz"]
    assert recipe.steps == ["Teig kneten.", "Backen."]
    assert recipe.total_time == "1 Std. 30 Min."
    assert recipe.servings == "1 Laib"


def test_ingredient_groups_to_lines():
    groups = [{"name": "Teig", "items": ["200 g Mehl"]}, {"name": "Füllung:", "items": ["Äpfel", " "]}]
    assert to_ingredient_lines(groups) == ["# Teig", "200 g Mehl", "# Füllung", "Äpfel"]
    assert to_ingredient_lines([{"name": "Zutaten", "items": ["Salz"]}]) == ["Salz"]
