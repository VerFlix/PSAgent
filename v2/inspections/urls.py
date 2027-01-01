"""URLs der PSA-Prüfung."""

from django.urls import path

from inspections import (
    checkpoint_views,
    digest_views,
    photo_views,
    report_views,
    round_views,
    views,
)

app_name = "inspections"

urlpatterns = [
    path("naechste/", views.next_due, name="next_due"),
    path("sammelmail/", digest_views.due_digest_settings, name="due_digest_settings"),
    path("sammelmail/testmail/", digest_views.due_digest_test, name="due_digest_test"),
    path("pruefpunkte/", checkpoint_views.checkpoint_lists, name="checkpoint_lists"),
    path("pruefpunkte/art/<str:code>/", checkpoint_views.kind_points, name="checkpoint_kind"),
    path("pruefpunkte/modell/<int:pk>/", checkpoint_views.model_points, name="checkpoint_model"),
    path("berichte/", report_views.report_list, name="reports"),
    path("berichte/<int:pk>/", report_views.report_detail, name="report_detail"),
    path("berichte/<int:pk>/pdf/", report_views.report_pdf, name="report_pdf"),
    path("berichte/<int:pk>/pruefen/", report_views.report_check, name="report_check"),
    path(
        "berichte/alt/<int:pk>/",
        report_views.legacy_report_detail,
        name="legacy_report_detail",
    ),
    path("runde/", round_views.round_mode, name="round_mode"),
    path("runde/beginnen/", round_views.round_start, name="round_start"),
    path("runde/teile/", round_views.parts_to_round, name="parts_to_round"),
    path("runde/teil/<int:part_pk>/", round_views.part_to_round, name="part_to_round"),
    path("runde/<int:pk>/scan/", round_views.round_scan, name="round_scan"),
    path(
        "runde/<int:pk>/teil/<int:part_pk>/ergebnis/",
        round_views.round_result,
        name="round_result",
    ),
    path("runde/<int:pk>/teil/<int:part_pk>/entfernen/", round_views.round_drop, name="round_drop"),
    path(
        "runde/<int:pk>/teil/<int:part_pk>/foto/",
        round_views.round_photo_add,
        name="round_photo_add",
    ),
    path(
        "runde/<int:pk>/foto/<int:photo_pk>/entfernen/",
        round_views.round_photo_remove,
        name="round_photo_remove",
    ),
    path("runde/foto/<int:pk>/klein.jpg", photo_views.round_photo_small, name="round_photo_small"),
    path("runde/foto/<int:pk>/gross.jpg", photo_views.round_photo_large, name="round_photo_large"),
    path("befundfoto/<int:pk>/", photo_views.result_photo, name="result_photo"),
    path(
        "befundfoto/<int:pk>/klein.jpg", photo_views.result_photo_small, name="result_photo_small"
    ),
    path(
        "befundfoto/<int:pk>/gross.jpg", photo_views.result_photo_large, name="result_photo_large"
    ),
    path(
        "befundfoto/<int:pk>/loeschen/", photo_views.result_photo_erase, name="result_photo_erase"
    ),
    path("runde/<int:pk>/abschliessen/", round_views.round_close, name="round_close"),
    path("runde/<int:pk>/abbrechen/", round_views.round_cancel, name="round_cancel"),
    path("runde/<int:pk>/protokoll/", round_views.round_protocol, name="round_protocol"),
    path("runde/<int:pk>/signieren/", round_views.round_sign, name="round_sign"),
]
