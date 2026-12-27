"""Hochgeladene Fotos aufbereiten: prüfen, aufrecht drehen, verkleinern, neu schreiben (#216).

Gespeichert wird nie die hochgeladene Datei, sondern ein neu geschriebenes JPEG. Aufnahmeort,
Gerät und Zeitpunkt (EXIF), Kommentare und angehängte Daten fallen dabei weg.
"""

from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps

# Größte hochgeladene Datei.
MAX_BYTES = 25 * 1024 * 1024
# Obergrenze je Foto, gelesen aus dem Dateikopf vor dem Entpacken (Schutz vor Pixelbomben).
# Handykameras liefern meist 12–50 Megapixel.
MAX_PIXELS = 60_000_000
# Längste Seite in Bildpunkten: Großansicht am Tablet und Vorschau in Listen.
LARGE = 1600
SMALL = 480
QUALITY = 82
# Nur diese Dateiarten; Pillow bekommt gar nicht erst die Wahl, etwas anderes zu lesen.
_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")
_FORMATS = ("JPEG", "PNG")


class ImageError(Exception):
    """Das Foto wird nicht angenommen. Die Meldung ist für die Oberfläche."""


@dataclass(frozen=True)
class PreparedPhoto:
    """Beide Fassungen als JPEG, ohne Metadaten."""

    large: bytes
    small: bytes


def _too_large(name: str, size: str = "") -> ImageError:
    return ImageError(f"{name} ist {size}zu groß (höchstens {MAX_PIXELS // 1_000_000} Megapixel).")


def _picture(image: Image.Image) -> Image.Image:
    """Verkleinert, aufrecht, auf weißem Grund; ein neues Bild ohne Angaben aus der Datei."""
    if image.mode not in ("RGB", "RGBA", "L"):
        image = image.convert("RGBA" if image.has_transparency_data else "RGB")
    image.thumbnail((LARGE, LARGE), Image.Resampling.LANCZOS)
    ImageOps.exif_transpose(image, in_place=True)
    picture = Image.new("RGB", image.size, "white")
    picture.paste(image, mask=image.getchannel("A") if image.mode == "RGBA" else None)
    return picture


def _jpeg(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, "JPEG", quality=QUALITY, optimize=True, progressive=True)
    return buffer.getvalue()


def prepare(content: bytes, name: str) -> PreparedPhoto:
    """Prüft ein Foto (JPEG, PNG) und gibt die große und die kleine Fassung zurück.

    `name` dient nur der Fehlermeldung.
    """
    if not content.startswith(_MAGIC):
        raise ImageError(f"{name} ist kein Foto (JPEG, PNG).")
    try:
        with Image.open(BytesIO(content), formats=_FORMATS) as image:  # liest nur den Kopf
            width, height = image.size
            if width * height > MAX_PIXELS:
                raise _too_large(name, f"mit {width} x {height} Bildpunkten ")
            picture = _picture(image)
    except ImageError:
        raise
    except Image.DecompressionBombError as error:
        raise _too_large(name) from error
    except Exception as error:
        # Beschädigte Dateien lösen in den Decodern sehr verschiedene Fehler aus.
        raise ImageError(f"{name} ließ sich nicht lesen; bitte neu aufnehmen.") from error
    small = picture.copy()
    small.thumbnail((SMALL, SMALL), Image.Resampling.LANCZOS)
    return PreparedPhoto(large=_jpeg(picture), small=_jpeg(small))
