from rest_framework import serializers

from .models import Batch, CollegeSettings, Department, Subject, SubjectAssignment, User


def split_full_name(full_name: str) -> tuple[str, str]:
    parts = (full_name or "").strip().split(None, 1)
    if not parts:
        return "", ""
    return parts[0], (parts[1] if len(parts) > 1 else "")


class DepartmentSerializer(serializers.ModelSerializer):
    has_record_template = serializers.SerializerMethodField()
    record_template_name = serializers.SerializerMethodField()
    record_template_size = serializers.SerializerMethodField()

    class Meta:
        model = Department
        fields = [
            "id", "name", "code",
            "has_record_template", "record_template_name", "record_template_size",
            "template_uploaded_at",
        ]
        read_only_fields = ["template_uploaded_at"]

    def get_has_record_template(self, obj):
        return bool(obj.record_template)

    def get_record_template_name(self, obj):
        if not obj.record_template:
            return ""
        return obj.record_template.name.rsplit("/", 1)[-1]

    def get_record_template_size(self, obj):
        if not obj.record_template:
            return 0
        try:
            return obj.record_template.size
        except Exception:
            return 0


class BatchSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source="department.name", read_only=True)
    department_code = serializers.CharField(source="department.code", read_only=True)
    student_count = serializers.SerializerMethodField()

    class Meta:
        model = Batch
        fields = ["id", "name", "department", "department_name", "department_code", "semester", "student_count", "created_at"]

    def get_student_count(self, obj):
        return User.objects.filter(role=User.Role.STUDENT, department=obj.department, batch=obj.name).count()


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, allow_blank=True, min_length=6)
    department_name = serializers.CharField(source="department.name", read_only=True, default="")
    department_code = serializers.CharField(source="department.code", read_only=True, default="")
    full_name = serializers.CharField(required=False, allow_blank=True)
    role_label = serializers.CharField(read_only=True)
    batch_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = User
        fields = [
            "id", "username", "first_name", "last_name", "full_name", "email", "role", "role_label",
            "designation", "department", "department_name", "department_code",
            "roll_no", "semester", "batch", "batch_id", "is_active", "date_joined", "password",
        ]
        read_only_fields = ["date_joined"]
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
        if email:
            attrs["email"] = email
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

        batch_id = attrs.pop("batch_id", None)
        if batch_id is not None:
            try:
                b = Batch.objects.select_related("department").get(pk=batch_id)
                attrs["department"] = b.department
                attrs["batch"] = b
                if not attrs.get("semester"):
                    attrs["semester"] = b.semester
            except Batch.DoesNotExist:
                raise serializers.ValidationError({"batch_id": "Selected batch does not exist."})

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

        return attrs

    def create(self, validated):
        pw = validated.pop("password", None)
        user = User(**validated)
        if pw:
            user.set_password(pw)
        else:
            user.set_unusable_password()
        user.save()
        return user

    def update(self, instance, validated):
        pw = validated.pop("password", None)
        for k, v in validated.items():
            setattr(instance, k, v)
        if pw:
            instance.set_password(pw)
        instance.save()
        return instance


class MeSerializer(serializers.ModelSerializer):
    full_name = serializers.SerializerMethodField()
    department_name = serializers.CharField(source="department.name", read_only=True, default="")
    department_code = serializers.CharField(source="department.code", read_only=True, default="")
    role_label = serializers.CharField(read_only=True)

    class Meta:
        model = User
        fields = [
            "id", "username", "email", "first_name", "last_name", "full_name",
            "role", "role_label", "designation", "roll_no", "batch", "semester",
            "department", "department_name", "department_code",
        ]

    def get_full_name(self, obj):
        return obj.get_full_name() or obj.username


class SubjectSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source="department.name", read_only=True)
    department_code = serializers.CharField(source="department.code", read_only=True)
    teacher_names = serializers.SerializerMethodField()
    student_count = serializers.SerializerMethodField()

    class Meta:
        model = Subject
        fields = [
            "id", "name", "code", "semester", "academic_year", "department",
            "department_name", "department_code", "batch_ref",
            "teachers", "teacher_names", "students", "student_count",
        ]
        extra_kwargs = {
            "students": {"required": False},
            "teachers": {"required": False},
            "department": {"required": False},
        }

    def validate(self, attrs):
        batch_ref = attrs.get("batch_ref")
        if batch_ref:
            attrs.setdefault("department", batch_ref.department)
            if not attrs.get("academic_year"):
                attrs["academic_year"] = batch_ref.name
        elif not attrs.get("department") and not self.instance:
            raise serializers.ValidationError({"department": "Department or batch is required."})
        return attrs

    def get_teacher_names(self, obj):
        return [t.get_full_name() or t.username for t in obj.teachers()]

    def get_student_count(self, obj):
        return obj.students().count()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        req = self.context.get("request")
        if req and req.user.is_student:
            data.pop("students", None)
        return data


class CollegeSettingsSerializer(serializers.ModelSerializer):
    has_record_template = serializers.SerializerMethodField()
    has_section_template = serializers.SerializerMethodField()

    class Meta:
        model = CollegeSettings
        fields = [
            "college_name", "college_address", "logo", "record_title", "record_footer",
            "students_secure_browser_only", "record_template", "section_template",
            "has_record_template", "has_section_template",
        ]

    def get_has_record_template(self, obj):
        return bool(obj.record_template)

    def get_has_section_template(self, obj):
        return bool(obj.section_template)
