"""Formulare der Stammdaten: Produkt und System anlegen, GAL, Sperren (Parität 1, 2)."""

import re
from typing import TYPE_CHECKING, Any, ClassVar

from django import forms
from django.utils.html import format_html_join

from core.widgets import IsoDateInput
from inventory.models import Component, normalize_ei
from inventory.services import COMPONENT_FIELDS, PPE_COMPONENT_FIELDS
from privacy.notice import NO_NAMES

GAL_MAX_BYTES = 20 * 1024 * 1024

# Die Typparameter kennen nur die Stubs; zur Laufzeit sind die Klassen nicht generisch.
if TYPE_CHECKING:
    _Form = forms.Form
    _ModelForm = forms.ModelForm[Component]
    _FormSet = forms.BaseFormSet["ComponentForm"]
else:
    _Form = object
    _ModelForm = forms.ModelForm
    _FormSet = forms.BaseFormSet


def ei_taken(ei: str, *, exclude: int | None = None) -> bool:
    """EI schon vergeben? Ohne Groß-/Kleinschreibung und Leerzeichen (wie der Datenbank-Index).

    `exclude` ist das Bauteil, das gerade bearbeitet wird; seine eigene EI zählt nicht.
    """
    others = Component.objects.filter(ei_key=normalize_ei(ei))
    if exclude is not None:
        others = others.exclude(pk=exclude)
    return others.exists()


class ComponentForm(_ModelForm):
    """Die 9 Felder eines Bauteils; die EI ist Pflicht und eindeutig."""

    class Meta:
        model = Component
        fields: ClassVar[tuple[str, ...]] = COMPONENT_FIELDS
        widgets: ClassVar[dict[str, forms.Widget]] = {
            "purchase_date": IsoDateInput(),
            "first_use_date": IsoDateInput(),
        }

    def clean_ei(self) -> str:
        ei: str = self.cleaned_data["ei"].strip()
        if not normalize_ei(ei):
            raise forms.ValidationError("Bitte eine EI angeben.")
        if ei_taken(ei, exclude=self.instance.pk):
            raise forms.ValidationError(f"Die EI „{ei}“ ist schon vergeben.")
        return ei

    def values(self) -> dict[str, Any]:
        return {name: self.cleaned_data[name] for name in COMPONENT_FIELDS}


class BaseComponentFormSet(_FormSet):
    """Bauteile eines Systems: leere Zeilen zählen nicht, mindestens eines, EIs verschieden."""

    def clean(self) -> None:
        if any(self.errors):
            return
        filled = [form for form in self.forms if form.has_changed()]
        if not filled:
            raise forms.ValidationError("Ein System braucht mindestens ein Bauteil.")
        keys = [normalize_ei(form.cleaned_data["ei"]) for form in filled]
        if len(set(keys)) != len(keys):
            raise forms.ValidationError("Zwei Bauteile haben dieselbe EI.")


# Drei leere Zeilen wie im Altsystem; weitere holt htmx (`system_component_row`).
ComponentFormSet = forms.formset_factory(
    ComponentForm, formset=BaseComponentFormSet, extra=3, max_num=30
)


def _as_shown(value: Any) -> Any:
    """Text, wie ihn ein einzeiliges Feld zeigt: ohne Umbrüche und Leerzeichen am Rand.

    Übernommene Altwerte können beides enthalten. Der Browser entfernt es von selbst; das ist
    weder eine eigene noch eine fremde Änderung.
    """
    return re.sub(r"[\r\n]", "", value).strip() if isinstance(value, str) else value


