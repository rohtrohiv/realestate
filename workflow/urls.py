from django.urls import path

from . import views

app_name = "workflow"

urlpatterns = [
    path("approve/<str:token>/", views.approve, name="approve"),
    path("reject/<str:token>/", views.reject, name="reject"),
    path("reject/<str:token>/submit/", views.reject_submit, name="reject_submit"),
]
