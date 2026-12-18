from datetime import datetime, timezone
import os

from rest_framework import serializers

from .models import Batch, CollegeSettings, Department, Subject, SubjectMembership, User


def split_full_name(full_name: str) -> tuple[str, str]:
    parts = (full_name or "").strip().split(None, 1)
    if not parts:
        return "", ""
    return parts[0], (parts[1] if len(parts) > 1 else "")


def validate_strict_semester(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 10:
        raise serializers.ValidationError("Semester must be an integer between 1 and 10.")
    return value


class StrictSemesterField(serializers.IntegerField):
    """IntegerField rejecting booleans, decimals, and values outside 1..10."""

    def to_internal_value(self, data):
        if isinstance(data, bool):
            self.fail("invalid")
        if isinstance(data, float):
            self.fail("invalid")
        if isinstance(data, str):
            s = data.strip()
            if not s or not s.lstrip("+-").isdigit():
                self.fail("invalid")
        val = super().to_internal_value(data)
        return validate_strict_semester(val)


class DepartmentSerializer(serializers.ModelSerializer):
    batch_count = serializers.SerializerMethodField()
    subject_count = serializers.SerializerMethodField()

    class Meta:
        model = Department
        fields = ["id", "name", "code", "batch_count", "subject_count", "created_at"]
        read_only_fields = ["created_at"]

    def validate_code(self, value):
        code = value.strip().upper()
        qs = Department.objects.filter(code__iexact=code)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A department with this code already exists.")
        return code

    def validate_name(self, value):
        name = value.strip()
        qs = Department.objects.filter(name__iexact=name)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A department with this name already exists.")
        return name

    def get_batch_count(self, obj):
        annotated = getattr(obj, "_batch_count", None)
        if annotated is not None:
            return annotated
        return obj.batches.count()

    def get_subject_count(self, obj):
        annotated = getattr(obj, "_subject_count", None)
        if annotated is not None:
            return annotated
        return obj.subjects.count()


class StrictYearField(serializers.IntegerField):
    """Optional IntegerField rejecting booleans, decimals, and years outside 1900..2100."""

    def to_internal_value(self, data):
        if data in (None, ""):
            return None
        if isinstance(data, bool) or isinstance(data, float):
            self.fail("invalid")
        if isinstance(data, str):
            s = data.strip()
            if not s:
                return None
            if not s.lstrip("+-").isdigit():
                self.fail("invalid")
        val = super().to_internal_value(data)
        if val < 1900 or val > 2100:
            raise serializers.ValidationError("Year must be between 1900 and 2100.")
        return val


class BatchSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source="department.name", read_only=True)
    department_code = serializers.CharField(source="department.code", read_only=True)
    start_year = StrictYearField(required=False, allow_null=True, default=None)
    end_year = StrictYearField(required=False, allow_null=True, default=None)
    semester = StrictSemesterField(default=1)
    student_count = serializers.SerializerMethodField()
    subject_count = serializers.SerializerMethodField()

    class Meta:
        model = Batch
        fields = [
            "id", "name", "department", "department_name", "department_code",
            "start_year", "end_year",
            "semester", "student_count", "subject_count", "created_at",
        ]
        read_only_fields = ["created_at"]

    def validate_semester(self, value):
        return validate_strict_semester(value)

    def validate(self, attrs):
        inst = self.instance
        name = (attrs.get("name") if "name" in attrs else (inst.name if inst else "")).strip()
        dept = attrs.get("department", inst.department if inst else None)
        start_year = attrs.get("start_year", inst.start_year if inst else None)
        end_year = attrs.get("end_year", inst.end_year if inst else None)
        if "name" in attrs:
            attrs["name"] = name
        if not name:
            raise serializers.ValidationError({"name": "Batch name is required."})
        if start_year is not None and end_year is not None and end_year < start_year:
            raise serializers.ValidationError({"end_year": "End year must be greater than or equal to start year."})
        if dept:
            qs = Batch.objects.filter(department=dept, name__iexact=name)
            if inst:
                qs = qs.exclude(pk=inst.pk)
            if qs.exists():
                raise serializers.ValidationError({"name": f"Batch '{name}' already exists for {dept.code}."})
        return attrs

    def get_student_count(self, obj):
        annotated = getattr(obj, "_student_count", None)
        if annotated is not None:
            return annotated
        return obj.users.filter(role=User.Role.STUDENT).count()

    def get_subject_count(self, obj):
        annotated = getattr(obj, "_subject_count", None)
        if annotated is not None:
            return annotated
        return Subject.objects.filter(department=obj.department, academic_year=obj.name).count()


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, allow_blank=True, min_length=6)
    department_name = serializers.CharField(source="department.name", read_only=True, default="")
    department_code = serializers.CharField(source="department.code", read_only=True, default="")
    batch_name = serializers.CharField(source="batch.name", read_only=True, default="")
    batch_semester = serializers.IntegerField(source="batch.semester", read_only=True, allow_null=True, default=None)
    full_name = serializers.CharField(required=False, allow_blank=True)
    role_label = serializers.CharField(read_only=True)
    batch_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = User
        fields = [
            "id", "username", "first_name", "last_name", "full_name", "email", "role", "role_label",
            "designation", "department", "department_name", "department_code",
            "roll_no", "batch", "batch_id", "batch_name", "batch_semester",
            "status", "is_active", "last_login", "date_joined", "password",
        ]
        read_only_fields = ["last_login", "date_joined"]
        extra_kwargs = {"username": {"required": False}}

    def to_internal_value(self, data):
        mutable = dict(data)
        if mutable.get("role") == "faculty":
            mutable["role"] = User.Role.TEACHER
        if not mutable.get("username") and mutable.get("email"):
            mutable["username"] = str(mutable["email"]).strip().lower()
        return super().to_internal_value(mutable)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["full_name"] = instance.get_full_name() or instance.username
        return data

    def validate(self, attrs):
        inst = self.instance
        email = (attrs.get("email") or "").strip().lower()
        if "email" in attrs:
            attrs["email"] = email
        if email:
            qs = User.objects.filter(email__iexact=email)
            if inst:
                qs = qs.exclude(pk=inst.pk)
            if qs.exists():
                raise serializers.ValidationError({"email": "A user with this email already exists."})

        role = attrs.get("role", inst.role if inst else User.Role.STUDENT)
        roll_no = (attrs.get("roll_no") if "roll_no" in attrs else (inst.roll_no if inst else "")).strip()
        if "roll_no" in attrs:
            attrs["roll_no"] = roll_no
        if role == User.Role.STUDENT and roll_no:
            qs = User.objects.filter(role=User.Role.STUDENT, roll_no__iexact=roll_no)
            if inst:
                qs = qs.exclude(pk=inst.pk)
            if qs.exists():
                raise serializers.ValidationError({"roll_no": "This register / roll number already exists."})

        if "batch_id" in attrs:
            batch_id = attrs.pop("batch_id")
            if batch_id is not None:
                try:
                    b = Batch.objects.select_related("department").get(pk=batch_id)
                    attrs["batch"] = b
                    if not attrs.get("department"):
                        attrs["department"] = b.department
                except Batch.DoesNotExist:
                    raise serializers.ValidationError({"batch_id": "Selected batch does not exist."})
            else:
                attrs["batch"] = None
        elif attrs.get("batch") and not attrs.get("department"):
            attrs["department"] = attrs["batch"].department

        full_name = attrs.pop("full_name", None)
        if full_name is not None and full_name.strip():
            fn, ln = split_full_name(full_name)
            if not attrs.get("first_name"):
                attrs["first_name"] = fn
            if not attrs.get("last_name"):
                attrs["last_name"] = ln

        if not inst and not attrs.get("username"):
            if email:
                attrs["username"] = email
            elif roll_no:
                attrs["username"] = roll_no.lower()
            else:
                raise serializers.ValidationError({"username": "Username or email is required."})

        username = (attrs.get("username") or "").strip()
        if username:
            qs = User.objects.filter(username__iexact=username)
            if inst:
                qs = qs.exclude(pk=inst.pk)
            if qs.exists():
                raise serializers.ValidationError({"username": "A user with this username already exists."})

        return attrs

    def create(self, validated):
        pw = validated.pop("password", None)
        user = User(**validated)
        if pw:
            user.set_password(pw)
            if "status" not in validated:
                user.status = User.AccountStatus.ACTIVE
            user.is_active = user.status != User.AccountStatus.DISABLED
        else:
            user.set_unusable_password()
        user.save()
        return user

    def update(self, instance, validated):
        pw = validated.pop("password", None)
        for k, v in validated.items():
            setattr(instance, k, v)
        if "is_active" in validated and "status" not in validated:
            if not instance.is_active:
                instance.status = User.AccountStatus.DISABLED
            elif instance.status == User.AccountStatus.DISABLED:
                instance.status = User.AccountStatus.ACTIVE
        elif "status" in validated and "is_active" not in validated:
            instance.is_active = instance.status != User.AccountStatus.DISABLED
        if pw:
            instance.set_password(pw)
            if instance.status == User.AccountStatus.PENDING_ACTIVATION:
                instance.status = User.AccountStatus.ACTIVE
                instance.is_active = True
        instance.save()
        return instance


