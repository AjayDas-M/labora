import secrets

from django.conf import settings
from django.db import models
from django.db.models import Q

from accounts.models import Department, Subject, User

LANGUAGE_CHOICES = [
    ("c", "C"),
    ("cpp", "C++"),
    ("java", "Java"),
    ("python", "Python"),
    ("javascript", "JavaScript"),
]


class ClassroomAssignment(models.Model):
    class Role(models.TextChoices):
        STUDENT = "student", "Student"
        TEACHER = "teacher", "Teacher"

    classroom = models.ForeignKey("Classroom", on_delete=models.CASCADE, related_name="assignments")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="classroom_assignments")
    role = models.CharField(max_length=10, choices=Role.choices)

    class Meta:
        unique_together = [("classroom", "user", "role")]
        ordering = ["classroom", "role", "user__username"]

    def __str__(self):
        return f"{self.classroom.course_code} – {self.user} ({self.role})"


class Classroom(models.Model):
    """Faculty-managed classroom grouping a course/subject, programme/batch, and enrolled students."""

    name = models.CharField(max_length=200)
    course_code = models.CharField(max_length=30)
    subject_name = models.CharField(max_length=200)
    programme = models.ForeignKey(
        Department, null=True, blank=True, on_delete=models.SET_NULL, related_name="classrooms"
    )
    programme_code = models.CharField(max_length=30, blank=True)
    batch = models.CharField(max_length=80, blank=True)
    join_code = models.CharField(max_length=12, unique=True)
    subject = models.ForeignKey(
        Subject, null=True, blank=True, on_delete=models.SET_NULL, related_name="classrooms"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="created_classrooms"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def teachers(self):
        """Users assigned as teachers for this classroom."""
        return User.objects.filter(
            classroom_assignments__classroom=self,
            classroom_assignments__role=ClassroomAssignment.Role.TEACHER,
        )

    @property
    def students(self):
        """Users assigned as students for this classroom."""
        return User.objects.filter(
            classroom_assignments__classroom=self,
            classroom_assignments__role=ClassroomAssignment.Role.STUDENT,
        )

    def add_teacher(self, user):
        ClassroomAssignment.objects.get_or_create(classroom=self, user=user, role=ClassroomAssignment.Role.TEACHER)

    def add_student(self, user):
        ClassroomAssignment.objects.get_or_create(classroom=self, user=user, role=ClassroomAssignment.Role.STUDENT)

    def remove_teacher(self, user):
        ClassroomAssignment.objects.filter(classroom=self, user=user, role=ClassroomAssignment.Role.TEACHER).delete()

    def remove_student(self, user):
        ClassroomAssignment.objects.filter(classroom=self, user=user, role=ClassroomAssignment.Role.STUDENT).delete()

    def clear_teachers(self):
        ClassroomAssignment.objects.filter(classroom=self, role=ClassroomAssignment.Role.TEACHER).delete()

    def clear_students(self):
        ClassroomAssignment.objects.filter(classroom=self, role=ClassroomAssignment.Role.STUDENT).delete()

    class Meta:
        ordering = ["-created_at", "course_code", "name"]

    @classmethod
    def generate_join_code(cls) -> str:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        for _ in range(50):
            code = "".join(secrets.choice(alphabet) for _ in range(6))
            if not cls.objects.filter(join_code=code).exists():
                return code
        return secrets.token_hex(3).upper()

    def __str__(self):
        return f"{self.course_code} - {self.name}"


class Practical(models.Model):
    subject = models.ForeignKey(Subject, null=True, blank=True, on_delete=models.CASCADE, related_name="practicals")
    classroom = models.ForeignKey(Classroom, null=True, blank=True, on_delete=models.CASCADE, related_name="practicals")
    experiment_no = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    aim = models.TextField(blank=True, help_text="Printed in the lab record.")
    question = models.TextField(blank=True, help_text="Problem statement shown to the student in the workspace.")
    constraints = models.TextField(blank=True)
    language = models.CharField(max_length=20, choices=LANGUAGE_CHOICES, default="python")
    starter_code = models.TextField(blank=True)
    expected_structure = models.TextField(blank=True)
    sample_input = models.TextField(blank=True)
    sample_output = models.TextField(blank=True)
    extra_instructions = models.TextField(blank=True)
    time_limit = models.FloatField(default=2.0)
    memory_limit = models.PositiveIntegerField(default=256)
    comparison_mode = models.CharField(max_length=20, default="trim")
    submission_instructions = models.TextField(blank=True)
    submission_type = models.CharField(max_length=20, default="code_output")
    max_marks = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    evaluation_criteria = models.JSONField(default=list, blank=True)
    required_details = models.JSONField(default=list, blank=True)
    restricted = models.BooleanField(default=True, help_text="Block external paste / drag-drop and log activity.")
    require_secure_browser = models.BooleanField(
        default=False, help_text="Workspace only opens inside the LABORA Secure Browser."
    )
    is_published = models.BooleanField(default=True)
    due_date = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="created_practicals"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["experiment_no", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["classroom", "experiment_no"],
                condition=Q(classroom__isnull=False),
                name="uniq_practical_classroom_exp",
            ),
            models.UniqueConstraint(
                fields=["subject", "experiment_no"],
                condition=Q(classroom__isnull=True, subject__isnull=False),
                name="uniq_practical_subject_exp",
            ),
        ]

    @property
    def effective_aim(self) -> str:
        return self.aim or self.question

    def __str__(self):
        prefix = self.classroom.course_code if self.classroom else (self.subject.code if self.subject else "LAB")
        return f"{prefix} Exp {self.experiment_no}: {self.title}"


