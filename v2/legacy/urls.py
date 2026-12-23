"""URLs zum übernommenen Altbestand (#223)."""

from django.urls import path

from legacy import views

app_name = "legacy"

urlpatterns = [
    path("siegel/", views.seal_page, name="seal"),
    path("siegel/vorlage/", views.seal_template, name="seal_template"),
    path("siegel/signieren/", views.seal_sign, name="seal_sign"),
    path("siegel/pdf/", views.seal_pdf, name="seal_pdf"),
]