class MeSerializer(serializers.ModelSerializer):
    full_name = serializers.SerializerMethodField()
    department_name = serializers.CharField(source="department.name", read_only=True, default="")
    department_code = serializers.CharField(source="department.code", read_only=True, default="")
    batch_name = serializers.CharField(source="batch.name", read_only=True, default="")
    semester = serializers.IntegerField(source="batch.semester", read_only=True, allow_null=True, default=None)
    role_label = serializers.CharField(read_only=True)

    class Meta:
        model = User
        fields = [
            "id", "username", "email", "first_name", "last_name", "full_name",
            "role", "role_label", "designation", "roll_no",
            "batch", "batch_name", "semester",
            "department", "department_name", "department_code", "status",
        ]

    def get_full_name(self, obj):
        return obj.get_full_name() or obj.username


class SubjectMembershipSerializer(serializers.ModelSerializer):
    user_id = serializers.IntegerField(source="user.id", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    full_name = serializers.SerializerMethodField()
    email = serializers.CharField(source="user.email", read_only=True)
    role = serializers.CharField(source="user.role", read_only=True)
    roll_no = serializers.CharField(source="user.roll_no", read_only=True)
    designation = serializers.CharField(source="user.designation", read_only=True)
    is_active = serializers.BooleanField(source="user.is_active", read_only=True)

    class Meta:
        model = SubjectMembership
        fields = [
            "id", "subject", "user", "user_id", "username", "full_name",
            "email", "role", "roll_no", "designation", "is_active",
        ]

    def get_full_name(self, obj):
        return obj.user.get_full_name() or obj.user.username


def subject_members_for_role(obj: Subject, role: str) -> list[User]:
    """Return subject members by role using prefetched memberships when available."""
    cache = getattr(obj, "_prefetched_objects_cache", {})
    if "memberships" in cache:
        return [m.user for m in obj.memberships.all() if m.user.role == role]
    return list(User.objects.filter(subject_memberships__subject=obj, role=role))


class SubjectSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source="department.name", read_only=True)
    department_code = serializers.CharField(source="department.code", read_only=True)
    semester = StrictSemesterField(default=1)
    teacher_names = serializers.SerializerMethodField()
    students = serializers.SerializerMethodField()
    student_count = serializers.SerializerMethodField()
    teachers = serializers.SerializerMethodField()

    class Meta:
        model = Subject
        fields = [
            "id", "name", "code", "semester", "academic_year", "department",
            "department_name", "department_code",
            "teachers", "teacher_names", "students", "student_count",
        ]

    def validate_semester(self, value):
        return validate_strict_semester(value)

    def validate(self, attrs):
        inst = self.instance
        code = (attrs.get("code") if "code" in attrs else (inst.code if inst else "")).strip().upper()
        year = (attrs.get("academic_year") if "academic_year" in attrs else (inst.academic_year if inst else "")).strip()
        if "code" in attrs:
            attrs["code"] = code
        if "academic_year" in attrs:
            attrs["academic_year"] = year
        if not code:
            raise serializers.ValidationError({"code": "Subject code is required."})
        qs = Subject.objects.filter(code__iexact=code, academic_year__iexact=year)
        if inst:
            qs = qs.exclude(pk=inst.pk)
        if qs.exists():
            raise serializers.ValidationError(
                {"code": f"Subject '{code}'" + (f" ({year})" if year else "") + " already exists."}
            )
        return attrs

    def get_teachers(self, obj):
        return [t.id for t in subject_members_for_role(obj, User.Role.TEACHER)]

    def get_teacher_names(self, obj):
        return [t.get_full_name() or t.username for t in subject_members_for_role(obj, User.Role.TEACHER)]

    def get_students(self, obj):
        return [s.id for s in subject_members_for_role(obj, User.Role.STUDENT)]

    def get_student_count(self, obj):
        return len(subject_members_for_role(obj, User.Role.STUDENT))

    def to_representation(self, instance):
        data = super().to_representation(instance)
        req = self.context.get("request")
        if req and req.user.is_authenticated and req.user.is_student:
            data.pop("students", None)
        return data


