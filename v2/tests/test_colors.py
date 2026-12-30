"""Farben der Oberfläche (#286): als Variablen an einer Stelle und gut lesbar (WCAG AA)."""

import re
from pathlib import Path

import pytest

CSS = Path(__file__).resolve().parents[1] / "static" / "css"
COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\(")

# Textfarbe und Untergrund, wie sie in app.css zusammen vorkommen.
PAIRS = [
    *((text, ground) for text in ("fg", "muted", "accent", "danger") for ground in ("bg", "card")),
    ("on-accent", "accent"),
    # Gewähltes Ergebnis im Prüfmodus (#287)
    *(("on-accent", ground) for ground in ("ok", "warn", "danger")),
    ("fg", "ok-bg"),
    ("fg", "danger-bg"),
    ("fg", "warn-bg"),
    ("fg", "info-bg"),
    ("fg", "neutral-bg"),
    ("ok", "ok-bg"),
    ("danger", "danger-bg"),
    ("warn", "warn-bg"),
    ("info", "info-bg"),
    ("neutral", "neutral-bg"),
    ("muted", "neutral-bg"),
    ("muted", "outside-bg"),
    ("muted", "photo-bg"),
    ("on-menu", "menu"),
    ("on-menu", "menu-current"),
    ("menu-muted", "menu"),
    ("menu-muted", "menu-current"),
    ("on-notice", "notice"),
    # Links in Hinweisen und Meldungen
    ("accent", "ok-bg"),
    ("accent", "warn-bg"),
    ("accent", "danger-bg"),
]


def source(name: str) -> str:
    return re.sub(r"/\*.*?\*/", "", (CSS / name).read_text(), flags=re.DOTALL)


def split_root(css: str) -> tuple[str, str]:
    """Der erste `:root`-Block und alles andere."""
    match = re.search(r":root\s*\{(.*?)\}", css, flags=re.DOTALL)
    assert match is not None
    return match[1], css[: match.start()] + css[match.end() :]


def variables() -> dict[str, str]:
    root, _ = split_root(source("app.css"))
    return dict(re.findall(r"--([\w-]+):\s*([^;]+);", root))


def luminance(color: str) -> float:
    assert re.fullmatch(r"#[0-9a-f]{6}", color), color
    channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    red, green, blue = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    light, dark = sorted((luminance(first), luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_contrast_formula() -> None:
    assert contrast("#000000", "#ffffff") == pytest.approx(21)
    assert contrast("#767676", "#ffffff") == pytest.approx(4.54, abs=0.01)


def test_app_css_has_no_fixed_colors_outside_the_variables() -> None:
    """Sonst müssten die dunkle Ansicht (#247) und die Übungsinstanz (#226) jede Stelle kennen."""
    _, rest = split_root(source("app.css"))

    assert [line.strip() for line in rest.splitlines() if COLOR.search(line)] == []


def test_every_used_variable_exists() -> None:
    known = set(variables()) | set(re.findall(r"--([\w-]+):", source("theke.css")))
    used = set(re.findall(r"var\(--([\w-]+)", source("app.css") + source("theke.css")))

    assert used - known == set()


@pytest.mark.parametrize(("text", "ground"), PAIRS)
def test_text_is_readable(text: str, ground: str) -> None:
    colors = variables()

    assert contrast(colors[text], colors[ground]) >= 4.5
