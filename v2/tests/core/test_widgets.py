"""Datumsfeld des Browsers: Wert immer als JJJJ-MM-TT (`core.widgets.IsoDateInput`)."""

from datetime import date

from django import forms

from core.widgets import IsoDateInput


class ExampleForm(forms.Form):
    day = forms.DateField(required=False, widget=IsoDateInput)


def test_stored_date_is_written_in_iso_format() -> None:
    html = str(ExampleForm(initial={"day": date(2024, 3, 5)})["day"])

    assert 'type="date"' in html
    assert 'value="2024-03-05"' in html


def test_submitted_value_is_shown_again() -> None:
    form = ExampleForm({"day": "2024-03-05"})

    assert form.is_valid()
    assert form.cleaned_data["day"] == date(2024, 3, 5)
    assert 'value="2024-03-05"' in str(form["day"])


def test_empty_field_has_no_value() -> None:
    assert "value=" not in str(ExampleForm()["day"])


def test_unchanged_date_does_not_count_as_a_change() -> None:
    """Was das Feld anzeigt, schickt der Browser zurück; das ist keine Änderung."""
    initial = {"day": date(2024, 3, 5)}
    shown = ExampleForm(initial=initial)["day"].subwidgets[0].data["value"]

    assert not ExampleForm({"day": shown}, initial=initial).has_changed()
