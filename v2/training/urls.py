"""Adressen der Übungsinstanz (#226)."""

from django.urls import path

from training import views

app_name = "training"

urlpatterns = [
    path("", views.task_list, name="tasks"),
    path("mails/", views.mails, name="mails"),
]
