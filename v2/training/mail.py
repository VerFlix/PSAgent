"""Mail-Backend der Übungsinstanz (#226): legt jede Mail in die Ansicht „Übungsmails“.

`psagent/settings` trägt es bei `PSAGENT_TRAINING=1` fest ein, gleich was `PSAGENT_MAIL_BACKEND`
sagt. Es öffnet keine Verbindung nach außen. Ohne Übungseinstellung verweigert es den Dienst, damit
auf der echten Instanz keine Mail unbemerkt liegen bleibt.
"""

from collections.abc import Sequence

from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMessage
from django.core.mail.backends.base import BaseEmailBackend

from training import state
from training.models import TrainingMail


class TrainingMailBackend(BaseEmailBackend):
    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        if not state.enabled():
            raise ImproperlyConfigured("Dieses Mail-Backend gibt es nur auf der Übungsinstanz.")
        for message in email_messages:
            TrainingMail.objects.create(
                sender=message.from_email,
                recipients=message.recipients(),
                subject=str(message.subject),
                body=str(message.body),
            )
        return len(email_messages)
