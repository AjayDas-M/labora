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
    list_display = ("title", "subject", "experiment_no", "language", "restricted", "is_published")
    list_filter = ("language", "is_published", "subject")


@admin.register(PracticalTestCase)
class PracticalTestCaseAdmin(admin.ModelAdmin):
    list_display = ("practical", "test_case_no", "is_hidden", "is_active")
    list_filter = ("is_hidden", "is_active")


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = ("practical", "student", "status", "submitted_at", "approved_at", "approved_by")
    list_filter = ("status",)


admin.site.register(CodeVersion)
admin.site.register(ActivityEvent)
admin.site.register(Execution)


@admin.register(QuestionSection)
class QuestionSectionAdmin(admin.ModelAdmin):
    list_display = ("subject", "section_number", "title", "created_by", "created_at")
    list_filter = ("subject",)
    search_fields = ("title", "subject__code", "subject__name")


@admin.register(SectionQuestion)
class SectionQuestionAdmin(admin.ModelAdmin):
    list_display = ("section", "question_no", "created_at")
    list_filter = ("section__subject",)
    search_fields = ("text",)
