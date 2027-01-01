"""URLs des Verleihs."""

from django.urls import path

from lending import overview, quick_check_views, views

app_name = "lending"

urlpatterns = [
    path("", overview.overview, name="overview"),
    path("kalender/", overview.calendar_view, name="calendar"),
    path("neu/", views.new_booking, name="new_booking"),
    path("neu/ausgabe/", views.checkout_new, name="checkout_new"),
    path("entleiher/suche/", views.borrower_search, name="borrower_search"),
    path("entleiher/neu/", views.borrower_create, name="borrower_create"),
    path("entleiher/<int:pk>/", views.borrower_status, name="borrower_status"),
    path("entleiher/<int:pk>/ausweis/", views.member_card, name="member_card"),
    path("<int:pk>/", views.booking_detail, name="booking_detail"),
    path("<int:pk>/ausgabe/", views.booking_checkout, name="booking_checkout"),
    path("<int:pk>/rueckgabe/", views.booking_return, name="booking_return"),
    path("<int:pk>/verlaengern/", views.booking_extend, name="booking_extend"),
    path("<int:pk>/stornieren/", views.booking_cancel, name="booking_cancel"),
    path("<int:pk>/quittung/", views.booking_receipt, name="booking_receipt"),
    path("<int:pk>/erinnerungen/", views.booking_reminders, name="booking_reminders"),
    path("erinnerungen/", views.reminder_switch, name="reminder_switch"),
    path("kurzkontrolle/", quick_check_views.quick_check_lists, name="quick_check_lists"),
    path("kurzkontrolle/<str:code>/", quick_check_views.quick_check_edit, name="quick_check_edit"),
    path(
        "kurzkontrolle/<str:code>/freigeben/",
        quick_check_views.quick_check_release,
        name="quick_check_release",
    ),
    path(
        "kurzkontrolle/<str:code>/verwerfen/",
        quick_check_views.quick_check_discard,
        name="quick_check_discard",
    ),
    path(
        "kurzkontrolle/bild/<int:pk>/klein/",
        quick_check_views.quick_check_image_small,
        name="quick_check_image_small",
    ),
    path(
        "kurzkontrolle/bild/<int:pk>/gross/",
        quick_check_views.quick_check_image_large,
        name="quick_check_image_large",
    ),
    path("sammelmail/", views.digest_settings, name="digest_settings"),
    path("verlaengerung/grenzen/", views.extension_limits, name="extension_limits"),
    path("sammelmail/testmail/", views.digest_test, name="digest_test"),
]
