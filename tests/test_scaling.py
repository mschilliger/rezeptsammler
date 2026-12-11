import pytest

from rezeptsammler.scaling import format_number, parse_number, recipe_factor, scale_line


@pytest.mark.parametrize(
    "line,factor,expected",
    [
        ("200 g Spaghetti", 0.5, "100 g Spaghetti"),
        ("200 g Spaghetti", 2, "400 g Spaghetti"),
        ("200g Spaghetti", 2, "400g Spaghetti"),
        ("500 g Mehl", 2 / 3, "335 g Mehl"),
        ("1 Zwiebel", 2, "2 Zwiebel"),
        ("1 Zwiebel", 1.5, "1½ Zwiebel"),
        ("½ Zitrone", 2, "1 Zitrone"),
        ("1½ EL Olivenöl", 2, "3 EL Olivenöl"),
        ("1 1/2 TL Salz", 2, "3 TL Salz"),
        ("3 Eier", 1 / 3, "1 Eier"),
        ("2-3 Knoblauchzehen", 2, "4–6 Knoblauchzehen"),
        ("2 bis 3 Karotten", 2, "4 bis 6 Karotten"),
        ("ca. 100 ml Wasser", 3, "ca. 300 ml Wasser"),
        ("1,5 kg Kartoffeln", 0.5, "0,75 kg Kartoffeln"),
        ("1 cup (240 ml) Milch", 2, "2 cup (480 ml) Milch"),
        ("Salz und Pfeffer", 2, "Salz und Pfeffer"),
        ("etwas Petersilie", 2, "etwas Petersilie"),
        ("# Für die Sauce", 2, "# Für die Sauce"),
        ("200 g Spaghetti", 1, "200 g Spaghetti"),
        ("2 Dosen (à 400 g) Tomaten", 0.5, "1 Dosen (à 400 g) Tomaten"),
        ("7 g Trockenhefe", 1.5, "10 g Trockenhefe"),
        ("5 g Hefe", 0.5, "2,5 g Hefe"),
    ],
)
def test_scale_line(line, factor, expected):
    assert scale_line(line, factor) == expected


def test_parse_and_format():
    assert parse_number("1 1/2") == 1.5
    assert parse_number("2½") == 2.5
    assert parse_number("0,5") == 0.5
    assert format_number(1 / 3) == "⅓"
    assert format_number(2.66) == "2⅔"
    assert format_number(1.2) == "1,2"
    assert format_number(1234, "g") == "1230"


def test_recipe_factor():
    assert recipe_factor(2, 4, None) == 2
    assert recipe_factor(None, 4, 1.5) == 1.5
    assert recipe_factor(None, None, None) == 1
