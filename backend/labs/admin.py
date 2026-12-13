from django.contrib import admin

from .models import (
    ActivityEvent,
    CodeVersion,
    Execution,
    Practical,
    PracticalTestCase,
    QuestionSection,
    SectionQuestion,
    Submission,
)


@admin.register(Practical)
class PracticalAdmin(admin.ModelAdmin):
    list_display = ("subject", "experiment_no", "title", "language", "restricted", "require_secure_browser", "is_published")
    list_filter = ("subject", "language")


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = ("practical", "student", "status", "submitted_at", "approved_at")
    list_filter = ("status", "practical__subject")


admin.site.register(CodeVersion)
admin.site.register(ActivityEvent)
admin.site.register(Execution)


@admin.register(PracticalTestCase)
class PracticalTestCaseAdmin(admin.ModelAdmin):
    list_display = ("practical", "test_case_no", "is_hidden", "is_active", "created_at")
    list_filter = ("practical", "is_hidden", "is_active")


@admin.register(QuestionSection)
class QuestionSectionAdmin(admin.ModelAdmin):
    list_display = ("subject", "section_number", "title", "created_by", "created_at")
    list_filter = ("subject",)
    search_fields = ("title", "subject__code", "subject__name")


@admin.register(SectionQuestion)
class SectionQuestionAdmin(admin.ModelAdmin):
    list_display = ("section", "question_no", "marks")
    list_filter = ("section__subject",)
    search_fields = ("text",)
