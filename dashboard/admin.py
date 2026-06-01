from django.contrib import admin
from .models import (
    ExpenseUserRole, ExpenseReport, Expense,
    ExpenseAttachment, ExpenseComment, ExpenseAuditLog,
    DailyFocusMeeting, DailyFocusSubmission, DailyFocusAttachment,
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


@admin.register(DailyFocusMeeting)
class DailyFocusMeetingAdmin(admin.ModelAdmin):
    list_display = ('meeting_date', 'subject', 'organizer_email', 'is_cancelled', 'intake_sent_at', 'agenda_patched_at')
    list_filter = ('is_cancelled', 'organizer_email')
    search_fields = ('event_id', 'subject', 'organizer_email')
    readonly_fields = ('event_id', 'created_at', 'updated_at')
    date_hierarchy = 'meeting_date'


@admin.register(DailyFocusSubmission)
class DailyFocusSubmissionAdmin(admin.ModelAdmin):
    list_display = ('attendee_email', 'meeting', 'attendee_role', 'submitted_at', 'auto_submitted_at', 'version')
    list_filter = ('attendee_role', 'priority_level')
    search_fields = ('attendee_email', 'attendee_name', 'token')
    readonly_fields = ('token', 'version')
    raw_id_fields = ('meeting',)


@admin.register(DailyFocusAttachment)
class DailyFocusAttachmentAdmin(admin.ModelAdmin):
    list_display = ('filename', 'submission', 'topic_key', 'entry_id', 'size_bytes', 'uploaded_at')
    list_filter = ('content_type', 'topic_key')
    search_fields = ('filename', 'entry_id')
    raw_id_fields = ('submission',)
    readonly_fields = ('uploaded_at',)
