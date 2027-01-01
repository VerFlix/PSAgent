"""Formulare des Verleihs: Zeitraum, Entleiher, Ausgabe (Parität 12–16)."""

import json
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any, Self

from django import forms

from core.widgets import IsoDateInput
from lending import services
from lending.models import ExtensionReason
from privacy.notice import NO_NAMES

# Schnellwahl für den Zeitraum (#290)
QUICK_PERIODS = {"tag": "1 Tag", "wochenende": "Wochenende", "woche": "1 Woche"}


def quick_period(choice: str, start: date) -> tuple[date, date]:
    """Zeitraum zur Schnellwahl ab `start`.

    „1 Tag“ und „1 Woche“ enden am nächsten Tag und am gleichen Wochentag, wie „Morgen“ und
    „1 Woche“ an der Theke. „Wochenende“ ist Freitag bis Sonntag, am Wochenende selbst ab `start`.
    """
    if choice == "wochenende":
        sunday = _later(start, 6 - start.weekday())
        return max(start, sunday - timedelta(days=2)), sunday
    return start, _later(start, 7 if choice == "woche" else 1)


def _later(day: date, days: int) -> date:
    """`day` und `days` Tage, höchstens das Ende des Kalenders (sonst OverflowError)."""
    return day + timedelta(days=min(days, (date.max - day).days))


class PeriodForm(forms.Form):
    """Zeitraum und Filter nach Bezeichnung (Parität 12: Datumsauswahl statt Texteingabe)."""

    start = forms.DateField(label="von", widget=IsoDateInput)
    end = forms.DateField(label="bis einschließlich", widget=IsoDateInput)
    q = forms.CharField(label="Filter (Bezeichnung, EI, Seriennummer)", required=False)

    @classmethod
    def initial_for_today(cls) -> dict[str, date]:
        today = services.today()
        return {"start": today, "end": today + timedelta(days=1)}

    @classmethod
    def with_quick_period(cls, data: Mapping[str, Any]) -> Self:
        """Wie eingegeben, aber mit der Schnellwahl `dauer` ab „von“ (ohne brauchbares ab heute)."""
        entered = cls(data)
        choice = data.get("dauer", "")
        if choice not in QUICK_PERIODS:
            return entered
        entered.is_valid()
        start, end = quick_period(
            choice, max(entered.cleaned_data.get("start") or date.min, services.today())
        )
        return cls({"start": start, "end": end, "q": data.get("q", "")})

    def quick_periods(self) -> list[dict[str, Any]]:
        """Knöpfe der Schnellwahl; `on` heißt, der eingegebene Zeitraum entspricht ihr."""
        data = self.cleaned_data if self.is_valid() else {}
        return [
            {
                "value": value,
                "label": label,
                "on": bool(data)
                and quick_period(value, data["start"]) == (data["start"], data["end"]),
            }
            for value, label in QUICK_PERIODS.items()
        ]

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        start, end = data.get("start"), data.get("end")
        if start and end and (problem := services.period_problem(start, end)):
            raise forms.ValidationError(problem)
        return data


# Ganze Zeile des Strichcodes zulassen (Handscanner ohne Skript); `members.normalize` behält nur
# die 11 Ziffern vorn und verwirft den Rest, z. B. das Geburtsdatum (#125).
CARD_LINE_MAX = 100


class BorrowerForm(forms.Form):
    """Bekannter Entleiher (aus der Suche) oder neuer; Kontaktdaten eingeben oder bestätigen.

    Bei bekannten Entleihern ersetzen ausgefüllte Felder die gespeicherten Werte, leere lassen
    sie unverändert. Verleiher sehen die gespeicherten Werte nicht (Rechtetabelle).
    """

    borrower = forms.IntegerField(required=False, widget=forms.HiddenInput)
    name = forms.CharField(label="Name", max_length=200, required=False)
    address = forms.CharField(
        label="Adresse", required=False, widget=forms.Textarea(attrs={"rows": 2})
    )
    email = forms.EmailField(label="E-Mail", required=False)
    phone = forms.CharField(label="Telefon", max_length=50, required=False)
    member_number = forms.CharField(
        label="Mitgliedsnummer (DAV-Ausweis, nur bei neuer Person)",
        max_length=CARD_LINE_MAX,
        required=False,
    )
    contact_confirmed = forms.BooleanField(
        label="Kontaktdaten unverändert (nachgefragt)", required=False
    )

    def contact_fields(self) -> dict[str, str]:
        return {key: self.cleaned_data[key] for key in services.CONTACT_FIELDS}

    def has_new_values(self) -> bool:
        return any(value.strip() for value in self.contact_fields().values())

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if not data.get("borrower") and not (data.get("name") or "").strip():
            raise forms.ValidationError("Bitte einen Entleiher wählen oder einen Namen eingeben.")
        if data.get("borrower") and (data.get("member_number") or "").strip():
            raise forms.ValidationError(
                "Den Ausweis einer bekannten Person bitte über „Mitgliedsausweis verbinden“ "
                "verbinden, mit Abgleich des Namens."
            )
        return data


