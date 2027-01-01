"""Mails der Übungsinstanz (#226). Auf der echten Instanz bleibt die Tabelle leer."""

from django.db import models
from django.utils import timezone


class TrainingMail(models.Model):
    """Eine Mail, die PSAgent im Echtbetrieb verschickt hätte; sie verlässt den Server nie."""

    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    sender = models.TextField("Absender")
    recipients = models.JSONField("Empfänger", default=list)
    subject = models.TextField("Betreff")
    body = models.TextField("Text")

    class Meta:
        verbose_name = "Übungsmail"
        verbose_name_plural = "Übungsmails"
        ordering = ("-at", "-id")

    def __str__(self) -> str:
        return f"{self.subject} ({self.at:%d.%m.%Y %H:%M})"