class PracticalTestCase(models.Model):
    practical = models.ForeignKey(Practical, on_delete=models.CASCADE, related_name="test_cases")
    order = models.PositiveIntegerField(default=1)
    input_data = models.TextField(blank=True)
    expected_output = models.TextField(blank=True)
    is_hidden = models.BooleanField(default=False)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return f"{self.practical} TC#{self.order} ({'hidden' if self.is_hidden else 'visible'})"


class Submission(models.Model):
    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "In progress"
        SUBMITTED = "submitted", "Submitted"
        CORRECTION = "correction", "Correction requested"
        APPROVED = "approved", "Approved"

    practical = models.ForeignKey(
        Practical, null=True, blank=True, on_delete=models.SET_NULL, related_name="submissions"
    )
    classroom = models.ForeignKey(
        Classroom, null=True, blank=True, on_delete=models.SET_NULL, related_name="submissions"
    )
    practical_title_snapshot = models.CharField(max_length=250, blank=True)
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="submissions")
    code = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_PROGRESS)
    result = models.TextField(blank=True, help_text="Result line printed in the record.")
    teacher_note = models.TextField(blank=True)
    marks_awarded = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    criteria_scores = models.JSONField(default=list, blank=True)
    test_results = models.JSONField(default=list, blank=True)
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

    @property
    def is_locked(self):
        return self.status in (self.Status.SUBMITTED, self.Status.APPROVED)

    def __str__(self):
        return f"{self.student} - {self.practical or self.practical_title_snapshot}"


class CodeVersion(models.Model):
    class Reason(models.TextChoices):
        AUTOSAVE = "autosave", "Autosave"
        RUN = "run", "Run"
        SUBMIT = "submit", "Submit"

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    code = models.TextField()
    reason = models.CharField(max_length=10, choices=Reason.choices)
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
    blocked = models.BooleanField(null=True, blank=True)
    origin = models.CharField(max_length=32, blank=True)
    session_id = models.CharField(max_length=64, blank=True)
    client_time = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    secure_browser = models.BooleanField(default=False)

    class Meta:
        ordering = ["created_at", "id"]


class Execution(models.Model):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="executions")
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

    @property
    def succeeded(self):
        return self.status == "Accepted"


# ---------------------------------------------------------------------------
# Section-wise Question Management
# ---------------------------------------------------------------------------
class ApprovalStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"


class QuestionSection(models.Model):
    """A named section (e.g. 'Section 1') belonging to a subject."""

    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="question_sections")
    section_number = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="created_sections"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Section-level approval (independent of question-level approval)
    status = models.CharField(max_length=10, choices=ApprovalStatus.choices, default=ApprovalStatus.PENDING)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_sections"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["subject", "section_number"]
        unique_together = [("subject", "section_number")]

    def __str__(self):
        return f"{self.subject.code} – Section {self.section_number}: {self.title}"

    @property
    def all_questions_approved(self):
        """True only when every question in this section is individually approved."""
        qs = self.questions.all()
        return qs.exists() and not qs.exclude(status=ApprovalStatus.APPROVED).exists()


class SectionQuestion(models.Model):
    """An individual question inside a QuestionSection."""

    section = models.ForeignKey(QuestionSection, on_delete=models.CASCADE, related_name="questions")
    question_no = models.PositiveIntegerField()
    text = models.TextField(help_text="Question body shown to students.")
    marks = models.PositiveIntegerField(default=0, blank=True)

    status = models.CharField(max_length=10, choices=ApprovalStatus.choices, default=ApprovalStatus.PENDING)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_questions"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["section", "question_no"]
        unique_together = [("section", "question_no")]

    def __str__(self):
        return f"{self.section} – Q{self.question_no}"
