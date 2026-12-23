"""Fotos aufbereiten (#216): prüfen, drehen, verkleinern, Metadaten entfernen.

Alle Bilder sind künstlich erzeugte Farbflächen.
"""

from io import BytesIO

import pytest
from PIL import Image

from core import images
from tests.helpers import make_photo

ORIENTATION = 0x0112
GPS = 0x8825


def opened(content: bytes) -> Image.Image:
    image = Image.open(BytesIO(content))
    image.load()
    return image


def close(pixel: object, expected: tuple[int, int, int]) -> bool:
    """JPEG verändert Farben leicht."""
    assert isinstance(pixel, tuple)
    return all(abs(a - b) <= 12 for a, b in zip(pixel, expected, strict=True))


def exif(orientation: int = 1) -> Image.Exif:
    data = Image.Exif()
    data[ORIENTATION] = orientation
    data[0x010F] = "Testkamera"
    data.get_ifd(GPS).update({1: "N", 2: (49.0, 24.0, 0.0), 3: "E", 4: (8.0, 40.0, 0.0)})
    return data


def test_large_and_small_version() -> None:
    photo = images.prepare(make_photo(size=(4000, 3000)), "foto.jpg")

    assert opened(photo.large).size == (images.LARGE, images.LARGE * 3 // 4)
    assert opened(photo.small).size == (images.SMALL, images.SMALL * 3 // 4)
    assert {opened(photo.large).format, opened(photo.small).format} == {"JPEG"}


def test_small_image_is_not_enlarged() -> None:
    photo = images.prepare(make_photo(size=(200, 100)), "foto.jpg")

    assert opened(photo.large).size == opened(photo.small).size == (200, 100)


def test_metadata_is_removed() -> None:
    """Aufnahmeort, Gerät und Kommentar stehen nicht im gespeicherten Bild."""
    content = make_photo(exif=exif(), comment=b"Kommentar der Kamera")
    before = opened(content)
    assert before.getexif().get_ifd(GPS) and b"Testkamera" in content  # Gegenprobe

    photo = images.prepare(content, "foto.jpg")

    for stored in (photo.large, photo.small):
        assert not opened(stored).getexif()
        assert "comment" not in opened(stored).info
        assert b"Testkamera" not in stored and b"Kommentar" not in stored


def test_appended_data_is_removed() -> None:
    """Hinter dem Bild angehängte Daten (z. B. ein ZIP oder HTML) werden nicht gespeichert."""
    photo = images.prepare(make_photo() + b"<script>alert(1)</script>", "foto.jpg")

    assert b"<script>" not in photo.large


def test_rotated_photo_is_stored_upright() -> None:
    """Handys speichern Hochformat oft quer mit einem Drehvermerk (hier 6: 90° im Uhrzeigersinn)."""
    source = Image.new("RGB", (400, 200), "red")
    source.paste("blue", (0, 0, 200, 200))  # links blau, nach dem Drehen oben blau
    buffer = BytesIO()
    source.save(buffer, "JPEG", exif=exif(orientation=6), quality=95)

    large = opened(images.prepare(buffer.getvalue(), "foto.jpg").large)

    assert large.size == (200, 400)
    assert close(large.getpixel((100, 50)), (0, 0, 255))
    assert close(large.getpixel((100, 350)), (255, 0, 0))


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_transparent_png_gets_white_background(mode: str) -> None:
    source = Image.new("RGBA", (50, 50), (0, 0, 0, 0)).convert(mode)
    buffer = BytesIO()
    source.save(buffer, "PNG", **({"transparency": 0} if mode == "P" else {}))

    large = opened(images.prepare(buffer.getvalue(), "foto.png").large)

    assert large.mode == "RGB"
    assert close(large.getpixel((25, 25)), (255, 255, 255))


@pytest.mark.parametrize("mode", ["L", "CMYK"])
def test_unusual_jpeg_modes(mode: str) -> None:
    color = 128 if mode == "L" else (0, 0, 0, 0)
    buffer = BytesIO()
    Image.new(mode, (50, 50), color).save(buffer, "JPEG")

    assert opened(images.prepare(buffer.getvalue(), "foto.jpg").large).mode == "RGB"


def test_phone_photo_with_several_images() -> None:
    """Manche Handys hängen an das JPEG weitere Bilder an (MPO); gespeichert wird das erste."""
    buffer = BytesIO()
    Image.new("RGB", (60, 40), "red").save(
        buffer, "MPO", save_all=True, append_images=[Image.new("RGB", (60, 40), "blue")]
    )
    assert opened(buffer.getvalue()).format == "MPO"

    large = opened(images.prepare(buffer.getvalue(), "foto.jpg").large)

    assert large.format == "JPEG"
    assert close(large.getpixel((30, 20)), (255, 0, 0))


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"%PDF-1.4 kein Foto",
        b"<html><body>kein Foto</body></html>",
        make_photo(kind="GIF"),
        make_photo(kind="WEBP"),
    ],
)
def test_other_file_types_are_rejected(content: bytes) -> None:
    with pytest.raises(images.ImageError, match=r"datei\.xyz ist kein Foto \(JPEG, PNG\)"):
        images.prepare(content, "datei.xyz")


@pytest.mark.parametrize("kind", ["JPEG", "PNG"])
def test_damaged_photo_is_rejected(kind: str) -> None:
    content = make_photo(kind=kind, size=(800, 600))

    for broken in (content[: len(content) // 2], content[:12]):
        with pytest.raises(images.ImageError, match="ließ sich nicht lesen"):
            images.prepare(broken, "foto")


def test_too_many_pixels_are_rejected_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pixelbombe: kleine Datei, riesiges Bild. Abgewiesen wird nach dem Dateikopf."""

    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("Bild wurde entpackt")

    content = make_photo(size=(9000, 8000), kind="PNG", mode="L", color="black")
    monkeypatch.setattr("PIL.ImageFile.ImageFile.load", fail)

    with pytest.raises(images.ImageError, match="9000 x 8000 Bildpunkten zu groß"):
        images.prepare(content, "foto.png")


def test_huge_header_is_rejected() -> None:
    """Weit über der Grenze bricht schon Pillow beim Öffnen ab; die Meldung bleibt verständlich."""
    content = bytearray(make_photo(kind="PNG", size=(10, 10)))
    content[16:24] = (60_000).to_bytes(4) + (60_000).to_bytes(4)
    import zlib

    content[29:33] = zlib.crc32(content[12:29]).to_bytes(4)

    with pytest.raises(images.ImageError, match="zu groß"):
        images.prepare(bytes(content), "foto.png")
