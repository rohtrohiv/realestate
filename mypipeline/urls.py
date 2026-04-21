from django.urls import path

from . import views

app_name = "mypipeline"

urlpatterns = [
    path("", views.index, name="index"),
    path("upload/<uuid:draft_id>/", views.upload, name="upload"),
    path("refine/<uuid:draft_id>/", views.refine, name="refine"),
    path("promote/<uuid:draft_id>/", views.promote, name="promote"),
]
