"""URLs der Stammdaten (Teile)."""

from django.urls import path

from inventory import catalog_views, damage_photo_views, decision_views, series_views, views

app_name = "inventory"

urlpatterns = [
    path("", views.part_list, name="part_list"),
    path("archiv/", views.part_archive, name="part_archive"),
    path("zu-entscheiden/", decision_views.decision_list, name="decisions"),
    path("<int:pk>/entscheiden/", decision_views.decision_save, name="decision_save"),
    path("neu/produkt/", views.product_create, name="product_create"),
    path("neu/system/", views.system_create, name="system_create"),
    path("neu/system/bauteilzeile/", views.system_component_row, name="system_component_row"),
    path("neu/serie/", series_views.series_create, name="series_create"),
    path("neu/serie/etiketten/", series_views.series_done, name="series_done"),
    path("gal-zuweisen/", views.gal_assign, name="gal_assign"),
    path("modelle/", catalog_views.model_list, name="model_list"),
    path("modelle/neu/", catalog_views.model_create, name="model_create"),
    path("modelle/zusammenfuehren/", catalog_views.model_merge, name="model_merge"),
    path("modelle/<int:pk>/", catalog_views.model_detail, name="model_detail"),
    path("modelle/<int:pk>/bearbeiten/", catalog_views.model_edit, name="model_edit"),
    path("modelle/<int:pk>/gal/", catalog_views.model_gal_add, name="model_gal_add"),
    path(
        "modelle/<int:pk>/gal/entfernen/", catalog_views.model_gal_remove, name="model_gal_remove"
    ),
    path("modelle/<int:pk>/loeschen/", catalog_views.model_delete, name="model_delete"),
    path("export/", views.part_export, name="part_export"),
    path("etiketten/", views.part_labels, name="part_labels"),
    path("gal/<int:pk>/", views.document_open, name="document_open"),
    path("foto/<int:pk>/klein.jpg", views.photo_small, name="photo_small"),
    path("foto/<int:pk>/gross.jpg", views.photo_large, name="photo_large"),
    path("sperr-sammelmail/", views.lock_digest_settings, name="lock_digest_settings"),
    path("sperr-sammelmail/sofort/", views.unsure_mail_settings, name="unsure_mail_settings"),
    path("sperr-sammelmail/testmail/", views.lock_digest_test, name="lock_digest_test"),
    path(
        "schadensfoto/entwurf/<int:pk>/klein.jpg",
        damage_photo_views.damage_draft_small,
        name="damage_draft_small",
    ),
    path(
        "schadensfoto/entwurf/<int:pk>/gross.jpg",
        damage_photo_views.damage_draft_large,
        name="damage_draft_large",
    ),
    path(
        "schadensfoto/entwurf/<int:pk>/entfernen/",
        damage_photo_views.damage_draft_remove,
        name="damage_draft_remove",
    ),
    path("schadensfoto/<int:pk>/", damage_photo_views.damage_photo, name="damage_photo"),
    path(
        "schadensfoto/<int:pk>/klein.jpg",
        damage_photo_views.damage_photo_small,
        name="damage_photo_small",
    ),
    path(
        "schadensfoto/<int:pk>/gross.jpg",
        damage_photo_views.damage_photo_large,
        name="damage_photo_large",
    ),
    path(
        "schadensfoto/<int:pk>/loeschen/",
        damage_photo_views.damage_photo_erase,
        name="damage_photo_erase",
    ),
    path("<int:pk>/", views.part_detail, name="part_detail"),
    path("<int:pk>/bearbeiten/", views.part_edit, name="part_edit"),
    path("<int:pk>/foto/", views.part_photo_save, name="part_photo_save"),
    path("<int:pk>/foto/loeschen/", views.part_photo_delete, name="part_photo_delete"),
    path("<int:pk>/schadensfoto/", damage_photo_views.damage_photo_add, name="damage_photo_add"),
    path("<int:pk>/sperren/", views.part_lock, name="part_lock"),
    path("<int:pk>/entsperren/", views.part_unlock, name="part_unlock"),
    path("<int:pk>/einsatzdokumentation.pdf", views.part_usage_log, name="part_usage_log"),
    path("<int:pk>/pd.pdf", views.part_data_sheet, name="part_data_sheet"),
    path("<int:pk>/haftungsausschluss.pdf", views.part_disclaimer, name="part_disclaimer"),
]
