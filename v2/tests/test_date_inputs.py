"""Jedes `<input type="date">` bekommt seinen Wert als JJJJ-MM-TT.

Andere Schreibweisen verwirft der Browser und zeigt das Feld leer. Wer das Formular dann
abschickt, löscht den gespeicherten Wert, ohne es zu merken. Geprüft werden alle Formularklassen
der App und alle Datumsfelder, die direkt in einer Vorlage stehen.
"""

import re
from collections.abc import Iterator
from datetime import date
from importlib import import_module
from pathlib import Path
from pkgutil import walk_packages

from django import forms
from django.apps import apps
from django.conf import settings
from django.forms.forms import BaseForm

DAY = date(2024, 3, 5)
# Vorlagen-Ausdrücke zählen als Ganzes, weil sie selbst `>` und `"` enthalten dürfen.
TEMPLATE_CODE = r"\{\{.*?\}\}|\{%.*?%\}"
INPUT = re.compile(rf"<input\b(?:{TEMPLATE_CODE}|[^>])*>", re.DOTALL)
DATE_VALUE = re.compile(rf'\b(?:value|min|max)="((?:{TEMPLATE_CODE}|[^"])*)"', re.DOTALL)
ISO_FILTER = re.compile(r"""\|\s*date:(["'])Y-m-d\1\s*$""")


def load_app_modules() -> None:
    """Lädt alle Module der eigenen Apps, damit jede Formularklasse bekannt ist."""
    import_module(settings.ROOT_URLCONF)
    for app in apps.get_app_configs():
        if Path(app.path).parent != Path(settings.BASE_DIR):
            continue
        for module in walk_packages([app.path], prefix=f"{app.name}."):
            if ".migrations" not in module.name:
                import_module(module.name)


def form_classes(base: type[BaseForm] = BaseForm) -> Iterator[type[BaseForm]]:
    for form in base.__subclasses__():
        yield form
        yield from form_classes(form)


def fields_without_iso(form: type[BaseForm]) -> list[str]:
    """Felder mit `type="date"`, die ein vorhandenes Datum anders als JJJJ-MM-TT schreiben."""
    fields: dict[str, forms.Field] = getattr(form, "base_fields", {})
    return [
        f"{form.__module__}.{form.__qualname__}.{name}"
        for name, field in fields.items()
        if getattr(field.widget, "input_type", None) == "date"
        and field.widget.format_value(DAY) != DAY.isoformat()
    ]


def inputs_without_iso(template: str) -> list[str]:
    """Datumsfelder in einer Vorlage, deren Wert nicht mit `|date:'Y-m-d'` geschrieben wird."""
    return [
        tag
        for tag in INPUT.findall(template)
        if 'type="date"' in tag
        and any(
            not ISO_FILTER.search(expression)
            for value in DATE_VALUE.findall(tag)
            for expression in re.findall(r"\{\{(.*?)\}\}", value, re.DOTALL)
        )
    ]


def test_every_form_writes_dates_for_the_browser() -> None:
    load_app_modules()
    found = [form for form in form_classes() if not form.__module__.startswith("tests.")]

    assert "inventory.forms.ComponentForm" in {f"{f.__module__}.{f.__qualname__}" for f in found}
    assert sorted({name for form in found for name in fields_without_iso(form)}) == []


def test_every_template_writes_dates_for_the_browser() -> None:
    templates = sorted(Path(settings.BASE_DIR).glob("templates/**/*.html"))

    assert templates
    wrong = {
        str(path.relative_to(settings.BASE_DIR)): tags
        for path in templates
        if (tags := inputs_without_iso(path.read_text(encoding="utf-8")))
    }
    assert wrong == {}


def test_check_finds_a_form_without_iso_format() -> None:
    """Verbotener Fall: Django schreibt ohne `format` das deutsche Datum."""

    class WrongForm(forms.Form):
        good = forms.DateField(
            widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        )
        bad = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
        text = forms.DateField()  # Textfeld: das deutsche Datum ist dort richtig

    assert [name.rsplit(".", 1)[1] for name in fields_without_iso(WrongForm)] == ["bad"]


def test_check_finds_a_template_without_iso_format() -> None:
    good = """<input type="date" value="{% if a > b %}{{ day|date:'Y-m-d' }}{% endif %}">"""
    double = """<input type="date" value="{{ day|date:"Y-m-d" }}">"""
    empty = '<input id="tag-{{ part.pk }}" type="date" name="tag">'
    german = """<input type="date" value="{{ day|date:'d.m.Y' }}">"""
    plain = '<input value="{{ day }}" type="date">'

    assert inputs_without_iso("\n".join([good, double, empty])) == []
    assert inputs_without_iso("\n".join([good, german, plain])) == [german, plain]
