"""URLs der Inventur."""

from django.urls import path

from stocktake import supplement_views, views

app_name = "stocktake"

urlpatterns = [
    path("", views.index, name="index"),
    path("beginnen/", views.start, name="start"),
    path("ohne-groesse/", supplement_views.sizes, name="sizes"),
    path("groesse/<int:component_pk>/", supplement_views.size, name="size"),
    path("etikett/<int:part_pk>/", supplement_views.label, name="label"),
    path("etiketten/gedruckt/", supplement_views.labels_printed, name="labels_printed"),
    path("<int:pk>/", views.scan_page, name="scan_page"),
    path("<int:pk>/scan/", views.scan, name="scan"),
    path("<int:pk>/ergebnis/", views.result, name="result"),
    path("<int:pk>/abschliessen/", views.close, name="close"),
    path("<int:pk>/protokoll.pdf", views.protocol, name="protocol"),
    path("<int:pk>/abbrechen/", views.cancel, name="cancel"),
]
