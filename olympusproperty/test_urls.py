"""Minimal URLconf used only by the test settings.

The production URLconf pulls in ``dashboard.urls``, ``workflow.urls``, and
``mypipeline.urls`` which import models that don't work under the SQLite test
DB. For tests we only need /accounting/ and Django's auth login route.
"""
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path


urlpatterns = [
    path('admin/', admin.site.urls),
    path('login/', auth_views.LoginView.as_view(), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('accounting/', include('accounting.urls')),
]
