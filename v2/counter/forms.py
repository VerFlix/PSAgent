"""Formulare der Theke (#127)."""

from django import forms

from counter.damage import REASONS
from lending.forms import PersonForm as PersonForm  # Person anlegen wie unter „Verleih“ (#125)
from privacy.notice import NO_NAMES


class ContactForm(forms.Form):
    """Neue Kontaktdaten einer bekannten Person; leere Felder bleiben unverändert (Parität 16)."""

    name = forms.CharField(label="Name", max_length=200, required=False)
    address = forms.CharField(
        label="Adresse", required=False, widget=forms.Textarea(attrs={"rows": 2})
    )
    phone = forms.CharField(label="Telefon", max_length=50, required=False)
    email = forms.EmailField(label="E-Mail", required=False)

    def given(self) -> dict[str, str]:
        return {key: str(value).strip() for key, value in self.cleaned_data.items() if value}


class DamageForm(forms.Form):
    """Grund zum Antippen und Kommentar; die Pflichten prüft `damage.lock_comment`."""

    reason = forms.ChoiceField(
        label="Grund",
        choices=[(reason, reason) for reason in REASONS],
        widget=forms.RadioSelect,
        required=False,
    )
    comment = forms.CharField(
        label="Was ist beschädigt?",
        max_length=1000,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=NO_NAMES,
    )


class UnsureForm(forms.Form):
    """Pflichtsatz zu „Unsicher“ (#234); bei der Rückgabe eins je Teil.

    Ohne `required` im HTML: Bei der Rückgabe ist das Feld verborgen, bis „Unsicher“ angekreuzt ist,
    und der Browser hielte das Absenden sonst ohne Meldung auf.
    """

    use_required_attribute = False

    comment = forms.CharField(
        label="Was ist unklar? (ein Satz)",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=NO_NAMES,
        error_messages={"required": "Bitte in einem Satz schreiben, was unklar ist."},
    )


class ReturnDamageForm(DamageForm):
    """Schaden bei der Rückgabe: „kein Schaden“ ist vorgewählt und nimmt einen Grund zurück (#268).

    Eigene Feldnamen (`schaden-…`): „comment“ ist auf der Seite der Rückgabe-Kommentar (#267).
    """

    prefix = "schaden"

    reason = forms.ChoiceField(
        label="Grund",
        choices=[("", "kein Schaden"), *((reason, reason) for reason in REASONS)],
        widget=forms.RadioSelect,
        required=False,
    )
