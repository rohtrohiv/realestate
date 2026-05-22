from django.contrib import admin

from .models import (
    AccountingConversation,
    AccountingMessage,
    AccountingUserRole,
)


@admin.register(AccountingUserRole)
class AccountingUserRoleAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "created_at")
    list_filter = ("role",)
    search_fields = ("user__username", "user__email", "user__first_name", "user__last_name")
    autocomplete_fields = ("user",)


@admin.register(AccountingConversation)
class AccountingConversationAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "title", "created_at", "updated_at")
    list_filter = ("created_at",)
    search_fields = ("title", "user__username", "user__email")
    readonly_fields = ("user", "title", "created_at", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(AccountingMessage)
class AccountingMessageAdmin(admin.ModelAdmin):
    list_display = (
        "id", "conversation", "role", "created_at",
        "input_tokens", "output_tokens",
        "cache_read_tokens", "cache_creation_tokens",
    )
    list_filter = ("role", "created_at")
    search_fields = ("content",)
    readonly_fields = (
        "conversation", "role", "content",
        "input_tokens", "output_tokens",
        "cache_read_tokens", "cache_creation_tokens",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
