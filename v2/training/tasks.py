"""Übungsaufgaben je Rolle (#226).

Jede Aufgabe nennt die Seite, auf der sie beginnt. Ein Test prüft, dass die Rolle diese Seite öffnen
darf und dass die frisch zurückgesetzte Übung das passende Material enthält. Ändert sich ein
Ablauf, gehört die Aufgabe hier angepasst.
"""

from dataclasses import dataclass

from accounts.models import Role, User


@dataclass(frozen=True)
class Task:
    title: str
    steps: str
    view: str


TASKS: dict[Role, tuple[Task, ...]] = {
    Role.VIEWER: (
        Task(
            "Finde einen freien Klettergurt für das nächste Wochenende",
            "Zeitraum wählen und nach „Klettergurt“ suchen. Warum steht bei Ausleihen kein Name?",
            "inventory:part_list",
        ),
        Task(
            "Sieh nach, was bei der letzten Prüfung herauskam",
            "Einen Prüfbericht öffnen. Woran erkennst du Berichte aus dem Altbestand?",
            "inspections:reports",
        ),
    ),
    Role.LENDER: (
        Task(
            "Finde die überfällige Ausleihe",
            "Wer hat das Teil, und seit wann ist es überfällig? Verlängere die Ausleihe oder nimm "
            "sie zurück.",
            "lending:overview",
        ),
        Task(
            "Gib die Reservierung von heute aus",
            "Kurzkontrolle, Gebrauchsanleitung, Kontaktdaten und Unterschrift gehören dazu.",
            "lending:overview",
        ),
        Task(
            "Nimm ein beschädigtes Klettersteigset zurück",
            "Es ist heute fällig. Gib bei der Rücknahme den Schaden an. Danach ist das Teil "
            "gesperrt: Wohin kommt es?",
            "lending:overview",
        ),
        Task(
            "Reserviere zwei Klettergurte und einen Helm für nächste Woche",
            "Lege dafür eine erfundene Person an. Versuche auch ein Teil, das gesperrt ist.",
            "lending:new_booking",
        ),
        Task(
            "Lies die Quittung",
            "Nach Ausgabe oder Rückgabe per E-Mail senden. Hier landet sie unter „Übungsmails“.",
            "training:mails",
        ),
        Task(
            "Spiele einen Ausfall durch",
            "Notfallmappe öffnen, eine Ausgabe auf dem Papierformular festhalten und danach "
            "nacherfassen.",
            "emergency:index",
        ),
        Task(
            "Richte dir den Zugang zur Theke ein",
            "PIN setzen und QR-Karte drucken, am Theke-Gerät anmelden und eine Ausgabe, eine "
            "Rückgabe und „Schaden melden“ durchspielen.",
            "accounts:account",
        ),
    ),
    Role.TRAINER: (
        Task(
            "Lege ein neues Seil an und drucke sein Etikett",
            "Warum lässt es sich noch nicht verleihen?",
            "inventory:product_create",
        ),
        Task(
            "Lege fünf gleiche Karabiner als Serie an",
            "Hersteller und Modell einmal angeben, die EIs schlägt PSAgent vor.",
            "inventory:series_create",
        ),
        Task(
            "Führe zwei Schreibweisen desselben Herstellers zusammen",
            "Der Import hat „Muster Alpin“ in mehreren Schreibweisen übernommen.",
            "inventory:model_list",
        ),
        Task(
            "Trage bei einem Klettergurt Größe und Foto nach",
            "Das Altsystem kannte beides nicht. Kein echtes Foto einer Person verwenden.",
            "inventory:part_list",
        ),
    ),
    Role.PPE_EXPERT: (
        Task(
            "Signiere das Import-Siegel",
            "Vorher die Prüfsummen mit dem Importbericht vergleichen.",
            "legacy:seal",
        ),
        Task(
            "Prüfe drei fällige Teile und signiere die Runde",
            "Eines ist in Ordnung, eines hat einen Mangel, eines wird ausgesondert. Ab wann "
            "wirken die Ergebnisse?",
            "inspections:next_due",
        ),
        Task(
            "Gib ein neues Teil frei",
            "Status „neu, nicht freigegeben“ suchen und in die Prüfungsrunde legen.",
            "inventory:part_list",
        ),
        Task(
            "Entsperre ein gesperrtes Teil",
            "Erst den Grund der Sperre lesen. Welcher Kommentar hilft später weiter?",
            "inventory:part_list",
        ),
    ),
    Role.ADMIN: (
        Task(
            "Lege ein Konto für eine erfundene Person an",
            "Einrichtungslink übergeben, danach die Rolle ändern und das Konto deaktivieren.",
            "accounts:users",
        ),
        Task(
            "Schalte die Sammelmail zu überfälligen Ausleihen ein",
            "Nur Adressen mit @example.org eintragen, Testmail senden und unter „Übungsmails“ "
            "lesen.",
            "lending:digest_settings",
        ),
        Task(
            "Setze und löse eine Löschsperre",
            "Was würde der nächste Lauf löschen?",
            "privacy:index",
        ),
    ),
}


def for_user(user: User) -> list[tuple[str, tuple[Task, ...]]]:
    """Erst die Aufgaben der eigenen Rolle, dann die darunter; an der Theke bis Verleiher."""
    return [(role.label, TASKS[role]) for role in Role if user.has_role(role)]