class OpenedValuesMixin(_Form):
    """Trennt eigene Änderungen von denen, die inzwischen jemand anderes gespeichert hat (#271).

    Jedes Feld schickt zusätzlich mit, was beim Öffnen der Seite darin stand (`initial-…`,
    `show_hidden_initial` von Django). Ohne diesen Wert sähe ein altes Formular so aus, als hätte
    die Person alles Neuere zurückgesetzt. Fehlt er, zählt der gespeicherte Stand.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.show_hidden_initial = not self.is_bound or self._opened(name) in self.data

    def _opened(self, name: str) -> str:
        return self.add_initial_prefix(name)

    def _same(self, name: str, value: Any, other: Any) -> bool:
        return not self.fields[name].has_changed(_as_shown(value), _as_shown(other))

    def own_changes(self) -> list[str]:
        """Felder, die die Person geändert hat und die noch nicht so gespeichert sind."""
        own = []
        for name in self.changed_data:
            new = self.cleaned_data[name]
            opened = self.data.get(self._opened(name), new)
            touched = not self.fields[name].show_hidden_initial or not self._same(name, new, opened)
            if touched and not self._same(name, self.initial.get(name), new):
                own.append(name)
        return own

    def conflicts(self) -> list[str]:
        """Selbst geänderte Felder, die seit dem Öffnen auch jemand anderes geändert hat."""
        return [
            name
            for name in self.own_changes()
            if self.fields[name].show_hidden_initial
            and not self._same(name, self.initial.get(name), self.data[self._opened(name)])
        ]

    def on_current_state(self) -> dict[str, str]:
        """Die eigenen Änderungen auf dem gespeicherten Stand, als Formulardaten."""
        own, data = self.own_changes(), {}
        for name, field in self.fields.items():
            if name not in self.initial or field.disabled:
                continue
            stored = self.initial[name]
            data[self._opened(name)] = "" if stored is None else str(stored)
            if name not in own:
                data[self.add_prefix(name)] = data[self._opened(name)]
        return data

    def as_hidden_fields(self) -> str:
        """Alle Felder unsichtbar, mit den Werten vom Öffnen, für die Bestätigungsseite."""
        return format_html_join(
            "", "{}{}", ((field.as_hidden(), field.as_hidden(only_initial=True)) for field in self)
        )


class ComponentEditForm(OpenedValuesMixin, ComponentForm):
    """Ein Bauteil bearbeiten."""


# Bauteile eines bestehenden Teils bearbeiten (Parität 3); Bauteile kommen nicht hinzu.
ComponentEditFormSet = forms.modelformset_factory(
    Component, form=ComponentEditForm, fields=COMPONENT_FIELDS, extra=0, edit_only=True
)


def lock_ppe_fields(formset: Any) -> None:
    """Ohne Sachkunde: EI, Herstellungsjahr und Datum 1. Einsatz nur anzeigen."""
    for form in formset:
        for name in PPE_COMPONENT_FIELDS:
            form.fields[name].disabled = True
            form.fields[name].help_text = "Nur mit gültiger Sachkunde änderbar."


class GalForm(forms.Form):
    """GAL als PDF oder Link; die Datei wird nur einmal gespeichert (Parität 1, 4)."""

    gal_file = forms.FileField(
        label="GAL als PDF", required=False, help_text="Wird nur einmal gespeichert."
    )
    gal_url = forms.URLField(label="oder GAL als Link", required=False, assume_scheme="https")
    gal_title = forms.CharField(label="Titel der GAL", max_length=200, required=False)

    def clean_gal_file(self) -> Any:
        upload = self.cleaned_data.get("gal_file")
        if upload is not None and upload.size > GAL_MAX_BYTES:
            raise forms.ValidationError("Die GAL-Datei ist größer als 20 MB.")
        return upload

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if data.get("gal_file") and data.get("gal_url"):
            raise forms.ValidationError("Bitte entweder eine Datei oder einen Link angeben.")
        return data


class GalRequiredForm(GalForm):
    """Beim Zuweisen an mehrere Teile ist eine GAL Pflicht."""

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        if not data.get("gal_file") and not data.get("gal_url") and not self.errors:
            raise forms.ValidationError("Bitte eine GAL-Datei oder einen Link angeben.")
        return data


class PartOptionsForm(GalForm):
    """Was für Produkt und System beim Anlegen gleich ist: GAL und „keine PSA“.

    Kommt das Formular mit einem Fehler zurück, hat der Browser die Dateiauswahl geleert. Damit das
    Teil nicht unbemerkt ohne GAL entsteht (#272), merkt sich `gal_lost` den Namen der Datei: Ohne
    neue Datei oder Link geht es nur mit dem Häkchen „ohne GAL anlegen“ weiter.
    """

    gal_lost = forms.CharField(required=False, widget=forms.HiddenInput)
    without_gal = forms.BooleanField(label="ohne GAL anlegen", required=False)
    no_ppe = forms.BooleanField(
        label="keine PSA",
        required=False,
        help_text="Nur mit gültiger Sachkunde. Das Teil ist dann ohne PSA-Prüfung verleihbar.",
    )

    @property
    def lost_file(self) -> str:
        """Name der Datei, die nach einem Fehler noch einmal gewählt werden muss; sonst leer."""
        upload = self.files.get("gal_file")
        return str(upload.name if upload else self.data.get("gal_lost", ""))

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        given = data.get("gal_file") or data.get("gal_url") or data.get("without_gal")
        if self.lost_file and not given and not self.errors:
            raise forms.ValidationError("Die GAL-Datei fehlt noch.")
        return data


class ProductForm(forms.Form):
    name = forms.CharField(
        label="Bezeichnung des Teils",
        max_length=200,
        required=False,
        help_text="Leer: Produktbezeichnung und Produktname.",
    )


class SystemForm(forms.Form):
    name = forms.CharField(label="Name des Systems", max_length=200)


class PartEditForm(OpenedValuesMixin, forms.Form):
    """Bezeichnung und „keine PSA“ eines bestehenden Teils (Parität 3)."""

    name = forms.CharField(label="Bezeichnung des Teils", max_length=200)
    no_ppe = forms.BooleanField(
        label="keine PSA", required=False, help_text="Nur mit gültiger Sachkunde änderbar."
    )


class EquipmentModelForm(OpenedValuesMixin, forms.Form):
    """Angaben eines Modells (#224); anlegen und ändern."""

    manufacturer = forms.CharField(label="Hersteller", max_length=200)
    model_name = forms.CharField(label="Produktname", max_length=200)
    standard = forms.CharField(
        label="gem. EN",
        max_length=100,
        required=False,
        help_text="Leer heißt: Jedes Teil behält seine eigene Angabe.",
    )


class CommentForm(forms.Form):
    comment = forms.CharField(label="Kommentar", max_length=1000, help_text=NO_NAMES)
