from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone
import secrets


class Department(models.Model):
    name = models.CharField(max_length=120, unique=True)
    code = models.CharField(max_length=20, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(Lower("code"), name="uniq_dept_code_ci"),
            models.UniqueConstraint(Lower("name"), name="uniq_dept_name_ci"),
        ]

    def __str__(self):
        return f"{self.code} - {self.name}"


class Batch(models.Model):
    name = models.CharField(max_length=50, help_text="e.g. 2025-27")
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name="batches")
    start_year = models.PositiveSmallIntegerField(null=True, blank=True)
    end_year = models.PositiveSmallIntegerField(null=True, blank=True)
    semester = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-name", "department__name"]
        unique_together = [("name", "department")]
        constraints = [
            models.CheckConstraint(condition=Q(semester__gte=1) & Q(semester__lte=10), name="chk_batch_semester_1_10"),
            models.CheckConstraint(
                condition=Q(start_year__isnull=True) | Q(end_year__isnull=True) | Q(end_year__gte=F("start_year")),
                name="chk_batch_year_range",
            ),
            models.UniqueConstraint("department", Lower("name"), name="uniq_batch_dept_name_ci"),
        ]

    def clean(self):
        super().clean()
        if self.semester is None or isinstance(self.semester, bool) or self.semester < 1 or self.semester > 10:
            raise ValidationError({"semester": "Semester must be an integer between 1 and 10."})
        for field_name in ("start_year", "end_year"):
            val = getattr(self, field_name)
            if val is not None:
                if isinstance(val, bool) or not isinstance(val, int) or val < 1900 or val > 2100:
                    raise ValidationError({field_name: "Year must be an integer between 1900 and 2100."})
        if self.start_year is not None and self.end_year is not None and self.end_year < self.start_year:
            raise ValidationError({"end_year": "End year must be greater than or equal to start year."})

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

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(Lower("username"), name="uniq_user_username_ci"),
            models.UniqueConstraint(Lower("email"), condition=~Q(email=""), name="uniq_user_email_ci"),
            models.UniqueConstraint(
                Lower("roll_no"),
                condition=Q(role="student") & ~Q(roll_no=""),
                name="uniq_student_roll_no_ci",
            ),
        ]

    def clean(self):
        super().clean()
        if self.batch_id and self.role != self.Role.STUDENT:
            raise ValidationError({"batch": "Only students can be assigned to an academic batch."})
        if self.batch_id and self.department_id and self.batch.department_id != self.department_id:
            self.department_id = self.batch.department_id

    def save(self, *args, **kwargs):
        if kwargs.get("update_fields") is None:
            if self.batch_id and self.role == self.Role.STUDENT:
                self.department_id = self.batch.department_id
            if not self.is_active:
                self.status = self.AccountStatus.DISABLED
            elif self.status == self.AccountStatus.DISABLED:
                self.is_active = False
        super().save(*args, **kwargs)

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


class SubjectMembership(models.Model):
    """Links teachers and students to subjects; the role comes from the User table."""

    subject = models.ForeignKey("Subject", on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="subject_memberships")

    class Meta:
        db_table = "accounts_subject_membership"
        unique_together = [("subject", "user")]
        ordering = ["subject", "user__username"]

    def __str__(self):
        return f"{self.subject.code} – {self.user} ({self.user.role})"


class Subject(models.Model):
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=30)
    semester = models.PositiveSmallIntegerField(default=1)
    academic_year = models.CharField(max_length=20, blank=True, help_text="e.g. 2026-27")
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name="subjects")

    @property
    def teachers(self):
        """Users assigned as teachers for this subject."""
        return User.objects.filter(
            subject_memberships__subject=self,
            role=User.Role.TEACHER,
        )

    @property
    def students(self):
        """Users enrolled as students for this subject."""
        return User.objects.filter(
            subject_memberships__subject=self,
            role=User.Role.STUDENT,
        )

    def _invalidate_membership_cache(self):
        cache = getattr(self, "_prefetched_objects_cache", None)
        if cache is not None:
            cache.pop("memberships", None)

    def add_teacher(self, user):
        SubjectMembership.objects.get_or_create(subject=self, user=user)
        self._invalidate_membership_cache()

    def add_student(self, user):
        SubjectMembership.objects.get_or_create(subject=self, user=user)
        self._invalidate_membership_cache()

    def remove_teacher(self, user):
        SubjectMembership.objects.filter(subject=self, user=user, user__role=User.Role.TEACHER).delete()
        self._invalidate_membership_cache()

    def remove_student(self, user):
        SubjectMembership.objects.filter(subject=self, user=user, user__role=User.Role.STUDENT).delete()
        self._invalidate_membership_cache()

    def clear_teachers(self):
        SubjectMembership.objects.filter(subject=self, user__role=User.Role.TEACHER).delete()
        self._invalidate_membership_cache()

    def clear_students(self):
        SubjectMembership.objects.filter(subject=self, user__role=User.Role.STUDENT).delete()
        self._invalidate_membership_cache()

    class Meta:
        ordering = ["semester", "code"]
        unique_together = [("code", "academic_year")]
        constraints = [
            models.CheckConstraint(condition=Q(semester__gte=1) & Q(semester__lte=10), name="chk_subject_semester_1_10"),
            models.UniqueConstraint(Lower("code"), Lower("academic_year"), name="uniq_subject_code_year_ci"),
        ]

    def clean(self):
        super().clean()
        if self.semester is None or isinstance(self.semester, bool) or self.semester < 1 or self.semester > 10:
            raise ValidationError({"semester": "Semester must be an integer between 1 and 10."})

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
    secure_browser_enabled = models.BooleanField(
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
