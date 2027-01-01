"""Theke als Web-App (#157): Manifest für „App installieren“ in Chrome.

Festlegung (Felix, 05.11.2026): kein Kiosk-Modus. Das Manifest lässt Chrome die Theke im Vollbild
öffnen, ohne Adress- und Tableiste; es bleibt Chrome, mit Kamera-Scan, Vereinsgeräte-Cookie und
Offline-Notfallmappe. Den Verweis darauf bekommen nur Theke-Geräte (`counter/_webapp.html`).
"""

from django.http import HttpRequest, JsonResponse
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.http import require_GET

from accounts.rights import public
from training import state as training

# Wie in `static/css/app.css` (`--accent`, `--bg`); ein Test vergleicht sie.
THEME_COLOR = "#0b6e4f"
TRAINING_COLOR = "#6a1b9a"  # wie in `static/css/uebung.css` (#226)
BACKGROUND_COLOR = "#f2f5f0"
# „maskable“: Android schneidet das Symbol selbst zu, z. B. rund.
ICONS = {"any": "icons/theke-{}.png", "maskable": "icons/theke-maskable-{}.png"}
SIZES = (192, 512)


@public
@require_GET
def manifest(request: HttpRequest) -> JsonResponse:
    """Das Manifest; öffentlich, weil Chrome es ohne Cookies lädt. Es enthält keine Daten."""
    start = reverse("counter:home")
    practice = training.enabled()
    data = {
        "id": start,
        "name": "PSAgent Theke (Übung)" if practice else "PSAgent Theke",
        "short_name": "Übung" if practice else "Theke",
        "lang": "de",
        "start_url": start,
        # Alles, nicht nur /theke/: Anmeldung und normale Ansichten liegen außerhalb, und dort
        # zeigte Chrome sonst wieder die Adressleiste.
        "scope": "/",
        "display": "fullscreen",
        "display_override": ["fullscreen", "standalone"],
        "theme_color": TRAINING_COLOR if practice else THEME_COLOR,
        "background_color": BACKGROUND_COLOR,
        "icons": [
            {
                "src": static(path.format(size)),
                "sizes": f"{size}x{size}",
                "type": "image/png",
                "purpose": purpose,
            }
            for purpose, path in ICONS.items()
            for size in SIZES
        ],
    }
    response = JsonResponse(data, content_type="application/manifest+json")
    response["Cache-Control"] = "no-cache"
    return response