class CollegeSettingsSerializer(serializers.ModelSerializer):
    has_record_template = serializers.SerializerMethodField()
    record_template_name = serializers.SerializerMethodField()
    record_template_size = serializers.SerializerMethodField()
    record_template_updated_at = serializers.SerializerMethodField()
    has_section_template = serializers.SerializerMethodField()
    section_template_name = serializers.SerializerMethodField()
    section_template_size = serializers.SerializerMethodField()
    section_template_updated_at = serializers.SerializerMethodField()
    has_logo = serializers.SerializerMethodField()

    class Meta:
        model = CollegeSettings
        fields = [
            "id", "college_name", "college_address", "logo", "has_logo",
            "record_title", "record_footer", "secure_browser_enabled",
            "record_template", "section_template",
            "has_record_template", "record_template_name", "record_template_size", "record_template_updated_at",
            "has_section_template", "section_template_name", "section_template_size", "section_template_updated_at",
        ]
        read_only_fields = ["id"]

    def get_has_logo(self, obj):
        return bool(obj.logo)

    def _template_mtime(self, f_obj):
        if not f_obj:
            return None
        try:
            return datetime.fromtimestamp(os.path.getmtime(f_obj.path), tz=timezone.utc).isoformat()
        except Exception:
            return None

    def get_has_record_template(self, obj):
        return bool(obj.record_template)

    def get_record_template_name(self, obj):
        return obj.record_template.name.rsplit("/", 1)[-1] if obj.record_template else ""

    def get_record_template_size(self, obj):
        try:
            return obj.record_template.size if obj.record_template else 0
        except Exception:
            return 0

    def get_record_template_updated_at(self, obj):
        return self._template_mtime(obj.record_template)

    def get_has_section_template(self, obj):
        return bool(obj.section_template)

    def get_section_template_name(self, obj):
        return obj.section_template.name.rsplit("/", 1)[-1] if obj.section_template else ""

    def get_section_template_size(self, obj):
        try:
            return obj.section_template.size if obj.section_template else 0
        except Exception:
            return 0

    def get_section_template_updated_at(self, obj):
        return self._template_mtime(obj.section_template)
