from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from accounts.models import Subject

LANGUAGE_CHOICES = [
    ("c", "C"),
    ("cpp", "C++"),
    ("java", "Java"),
    ("python", "Python"),
    ("javascript", "JavaScript"),
]


class Practical(models.Model):
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="practicals")
    experiment_no = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    question = models.TextField(blank=True, help_text="Problem statement shown to the student in the workspace.")
    language = models.CharField(max_length=20, choices=LANGUAGE_CHOICES, default="python")
    starter_code = models.TextField(blank=True)
    sample_input = models.TextField(blank=True)
    restricted = models.BooleanField(default=True, help_text="Block external paste / drag-drop and log activity.")
    require_secure_browser = models.BooleanField(
        default=False, help_text="Workspace only opens inside the LABORA Secure Browser."
    )
    is_published = models.BooleanField(default=True)
    due_date = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="created_practicals"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["experiment_no", "id"]
        unique_together = [("subject", "experiment_no")]

    @property
    def effective_aim(self) -> str:
        return self.question

    def __str__(self):
        return f"{self.subject.code} Exp {self.experiment_no}: {self.title}"


class PracticalTestCase(models.Model):
    practical = models.ForeignKey(Practical, on_delete=models.CASCADE, related_name="test_cases")
    test_case_no = models.PositiveIntegerField(default=1)
    input_data = models.TextField(blank=True)
    expected_output = models.TextField(blank=True)
    is_hidden = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["test_case_no", "id"]
        unique_together = [("practical", "test_case_no")]

    def __str__(self):
        return f"{self.practical} TC#{self.test_case_no} ({'hidden' if self.is_hidden else 'visible'})"


class Submission(models.Model):
    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "In progress"
        SUBMITTED = "submitted", "Submitted"
        CORRECTION = "correction", "Correction requested"
        APPROVED = "approved", "Approved"

    practical = models.ForeignKey(
        Practical, null=True, blank=True, on_delete=models.SET_NULL, related_name="submissions"
    )
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="submissions")
    code = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_PROGRESS)
    result = models.TextField(blank=True, help_text="Result line printed in the record.")
    teacher_note = models.TextField(blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_submissions"
    )
    # The execution whose real output goes into the lab record.
    record_execution = models.ForeignKey(
        "Execution", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["practical", "student"],
                condition=Q(practical__isnull=False),
                name="uniq_submission_practical_student",
            ),
        ]
        ordering = ["practical", "student__roll_no", "student__username"]

    def clean(self):
        super().clean()
        if self.record_execution_id and self.pk and self.record_execution.submission_id != self.pk:
            raise ValidationError({"record_execution": "Selected record execution must belong to this submission."})

    @property
    def is_locked(self):
        return self.status in (self.Status.SUBMITTED, self.Status.APPROVED)

    def __str__(self):
        return f"{self.student} - {self.practical or 'Archived Practical'}"


class CodeVersion(models.Model):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    code = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["submission", "number"]
        unique_together = [("submission", "number")]


class ActivityEvent(models.Model):
    class Kind(models.TextChoices):
        SESSION_START = "session_start", "Workspace opened"
        INSERT = "insert", "Typed / inserted"
        DELETE = "delete", "Deleted"
        INTERNAL_PASTE = "internal_paste", "Internal paste (allowed)"
        PASTE_BLOCKED = "paste_blocked", "External paste blocked"
        DROP_BLOCKED = "drop_blocked", "Drag-and-drop blocked"
        PASTE = "paste", "Paste attempt detected"
        COPY = "copy", "Copy attempt detected"
        CUT = "cut", "Cut attempt detected"
        RESTRICTED_KEY = "restricted_key", "Restricted shortcut pressed"
        CONTEXT_MENU = "context_menu", "Context menu opened"
        FOCUS_LOST = "focus_lost", "Left the window"
        FOCUS_BACK = "focus_back", "Returned to the window"
        FULLSCREEN_EXIT = "fullscreen_exit", "Exited fullscreen"
        SECURE_ALERT = "secure_alert", "Secure browser alert"
        RUN = "run", "Program executed"
        SUBMIT = "submit", "Submitted"

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=24, choices=Kind.choices)
    chars = models.IntegerField(default=0, help_text="Characters inserted/deleted, where relevant.")
    detail = models.JSONField(default=dict, blank=True)
    client_time = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    secure_browser = models.BooleanField(default=False)

    class Meta:
        ordering = ["created_at", "id"]


class Execution(models.Model):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="executions")
    test_case = models.ForeignKey(
        PracticalTestCase, null=True, blank=True, on_delete=models.SET_NULL, related_name="executions"
    )
    code = models.TextField()
    stdin = models.TextField(blank=True)
    stdout = models.TextField(blank=True)
    stderr = models.TextField(blank=True)
    compile_output = models.TextField(blank=True)
    status = models.CharField(max_length=60)
    time = models.CharField(max_length=20, blank=True)
    memory = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def clean(self):
        super().clean()
        if self.test_case_id and self.submission_id:
            sub_prac_id = self.submission.practical_id
            if sub_prac_id is None or self.test_case.practical_id != sub_prac_id:
                raise ValidationError({"test_case": "Test case must belong to the same practical as the submission."})

    @property
    def succeeded(self):
        return self.status == "Accepted"


# ---------------------------------------------------------------------------
# Section-wise Question Management
# ---------------------------------------------------------------------------
class QuestionSection(models.Model):
    """A named section (e.g. 'Section 1') belonging to a subject."""

    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="question_sections")
    section_number = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="created_sections"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["subject", "section_number"]
        unique_together = [("subject", "section_number")]

    def __str__(self):
        return f"{self.subject.code} – Section {self.section_number}: {self.title}"


class SectionQuestion(models.Model):
    """An individual question inside a QuestionSection."""

    section = models.ForeignKey(QuestionSection, on_delete=models.CASCADE, related_name="questions")
    question_no = models.PositiveIntegerField()
    text = models.TextField(help_text="Question body shown to students.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["section", "question_no"]
        unique_together = [("section", "question_no")]

    def __str__(self):
        return f"{self.section} – Q{self.question_no}"
