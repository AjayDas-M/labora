from django.contrib import admin

from .models import (
    ActivityEvent,
    Classroom,
    ClassroomAssignment,
    CodeVersion,
    Execution,
    Practical,
    PracticalTestCase,
    QuestionSection,
    SectionQuestion,
    Submission,
)


@admin.register(Classroom)
class ClassroomAdmin(admin.ModelAdmin):
    list_display = ("course_code", "name", "subject_name", "programme_code", "batch", "join_code", "created_by")
    search_fields = ("name", "course_code", "subject_name", "join_code")


@admin.register(ClassroomAssignment)
class ClassroomAssignmentAdmin(admin.ModelAdmin):
    list_display = ("classroom", "user", "role")
    list_filter = ("role", "classroom")
    search_fields = ("classroom__course_code", "classroom__name", "user__username", "user__email")


@admin.register(Practical)
class PracticalAdmin(admin.ModelAdmin):
    list_display = ("title", "classroom", "subject", "experiment_no", "language", "restricted", "is_published")
    list_filter = ("language", "is_published")


admin.site.register(PracticalTestCase)


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = ("practical", "student", "status", "marks_awarded", "submitted_at", "approved_at")
    list_filter = ("status",)


admin.site.register(CodeVersion)
admin.site.register(ActivityEvent)
admin.site.register(Execution)


@admin.register(QuestionSection)
class QuestionSectionAdmin(admin.ModelAdmin):
    list_display = ("subject", "section_number", "title", "status", "created_by", "approved_by", "created_at")
    list_filter = ("status", "subject")
    search_fields = ("title", "subject__code", "subject__name")


@admin.register(SectionQuestion)
class SectionQuestionAdmin(admin.ModelAdmin):
    list_display = ("section", "question_no", "marks", "status", "approved_by")
    list_filter = ("status", "section__subject")
    search_fields = ("text",)
