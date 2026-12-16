"""Admin site open to owners only (capability ``access_admin``).

Managers and accountants never get admin access, so they cannot escalate roles there.
``is_staff`` is derived from the role as well; this check is the second line of defence.
"""

from django.contrib import admin

from .permissions import Capability, has_capability


class CrmAdminSite(admin.AdminSite):
    site_header = "Heatrecovery CRM — адміністрування"
    site_title = "Heatrecovery CRM"
    index_title = "Адміністрування"

    def has_permission(self, request):
        return has_capability(request.user, Capability.ACCESS_ADMIN)
