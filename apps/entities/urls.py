from django.urls import path

from . import views

app_name = "entities"

urlpatterns = [
    path("", views.entity_list, name="list"),
    path("new/", views.entity_edit, name="create"),
    path("<int:pk>/", views.entity_edit, name="edit"),
    path("<int:pk>/kasa/", views.kasa_settings, name="kasa"),
    path("<int:pk>/novaposhta/", views.novaposhta_settings, name="novaposhta"),
    path(
        "<int:pk>/novaposhta/sender/",
        views.select_sender,
        name="novaposhta_select_sender",
    ),
    *[
        p
        for kind in ("kasa", "novaposhta")
        for p in (
            path(
                f"<int:pk>/{kind}/check/",
                views.check_connection,
                {"kind": kind},
                name=f"{kind}_check",
            ),
            path(
                f"<int:pk>/{kind}/check/status/",
                views.check_status,
                {"kind": kind},
                name=f"{kind}_check_status",
            ),
        )
    ],
]
