from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import Group

from .audit import AuditSource, audit_context
from .models import AuditLog, User

# Roles live in User.role; Django groups are not used (see apps/core/permissions.py).
admin.site.unregister(Group)

ADMIN_REASON = "Зміна через адмінку"


class AuditedAdminMixin:
    """Every admin write runs inside audit_context(user=<owner>, source=manual)."""

    def changeform_view(self, request, *args, **kwargs):
        with audit_context(user=request.user, source=AuditSource.MANUAL, reason=ADMIN_REASON):
            return super().changeform_view(request, *args, **kwargs)

    def delete_view(self, request, *args, **kwargs):
        with audit_context(user=request.user, source=AuditSource.MANUAL, reason=ADMIN_REASON):
            return super().delete_view(request, *args, **kwargs)


@admin.register(User)
class UserAdmin(AuditedAdminMixin, DjangoUserAdmin):
    list_display = ("username", "first_name", "last_name", "role", "is_active", "last_login")
    list_filter = ("role", "is_active")
    actions = None  # no bulk delete: it would bypass the last-owner protection
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Особисті дані", {"fields": ("first_name", "last_name", "email")}),
        ("Доступ", {"fields": ("role", "is_active")}),
        ("Дати", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("username", "role", "password1", "password2"),
            },
        ),
    )
    readonly_fields = ("last_login", "date_joined")

    def has_delete_permission(self, request, obj=None):
        # Users are deactivated, never deleted: the journal keeps referring to them.
        return False

    def user_change_password(self, request, *args, **kwargs):
        with audit_context(user=request.user, source=AuditSource.MANUAL, reason=ADMIN_REASON):
            return super().user_change_password(request, *args, **kwargs)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("at", "content_type", "object_repr", "field", "user", "source", "reason")
    list_filter = ("source", "content_type", "field", "at")
    search_fields = ("object_repr", "object_id", "reason", "user__username")
    list_select_related = ("content_type", "user")
    date_hierarchy = "at"
    readonly_fields = [f.name for f in AuditLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
