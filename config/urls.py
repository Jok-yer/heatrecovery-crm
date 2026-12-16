from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("settings/entities/", include("apps.entities.urls")),
    path("catalog/", include("apps.catalog.urls")),
    path("", include("apps.orders.urls")),
    path("", include("apps.core.urls")),
]
