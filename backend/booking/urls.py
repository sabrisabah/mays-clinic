from django.urls import path
from . import views

urlpatterns = [
    path("public/config", views.PublicBookingConfigView.as_view()),
    path("public/requests", views.PublicBookingSubmitView.as_view()),
    path("public/proof", views.PublicProofUploadView.as_view()),

    path("staff/requests", views.StaffBookingListView.as_view()),
    path("staff/requests/<uuid:rid>", views.StaffBookingDetailView.as_view()),
    path("staff/requests/<uuid:rid>/proof", views.StaffBookingProofView.as_view()),
    path("staff/requests/<uuid:rid>/candidates", views.StaffBookingCandidatesView.as_view()),
    path("staff/requests/<uuid:rid>/action", views.StaffBookingActionView.as_view()),
    path("staff/notifications", views.StaffNotificationsView.as_view()),
    path("staff/settings", views.StaffBookingSettingsView.as_view()),
]
