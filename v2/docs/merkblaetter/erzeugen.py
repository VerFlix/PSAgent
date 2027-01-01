"""Setzt die Merkblätter neu: `uv run python docs/merkblaetter/erzeugen.py` (in `v2/`)."""

from pathlib import Path

import typst

if __name__ == "__main__":
    for source in sorted(Path(__file__).parent.glob("*.typ")):
        if source.name != "vorlage.typ":
            typst.compile(source, output=source.with_suffix(".pdf"))
            print(source.with_suffix(".pdf"))
