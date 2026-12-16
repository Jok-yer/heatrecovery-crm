from django.urls import path

from . import views

app_name = "orders"

urlpatterns = [
    path("customers/", views.customer_list, name="customer_list"),
    path("customers/new/", views.customer_edit, name="customer_create"),
    path("customers/<int:pk>/", views.customer_edit, name="customer_edit"),
]
