"""Formulare der Serienanlage (#224): Auswahl, gemeinsame Angaben und je Teil eine Zeile."""

from collections import Counter
from typing import TYPE_CHECKING, Any

from django import forms

from counter import kinds
from inventory.forms import ComponentForm
from inventory.models import EquipmentModel, normalize_ei
from inventory.series import MAX_SERIES
from inventory.sizes import SIZE_CHOICES

OTHER_KIND = "andere"
SHARED_FIELDS = (
    "designation",
    "standard",
    "year_of_manufacture",
    "purchase_date",
    "first_use_date",
    "size",
)
ROW_FIELDS = ("ei", "serial_number", "size")

if TYPE_CHECKING:
    _RowFormSet = forms.BaseFormSet["SeriesRowForm"]
else:
    _RowFormSet = forms.BaseFormSet


def _model_field(**options: Any) -> "forms.ModelChoiceField[EquipmentModel]":
    return forms.ModelChoiceField(
        EquipmentModel.objects.all(),
        label="Modell",
        empty_label="Bitte wählen",
        error_messages={
            "required": "Bitte ein Modell wählen.",
            "invalid_choice": "Das Modell gibt es nicht mehr. Bitte neu wählen.",
        },
        **options,
    )


class SeriesStartForm(forms.Form):
    """Schritt 1: welches Modell, welche Art (für die EI) und wie viele."""

    modell = _model_field()
    art = forms.ChoiceField(label="Art", help_text="Bestimmt das Kürzel in der EI.")
    anzahl = forms.IntegerField(
        label="Anzahl", min_value=1, max_value=MAX_SERIES, help_text=f"Höchstens {MAX_SERIES}."
    )
    ab = forms.IntegerField(
        label="Erste Nummer",
        min_value=1,
        max_value=999_999,
        required=False,
        help_text="Leer: weiter nach der höchsten vergebenen Nummer. Vergebene Nummern werden "
        "übersprungen.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["art"].choices = [  # type: ignore[attr-defined]
            ("", "Bitte wählen"),
            *((kind.code, f"{kind.label} ({kind.code})") for kind in kinds.all_kinds()),
            (OTHER_KIND, "andere – EIs selbst eintragen"),
        ]


class SeriesForm(ComponentForm):
    """Schritt 2, oberer Teil: Angaben, die für alle Teile der Serie gelten."""

    modell = _model_field(widget=forms.HiddenInput)

    class Meta(ComponentForm.Meta):
        fields = SHARED_FIELDS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        texts = {
            "standard": "Wie auf den neuen Teilen angegeben; das Modell bleibt unverändert.",
            "year_of_manufacture": "Später nur mit gültiger Sachkunde änderbar.",
            "first_use_date": "Leer lassen, solange die Teile nicht im Einsatz sind. Später nur "
            "mit gültiger Sachkunde änderbar.",
            "size": "Gilt für alle Teile ohne eigene Größe.",
        }
        for name, text in texts.items():
            self.fields[name].help_text = text

    def show_model_choice(self) -> None:
        """Das Modell gibt es nicht mehr: sichtbar auswählen, die übrigen Eingaben bleiben."""
        self.fields["modell"].widget = forms.Select()
        self.fields["modell"].widget.choices = self.fields["modell"].choices  # type: ignore[attr-defined]

    def values(self) -> dict[str, Any]:
        return {name: self.cleaned_data[name] for name in SHARED_FIELDS}


class SeriesRowForm(ComponentForm):
    """Schritt 2, eine Zeile je Teil; ohne EI und Seriennummer zählt sie nicht."""

    class Meta(ComponentForm.Meta):
        fields = ROW_FIELDS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["ei"].required = False
        self.fields["size"].choices = [("", "wie oben"), *SIZE_CHOICES]  # type: ignore[attr-defined]
        for name in ("ei", "serial_number"):
            # static/js/serie.js: Enter springt in derselben Spalte zur nächsten Zeile.
            self.fields[name].widget.attrs |= {"data-column": name, "autocomplete": "off"}

    def clean_ei(self) -> str:
        return super().clean_ei() if normalize_ei(self.cleaned_data["ei"]) else ""

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if data.get("serial_number") and data.get("ei") == "":
            self.add_error("ei", "Bitte eine EI angeben.")
        return data

    def values(self) -> dict[str, str]:
        return {name: self.cleaned_data[name] for name in ROW_FIELDS}


class BaseSeriesRowFormSet(_RowFormSet):
    def filled(self) -> list[SeriesRowForm]:
        return [form for form in self.forms if form.cleaned_data.get("ei")]

    def clean(self) -> None:
        if any(self.errors):
            return
        filled = self.filled()
        if not filled:
            raise forms.ValidationError("Bitte mindestens eine EI eintragen.")
        keys = Counter(normalize_ei(form.cleaned_data["ei"]) for form in filled)
        for form in filled:
            ei = form.cleaned_data["ei"]
            if keys[normalize_ei(ei)] > 1:
                form.add_error("ei", f"Die EI „{ei}“ steht mehrfach in der Serie.")


SeriesRowFormSet = forms.formset_factory(
    SeriesRowForm,
    formset=BaseSeriesRowFormSet,
    extra=0,
    max_num=MAX_SERIES,
    absolute_max=MAX_SERIES,
    validate_max=True,
)
