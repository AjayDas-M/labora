from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone
import secrets


class Department(models.Model):
    name = models.CharField(max_length=120, unique=True)
    code = models.CharField(max_length=20, unique=True)
    record_template = models.FileField(
        upload_to="templates/programme/",
        null=True,
        blank=True,
        help_text="Common Word lab record template shared by all batches and subjects in this programme.",
    )
    template_uploaded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.code} - {self.name}"


class Batch(models.Model):
    name = models.CharField(max_length=50, help_text="e.g. 2025-27")
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name="batches")
    semester = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-name", "department__name"]
        unique_together = [("name", "department")]

    def __str__(self):
        return f"{self.department.code} - {self.name} (Sem {self.semester})"


class User(AbstractUser):
    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        TEACHER = "teacher", "Teacher"
        STUDENT = "student", "Student"

    class AccountStatus(models.TextChoices):
        PENDING_ACTIVATION = "pending_activation", "Pending Activation"
        ACTIVE = "active", "Active"
        INVITATION_EXPIRED = "invitation_expired", "Invitation Expired"
        DISABLED = "disabled", "Disabled"

    role = models.CharField(max_length=10, choices=Role.choices, default=Role.STUDENT)
    designation = models.CharField(max_length=120, blank=True, help_text="Faculty designation (e.g. Associate Professor).")
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL, related_name="users")
    roll_no = models.CharField(max_length=40, blank=True)
    semester = models.PositiveSmallIntegerField(null=True, blank=True)
    batch = models.ForeignKey(
        Batch, null=True, blank=True, on_delete=models.SET_NULL, related_name="users"
    )

    # Account activation fields
    status = models.CharField(
        max_length=20,
        choices=AccountStatus.choices,
        default=AccountStatus.PENDING_ACTIVATION,
    )
    activation_token = models.CharField(max_length=64, blank=True, default=None, unique=True, null=True)
    activation_token_expires = models.DateTimeField(null=True, blank=True)
    activation_token_used = models.BooleanField(default=False)

    # Password reset fields
    password_reset_token = models.CharField(max_length=64, blank=True, default=None, unique=True, null=True)
    password_reset_token_expires = models.DateTimeField(null=True, blank=True)
    password_reset_token_used = models.BooleanField(default=False)

    @property
    def role_label(self):
        if self.is_admin_role:
            return "Admin"
        if self.is_teacher:
            return "Faculty"
        return "Student"

    @property
    def is_admin_role(self):
        return self.role == self.Role.ADMIN or self.is_superuser

    @property
    def is_teacher(self):
        return self.role == self.Role.TEACHER

    @property
    def is_student(self):
        return self.role == self.Role.STUDENT

    def __str__(self):
        name = self.get_full_name() or self.username
        return f"{name} ({self.role})"

    def generate_activation_token(self, expires_hours=48):
        """Generate a secure, unique activation token."""
        self.activation_token = secrets.token_urlsafe(48)[:64]
        self.activation_token_expires = timezone.now() + timezone.timedelta(hours=expires_hours)
        self.activation_token_used = False
        self.status = self.AccountStatus.PENDING_ACTIVATION
        self.save(update_fields=["activation_token", "activation_token_expires", "activation_token_used", "status"])
        return self.activation_token

    def generate_password_reset_token(self, expires_hours=2):
        """Generate a secure, unique password reset token."""
        self.password_reset_token = secrets.token_urlsafe(48)[:64]
        self.password_reset_token_expires = timezone.now() + timezone.timedelta(hours=expires_hours)
        self.password_reset_token_used = False
        self.save(update_fields=["password_reset_token", "password_reset_token_expires", "password_reset_token_used"])
        return self.password_reset_token

    def verify_activation_token(self, token):
        """Verify the activation token and mark as used if valid."""
        if not self.activation_token or self.activation_token != token:
            return False
        if self.activation_token_used:
            return False
        if self.activation_token_expires and timezone.now() > self.activation_token_expires:
            self.status = self.AccountStatus.INVITATION_EXPIRED
            self.save(update_fields=["status"])
            return False
        return True

    def verify_password_reset_token(self, token):
        """Verify the password reset token and mark as used if valid."""
        if not self.password_reset_token or self.password_reset_token != token:
            return False
        if self.password_reset_token_used:
            return False
        if self.password_reset_token_expires and timezone.now() > self.password_reset_token_expires:
            return False
        return True

    def activate_account(self, password):
        """Activate the account with the given password."""
        self.set_password(password)
        self.status = self.AccountStatus.ACTIVE
        self.activation_token_used = True
        self.activation_token = None
        self.activation_token_expires = None
        self.is_active = True
        self.save(update_fields=["password", "status", "activation_token_used", "activation_token", "activation_token_expires", "is_active"])

    def reset_password(self, password):
        """Reset the password using a verified reset token."""
        self.set_password(password)
        self.password_reset_token_used = True
        self.password_reset_token = None
        self.password_reset_token_expires = None
        self.save(update_fields=["password", "password_reset_token_used", "password_reset_token", "password_reset_token_expires"])

    def resend_activation_invitation(self, expires_hours=48):
        """Generate a new activation token for resending invitation."""
        return self.generate_activation_token(expires_hours)

    def is_invitation_expired(self):
        """Check if the activation invitation has expired."""
        if self.status != self.AccountStatus.PENDING_ACTIVATION:
            return False
        if self.activation_token_expires and timezone.now() > self.activation_token_expires:
            self.status = self.AccountStatus.INVITATION_EXPIRED
            self.save(update_fields=["status"])
            return True
        return False


