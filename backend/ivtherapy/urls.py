from django.urls import path

from . import views

urlpatterns = [
    path("patients/<int:patient_id>/iv", views.IVOverviewView.as_view()),
    path("patients/<int:patient_id>/iv/sessions", views.IVSessionListView.as_view()),
    path("patients/<int:patient_id>/iv/sessions/<int:session_id>", views.IVSessionDetailView.as_view()),
]
