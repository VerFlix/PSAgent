"""PDFs mit Typst setzen, an einer Stelle für alle Vorlagen unter `templates/typst/`.

Werte gehen als JSON hinein und werden nur als Text gesetzt. Auf der Übungsinstanz (#226) bekommt
jede Seite oben das Band (`uebung.typ`), ohne dass die Vorlagen davon wissen. Was nach dem Druck
ausgeschnitten wird (Etiketten, Theke-Karte), trägt das Wort zusätzlich selbst: Dort fragt die
Vorlage `sys.inputs.uebung` ab.
"""

from pathlib import Path

import typst

from training import state


def compile_pdf(template: Path, data: str) -> bytes:
    inputs = {"data": data}
    if state.enabled():
        wrapped = (
            '#import "uebung.typ": uebung\n'
            "#show: uebung.with(sys.inputs.uebung)\n"
            f'#include "{template.name}"\n'
        ).encode()
        inputs["uebung"] = state.BAND
        # Die Typen von typst-py verlangen für `root` denselben Typ wie für die Quelle.
        result = typst.compile(  # type: ignore[call-overload]
            wrapped, root=template.parent, format="pdf", sys_inputs=inputs
        )
    else:
        result = typst.compile(template, format="pdf", sys_inputs=inputs)
    assert isinstance(result, bytes)  # noqa: S101 – ein Dokument, eine Datei
    return result