class SubjectAssignment(models.Model):
    class Role(models.TextChoices):
        STUDENT = "student", "Student"
        TEACHER = "teacher", "Teacher"

    subject = models.ForeignKey("Subject", on_delete=models.CASCADE, related_name="assignments")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="subject_assignments")
    role = models.CharField(max_length=10, choices=Role.choices)

    class Meta:
        unique_together = [("subject", "user", "role")]
        ordering = ["subject", "role", "user__username"]

    def __str__(self):
        return f"{self.subject.code} – {self.user} ({self.role})"


class Subject(models.Model):
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=30)
    semester = models.PositiveSmallIntegerField(default=1)
    academic_year = models.CharField(max_length=20, blank=True, help_text="e.g. 2026-27")
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name="subjects")
    batch_ref = models.ForeignKey(Batch, null=True, blank=True, on_delete=models.SET_NULL, related_name="subjects")

    @property
    def teachers(self):
        """Users assigned as teachers for this subject."""
        return User.objects.filter(
            subject_assignments__subject=self,
            subject_assignments__role=SubjectAssignment.Role.TEACHER,
        )

    @property
    def students(self):
        """Users assigned as students for this subject."""
        return User.objects.filter(
            subject_assignments__subject=self,
            subject_assignments__role=SubjectAssignment.Role.STUDENT,
        )

    def add_teacher(self, user):
        SubjectAssignment.objects.get_or_create(subject=self, user=user, role=SubjectAssignment.Role.TEACHER)

    def add_student(self, user):
        SubjectAssignment.objects.get_or_create(subject=self, user=user, role=SubjectAssignment.Role.STUDENT)

    def remove_teacher(self, user):
        SubjectAssignment.objects.filter(subject=self, user=user, role=SubjectAssignment.Role.TEACHER).delete()

    def remove_student(self, user):
        SubjectAssignment.objects.filter(subject=self, user=user, role=SubjectAssignment.Role.STUDENT).delete()

    def clear_teachers(self):
        SubjectAssignment.objects.filter(subject=self, role=SubjectAssignment.Role.TEACHER).delete()

    def clear_students(self):
        SubjectAssignment.objects.filter(subject=self, role=SubjectAssignment.Role.STUDENT).delete()

    class Meta:
        ordering = ["semester", "code"]
        unique_together = [("code", "academic_year")]

    def __str__(self):
        return f"{self.code} - {self.name}"


class CollegeSettings(models.Model):
    """Singleton holding the lab-record template configured by the admin."""

    college_name = models.CharField(max_length=200, default="Your College Name")
    college_address = models.CharField(max_length=300, blank=True)
    logo = models.ImageField(upload_to="logo/", null=True, blank=True)
    record_title = models.CharField(max_length=120, default="LABORATORY RECORD")
    record_footer = models.CharField(max_length=200, blank=True,
                                     default="Certified bonafide record of work done by the student.")
    students_secure_browser_only = models.BooleanField(
        default=False,
        help_text="If on, students can only sign in from the LABORA Secure Browser.",
    )
    record_template = models.FileField(
        upload_to="templates/record/",
        null=True, blank=True,
        help_text=(
            "Optional DOCX template for student practical lab records. "
            "Use Jinja2 placeholders: {{ college_name }}, {{ student_name }}, {{ roll_no }}, "
            "{{ subject_code }}, {{ subject_name }}, {{ semester }}, {{ academic_year }}, "
            "{{ batch }}, {{ department }}, {{ record_title }}. "
            "For experiments use {% for entry in entries %} ... {% endfor %} with "
            "{{ entry.experiment_no }}, {{ entry.title }}, {{ entry.date }}, {{ entry.aim }}, "
            "{{ entry.language }}, {{ entry.code }}, {{ entry.stdin }}, {{ entry.output }}, "
            "{{ entry.result }}, {{ entry.approved_by }}, {{ entry.approved_on }}."
        ),
    )
    section_template = models.FileField(
        upload_to="templates/section/",
        null=True, blank=True,
        help_text=(
            "Optional DOCX template for section question downloads. "
            "Use placeholders: {{ college_name }}, {{ subject_code }}, {{ subject_name }}, "
            "{{ section_number }}, {{ section_title }}, {{ section_description }}, "
            "{{ approved_by }}, {{ approved_at }}, {{ generated_at }}. "
            "For questions use {% for q in questions %} ... {% endfor %} with "
            "{{ q.question_no }}, {{ q.text }}, {{ q.marks }}."
        ),
    )

    class Meta:
        verbose_name_plural = "College settings"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return self.college_name
