"""AppConfig that swaps in the owner-only admin site. Must stay import-light (no models)."""

from django.contrib.admin.apps import AdminConfig


class CrmAdminConfig(AdminConfig):
    default_site = "apps.core.admin_site.CrmAdminSite"