RECEIPT_LABEL = "Quittung per E-Mail an den Entleiher"


class CheckoutForm(forms.Form):
    """Pflichtangaben der Ausgabe wie im Altsystem (Parität 14)."""

    quick_check = forms.BooleanField(label="Kurzkontrolle durchgeführt", required=False)
    gal_provided = forms.BooleanField(label="GAL bereitgestellt", required=False)
    signer_name = forms.CharField(label="Name der unterschreibenden Person", max_length=200)
    signature = forms.CharField(widget=forms.HiddenInput, required=False)
    receipt = forms.BooleanField(label=RECEIPT_LABEL, required=False)

    def clean_signature(self) -> Any:
        raw = self.cleaned_data.get("signature") or ""
        try:
            strokes = json.loads(raw) if raw else []
        except ValueError as error:
            raise forms.ValidationError("Die Unterschrift ist unlesbar.") from error
        if not strokes:
            raise forms.ValidationError("Bitte im Feld unterschreiben.")
        return strokes


class ReturnForm(forms.Form):
    """Rückgabe wie im Altsystem: Kommentar, Kurzprüfung, Unterschrift, optional sperren (17)."""

    comment = forms.CharField(
        label="Kommentar",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=NO_NAMES,
    )
    quick_check = forms.BooleanField(label="Kurzprüfung durchgeführt", required=False)
    signer_name = forms.CharField(label="Name der unterschreibenden Person", max_length=200)
    signature = forms.CharField(widget=forms.HiddenInput, required=False)
    receipt = forms.BooleanField(label=RECEIPT_LABEL, required=False)
    lock_reason = forms.CharField(
        label="Grund der Sperre (für markierte Teile)",
        max_length=1000,
        required=False,
        help_text=NO_NAMES,
    )

    clean_signature = CheckoutForm.clean_signature

    def __init__(self, *args: Any, tick: bool = True, **kwargs: Any) -> None:
        """`tick`: Das Häkchen ist nötig, nicht nur die Punkte der Kurzkontrolle (#230)."""
        super().__init__(*args, **kwargs)
        self.tick = tick

    def clean_quick_check(self) -> bool:
        ticked = bool(self.cleaned_data.get("quick_check"))
        if self.tick and not ticked:
            raise forms.ValidationError("Bitte die Kurzprüfung bestätigen.")
        return ticked


class CancelForm(forms.Form):
    comment = forms.CharField(label="Grund", max_length=1000, required=False)


class PersonForm(forms.Form):
    """Person anlegen, auch ohne Ausleihe (#125)."""

    name = forms.CharField(label="Name", max_length=200)
    address = forms.CharField(
        label="Adresse", required=False, widget=forms.Textarea(attrs={"rows": 2})
    )
    phone = forms.CharField(label="Telefon", max_length=50, required=False)
    email = forms.EmailField(label="E-Mail", required=False)
    member_number = forms.CharField(
        label="Mitgliedsnummer (DAV-Ausweis scannen oder eintippen)",
        max_length=CARD_LINE_MAX,
        required=False,
    )


class MemberCardForm(forms.Form):
    member_number = forms.CharField(
        label="Mitgliedsnummer (Ausweis scannen)", max_length=CARD_LINE_MAX, required=False
    )
    name_checked = forms.BooleanField(
        label="Der Name auf dem Ausweis stimmt mit dieser Person überein", required=False
    )


class ExtensionForm(forms.Form):
    """Ausleihe verlängern (#129): neues Datum, Grund zum Antippen, Kommentar, Bestätigung."""

    new_end = forms.DateField(
        label="Neu zurück bis",
        widget=IsoDateInput,
    )
    reason = forms.ChoiceField(
        label="Grund", choices=ExtensionReason.choices, widget=forms.RadioSelect
    )
    comment = forms.CharField(
        label="Kommentar (freiwillig)",
        max_length=500,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=NO_NAMES,
    )
    confirm = forms.BooleanField(
        label="Bestätigung per E-Mail an den Entleiher", required=False, initial=True
    )


class ExtensionLimitForm(forms.Form):
    max_count = forms.IntegerField(label="Höchstzahl je Ausleihe", min_value=0, max_value=10)
    max_days = forms.IntegerField(
        label="Höchstdauer je Verlängerung (Tage)", min_value=1, max_value=90
    )
