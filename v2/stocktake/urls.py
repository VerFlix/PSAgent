"""URLs der Inventur."""

from django.urls import path

from stocktake import views

app_name = "stocktake"

urlpatterns = [
    path("", views.index, name="index"),
    path("beginnen/", views.start, name="start"),
    path("<int:pk>/", views.scan_page, name="scan_page"),
    path("<int:pk>/scan/", views.scan, name="scan"),
    path("<int:pk>/ergebnis/", views.result, name="result"),
    path("<int:pk>/abbrechen/", views.cancel, name="cancel"),
]
