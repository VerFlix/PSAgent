"""Prüfprotokoll einer abgeschlossenen Runde als PDF (Parität 8, #38 Schritt 1).

Festlegungen (Felix, 21.10.2026):

- Je Teil die Stammdaten aller Bauteile (EI, Hersteller, Modell, Herstellungsjahr,
  Seriennummer), dazu Ergebnis, Kommentar und nächste Prüfung. So ist das Protokoll ohne
  PSAgent verständlich.
- Das PDF entsteht einmal beim Abschließen und wird gespeichert (`RoundProtocol`). Es trägt den
  Kettenkopf von diesem Moment; signiert werden muss genau diese Datei.
- Unten auf der letzten Seite steht ein leeres Signaturfeld `SIGNATURE_FIELD`. Signier-Tool und
  Acrobat setzen die sichtbare Unterschrift dort hinein.
- Herunterladen darf nur der Prüfer der Runde.

Typst setzt das PDF (Daten als JSON, nur als Text gesetzt), pyHanko fügt das Signaturfeld als
Nachtrag an. Das ist reiner PDF-Aufbau, keine Kryptografie.

Runde, Prüfsumme des Inhalts und Kettenkopf stehen zusätzlich maschinenlesbar in den
Schlüsselwörtern des PDFs (`keywords`, `read_anchor`, #19). Die Signatur deckt sie mit ab; so
vergleicht der Prüfknopf die Datenbank mit dem, was signiert wurde, nicht mit Spalten, die man
zusammen mit der Kette neu berechnen könnte.

Das Format der Prüfsumme steht als eigenes Schlüsselwort dabei (`psagent-format`, #166, #219).
Fehlt es, stammt das Protokoll von vor #166 (Format 1). Ein eigenes Schlüsselwort statt eines
Präfixes in `psagent-inhalt`, damit ältere Signier-Tools (`signieren pruefen`) die Werte weiter
lesen.

Befundfotos (#219, Felix, 27.12.2026): Das Protokoll nennt nur ihre Prüfsummen und bildet sie
nicht ab. Ein Bild im signierten PDF ließe sich nie mehr löschen, auch wenn eine Person darauf ist.

Prüfpunkte (#235): Das Protokoll nennt jeden Punkt im Wortlaut der Prüfung, mit Antwort
und Kommentar.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import typst
from django.conf import settings
from django.utils import timezone
from pyhanko.pdf_utils import generic
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign.fields import SigFieldSpec, append_signature_field

from accounts.models import Qualification
from core.chain import Head
from inspections.models import (
    CheckState,
    InspectionRound,
    Outcome,
    ResultCheck,
    ResultPhoto,
)

TEMPLATE = Path(settings.BASE_DIR) / "templates" / "typst" / "pruefprotokoll.typ"
# Format der Prüfsumme des Inhalts (`services.round_content`). 1: vor #166, mit Teilname, EI und
# Name des Prüfers; 2: nur Spalten, die nie geändert werden; 3: wie 2, dazu die Befundfotos (#219);
# 4: wie 3, dazu die Antworten zu den Prüfpunkten (#235). Runden ohne Foto und ohne Prüfpunkte
# bleiben bei 2, ohne Prüfpunkte bei 3, damit ältere Berichte und Runden weiter gelten. Bei jeder
# Änderung hochzählen.
CONTENT_FORMAT = 2
PHOTO_CONTENT_FORMAT = 3
CHECK_CONTENT_FORMAT = 4
# Diese Formate rechnet PSAgent nach.
KNOWN_FORMATS = (CONTENT_FORMAT, PHOTO_CONTENT_FORMAT, CHECK_CONTENT_FORMAT)
SIGNATURE_FIELD = "Sachkundiger"
# Signaturfeld auf der letzten Seite (A4), in cm vom oberen linken Seitenrand.
FIELD_CM = {"left": 1.5, "top": 24.6, "width": 9.0, "height": 3.2}
PAGE_HEIGHT_CM = 29.7
POINTS_PER_CM = 72 / 2.54

# Wortlaut: Felix, 21.10.2026 (ohne „nach Gebrauchsanleitung des Herstellers“).
STATEMENT = (
    "Mit meiner Signatur bestätige ich als PSA-Sachkundige*r, die aufgeführten Teile geprüft "
    "zu haben. Die Signatur deckt dieses Protokoll und den genannten Kettenkopf ab."
)


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Anchor:
    """Die mitsignierten Werte eines Protokolls (#19)."""

    round_id: int
    content_sha256: str
    head: Head
    content_format: int = 1


def content_format(round_: InspectionRound) -> int:
    """Format der Prüfsumme dieser Runde, je nachdem, ob sie Prüfpunkte oder Befundfotos hat."""
    if ResultCheck.objects.filter(result__in=round_.current_results()).exists():
        return CHECK_CONTENT_FORMAT
    with_photos = ResultPhoto.objects.filter(result__in=round_.current_results()).exists()
    return PHOTO_CONTENT_FORMAT if with_photos else CONTENT_FORMAT


def keywords(
    round_id: int, *, content_sha256: str, head: Head, content_format: int = CONTENT_FORMAT
) -> list[str]:
    """Schlüsselwörter des PDFs, z. B. `psagent-kettenkopf:12:<SHA-256>`."""
    return [
        f"psagent-runde:{round_id}",
        f"psagent-inhalt:{content_sha256}",
        f"psagent-kettenkopf:{head}",
        f"psagent-format:{content_format}",
    ]


def read_keywords(pdf: bytes) -> dict[str, str]:
    """Die Schlüsselwörter des PDFs als Wertepaare; wirft bei einem unlesbaren PDF."""
    text = str(PdfFileReader(BytesIO(pdf)).trailer_view["/Info"].get("/Keywords", ""))
    return dict(item.strip().partition(":")[::2] for item in text.split(","))


def read_anchor(pdf: bytes) -> Anchor | None:
    """Liest die Werte aus den Schlüsselwörtern; `None`, wenn sie fehlen oder unlesbar sind."""
    try:
        values = read_keywords(pdf)
        content = values["psagent-inhalt"]
        anchor = Anchor(
            int(values["psagent-runde"]),
            content,
            Head.parse(values["psagent-kettenkopf"]),
            int(values.get("psagent-format", "1")),
        )
    except Exception:
        return None
    valid = _SHA256.match(content) and _SHA256.match(anchor.head.hash)
    return anchor if valid and anchor.content_format >= 1 else None


def _date(value: Any) -> str:
    return f"{value:%d.%m.%Y}" if value else "–"


def _moment(value: datetime) -> str:
    return f"{timezone.localtime(value):%d.%m.%Y %H:%M}"


def _text(value: Any) -> str:
    """Feldwert als Text; leer wird „–“ (wie `inventory.export.as_text`, ohne Ringimport)."""
    if value is None or value == "":
        return "–"
    return _date(value) if isinstance(value, date) else str(value)


def _checks(checks: list[ResultCheck]) -> list[dict[str, Any]]:
    """Antworten zu den Prüfpunkten (#235), je Liste mit Name und Fassung."""
    groups: dict[int, dict[str, Any]] = {}
    for check in checks:
        source = check.source
        group = groups.setdefault(
            source.pk, {"title": f"{source.label}, Fassung {source.number}", "rows": []}
        )
        group["rows"].append([check.text, CheckState(check.state).label, check.comment])
    return list(groups.values())


def payload(
    round_: InspectionRound,
    *,
    head: Head,
    closed_at: datetime,
    content_sha256: str,
    note: str = "",
) -> dict[str, Any]:
    """Alle Werte für die Vorlage als Text."""
    expert = round_.inspector
    assert expert is not None  # noqa: S101 – nur Runden mit Konto bekommen ein Protokoll
    qualification = (
        Qualification.valid_at(closed_at).filter(user=expert).order_by("-valid_until").first()
    )
    parts = []
    results = (
        round_.current_results().select_related("part").prefetch_related("photos", "checks__source")
    )
    for result in results.order_by("part__name", "pk"):
        part = result.part
        parts.append(
            {
                "name": part.name,
                "system": part.kind == "system",
                "outcome": Outcome(result.outcome).label,
                "comment": result.comment or "–",
                "next_due": _date(result.next_due),
                "checks": _checks(list(result.checks.all())),
                "photos": [photo.sha256 for photo in result.photos.all()],
                "components": [
                    [
                        str(component.position),
                        _text(component.ei),
                        _text(component.manufacturer),
                        _text(component.model_name),
                        _text(component.year_of_manufacture),
                        _text(component.serial_number),
                    ]
                    for component in part.components.order_by("position")
                ],
            }
        )
    return {
        "title": f"Prüfprotokoll Runde {round_.pk}",
        "club": settings.PSAGENT_CLUB_NAME or "–",
        "round": str(round_.pk),
        "expert": expert.get_full_name() or expert.get_username(),
        "stamp": expert.stamp.splitlines(),
        "qualification_until": _date(qualification.valid_until if qualification else None),
        "started": _moment(round_.started_at),
        "closed": _moment(closed_at),
        # Nacherfassung aus dem Notbetrieb (#80): Prüfdatum vom Papier und Herkunft.
        "performed": _date(timezone.localtime(round_.performed_at).date())
        if round_.performed_at
        else "",
        "note": note,
        "parts": parts,
        "content_sha256": content_sha256,
        "chain_seq": str(head.seq),
        "chain_hash": head.hash,
        "keywords": keywords(
            round_.pk,
            content_sha256=content_sha256,
            head=head,
            content_format=content_format(round_),
        ),
        "statement": STATEMENT,
        "field": FIELD_CM,
    }


def field_box() -> tuple[int, int, int, int]:
    """Signaturfeld in PDF-Punkten (Ursprung unten links): links, unten, rechts, oben."""
    left = FIELD_CM["left"] * POINTS_PER_CM
    top = (PAGE_HEIGHT_CM - FIELD_CM["top"]) * POINTS_PER_CM
    return (
        round(left),
        round(top - FIELD_CM["height"] * POINTS_PER_CM),
        round(left + FIELD_CM["width"] * POINTS_PER_CM),
        round(top),
    )


def with_signature_field(pdf: bytes) -> bytes:
    """Hängt das leere Signaturfeld unten auf der letzten Seite an (Protokoll, Siegel #223)."""
    writer = IncrementalPdfFileWriter(BytesIO(pdf))
    append_signature_field(
        writer, SigFieldSpec(sig_field_name=SIGNATURE_FIELD, on_page=-1, box=field_box())
    )
    # Wie nach dem Signieren (SignaturesExist | AppendOnly): Sonst ändert schon das Signieren
    # das Formular über das Ausfüllen hinaus, und die Prüfung beim Hochladen (#38) lehnt ab.
    form = writer.root["/AcroForm"]
    form["/SigFlags"] = generic.NumberObject(3)  # type: ignore[no-untyped-call]
    writer.update_container(form)
    out = BytesIO()
    writer.write(out)  # type: ignore[no-untyped-call]
    return out.getvalue()


def render(
    round_: InspectionRound,
    *,
    head: Head,
    closed_at: datetime,
    content_sha256: str,
    note: str = "",
) -> bytes:
    """Setzt das Protokoll und hängt das leere Signaturfeld an."""
    data = json.dumps(
        payload(round_, head=head, closed_at=closed_at, content_sha256=content_sha256, note=note)
    )
    pdf = typst.compile(TEMPLATE, format="pdf", sys_inputs={"data": data})
    assert isinstance(pdf, bytes)  # noqa: S101 – ein Dokument, eine Datei
    return with_signature_field(pdf)


def sha256(pdf: bytes) -> str:
    return hashlib.sha256(pdf).hexdigest()


def filename(round_: InspectionRound) -> str:
    return f"Pruefprotokoll_Runde_{round_.pk}.pdf"
