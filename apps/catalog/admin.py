"""Read-only admin for the catalog. The feed URL (a secret) has no admin at all."""

from django.contrib import admin

from .models import Brand, Category, ImportRun, Product


class ReadOnlyAdmin(admin.ModelAdmin):
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Product)
class ProductAdmin(ReadOnlyAdmin):
    list_display = ("name", "sku", "price", "available", "active")
    search_fields = ("name", "sku", "external_id")
    exclude = ("raw",)


@admin.register(Category)
class CategoryAdmin(ReadOnlyAdmin):
    list_display = ("name", "external_id", "parent", "active")


@admin.register(Brand)
class BrandAdmin(ReadOnlyAdmin):
    list_display = ("name",)


@admin.register(ImportRun)
class ImportRunAdmin(ReadOnlyAdmin):
    list_display = ("started_at", "kind", "status", "created", "updated", "deactivated")
