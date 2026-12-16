from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("settings/entities/", include("apps.entities.urls")),
    path("", include("apps.core.urls")),
]
