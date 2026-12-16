"""Read-only admin for legal entities and their accounts.

Editing happens on the settings screens (/settings/entities/), which journal every change and
keep secrets write-only. Here secrets are excluded entirely: the admin shows only whether a
token/key is saved.
"""

from django.contrib import admin

from .models import KasaAccount, LegalEntity, NovaPoshtaAccount


class ReadOnlyAdmin(admin.ModelAdmin):
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LegalEntity)
class LegalEntityAdmin(ReadOnlyAdmin):
    list_display = (
        "name",
        "type",
        "edrpou_or_rnokpp",
        "vat_payer",
        "fop_group",
        "is_default",
        "active",
    )
    list_filter = ("type", "vat_payer", "active")
    search_fields = ("name", "edrpou_or_rnokpp")


@admin.register(KasaAccount)
class KasaAccountAdmin(ReadOnlyAdmin):
    list_display = (
        "legal_entity",
        "cash_register_id",
        "has_token",
        "test_mode",
        "last_check_status",
    )
    exclude = ("token",)

    @admin.display(boolean=True, description="токен збережено")
    def has_token(self, obj):
        return obj.has_token


@admin.register(NovaPoshtaAccount)
class NovaPoshtaAccountAdmin(ReadOnlyAdmin):
    list_display = ("legal_entity", "sender_description", "has_api_key", "last_check_status")
    exclude = ("api_key",)

    @admin.display(boolean=True, description="ключ збережено")
    def has_api_key(self, obj):
        return obj.has_api_key
