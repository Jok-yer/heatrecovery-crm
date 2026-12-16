from django.urls import path

from . import views

app_name = "catalog"

urlpatterns = [
    path("", views.product_list, name="product_list"),
    path("products/<int:pk>/", views.product_detail, name="product_detail"),
    path("products/<int:pk>/cost/", views.product_cost_edit, name="product_cost_edit"),
    path("settings/", views.catalog_settings, name="settings"),
    path("settings/import/", views.import_start, name="import_start"),
    path("settings/import/status/", views.import_status, name="import_status"),
    path("costs/", views.cost_import, name="cost_import"),
    path("runs/<int:pk>/", views.run_detail, name="run_detail"),
]
