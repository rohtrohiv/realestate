from django.contrib import admin
from .models import (
    ExpenseUserRole, ExpenseReport, Expense,
    ExpenseAttachment, ExpenseComment, ExpenseAuditLog,
)


@admin.register(ExpenseUserRole)
class ExpenseUserRoleAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'all_properties', 'scoped_property_numbers')
    list_filter = ('role', 'all_properties')
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name')
    raw_id_fields = ('user',)


@admin.register(Expense)
class ExpenseAdmin(admin.ModelAdmin):
    list_display = ('expense_number', 'submitted_by', 'status', 'amount', 'category', 'property_name', 'expense_date')
    list_filter = ('status', 'category')
    search_fields = ('expense_number', 'submitted_by__username', 'submitted_by__email', 'description', 'property_name')
    raw_id_fields = ('submitted_by', 'reviewed_by', 'report')
    readonly_fields = ('expense_number', 'created_at', 'updated_at', 'submitted_at', 'reviewed_at')
    date_hierarchy = 'expense_date'


@admin.register(ExpenseReport)
class ExpenseReportAdmin(admin.ModelAdmin):
    list_display = ('report_number', 'submitted_by', 'status', 'total_amount', 'title', 'submitted_at')
    list_filter = ('status',)
    search_fields = ('report_number', 'submitted_by__username', 'title')
    raw_id_fields = ('submitted_by', 'reviewed_by')
    readonly_fields = ('report_number', 'created_at', 'updated_at', 'submitted_at', 'reviewed_at')


@admin.register(ExpenseAuditLog)
class ExpenseAuditLogAdmin(admin.ModelAdmin):
    list_display = ('actor', 'action', 'expense', 'report', 'created_at')
    list_filter = ('action',)
    search_fields = ('actor__username', 'expense__expense_number', 'report__report_number')
    readonly_fields = ('actor', 'expense', 'report', 'action', 'note', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


admin.site.register(ExpenseAttachment)
admin.site.register(ExpenseComment)
