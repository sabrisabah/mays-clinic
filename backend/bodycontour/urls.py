from django.urls import path

from . import views

urlpatterns = [
    path("patients/<int:patient_id>/contour", views.ContourOverviewView.as_view()),
    path("patients/<int:patient_id>/contour/plan", views.ContourPlanView.as_view()),
    path("patients/<int:patient_id>/contour/sessions", views.ContourSessionListView.as_view()),
    path("patients/<int:patient_id>/contour/sessions/<int:session_id>", views.ContourSessionDetailView.as_view()),
]
