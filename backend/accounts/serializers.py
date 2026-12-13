from rest_framework import serializers

from .models import Batch, CollegeSettings, Department, Subject, SubjectMembership, User


class BatchField(serializers.RelatedField):
    def to_internal_value(self, data):
        if data in (None, ""):
            return None
        if isinstance(data, dict):
            data = data.get("id") or data.get("name")
        try:
            return Batch.objects.get(pk=int(data))
        except (Batch.DoesNotExist, TypeError, ValueError):
            try:
                return Batch.objects.get(name=str(data).strip())
            except (Batch.DoesNotExist, Batch.MultipleObjectsReturned):
                raise serializers.ValidationError("Invalid batch.")

    def to_representation(self, value):
        return value.name if value else ""


class DepartmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Department
        fields = ["id", "name", "code"]


class BatchSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source="department.name", read_only=True)
    department_code = serializers.CharField(source="department.code", read_only=True)
    student_count = serializers.SerializerMethodField()

    class Meta:
        model = Batch
        fields = ["id", "name", "department", "department_name", "department_code", "semester", "student_count", "created_at"]

    def get_student_count(self, obj):
        return User.objects.filter(role=User.Role.STUDENT, department=obj.department, batch=obj).count()


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, min_length=6)
    department_name = serializers.CharField(source="department.name", read_only=True, default="")
    full_name = serializers.SerializerMethodField()
    batch = BatchField(queryset=Batch.objects.all(), required=False, allow_null=True)

    class Meta:
        model = User
        fields = ["id", "username", "first_name", "last_name", "full_name", "email", "role", "department",
                  "department_name", "roll_no", "batch", "is_active", "password"]

    def get_full_name(self, obj):
        return obj.get_full_name() or obj.username

    def validate(self, attrs):
        role = attrs.get("role", getattr(self.instance, "role", None))
        batch = attrs.get("batch", getattr(self.instance, "batch", None))
        roll_no = attrs.get("roll_no", getattr(self.instance, "roll_no", ""))

        if role in (User.Role.TEACHER, User.Role.ADMIN) and batch is not None:
            raise serializers.ValidationError({"batch": "Batch applies only to students."})
        if role == User.Role.STUDENT:
            if not roll_no:
                raise serializers.ValidationError({"roll_no": "Students require a roll number."})
        else:
            if roll_no:
                raise serializers.ValidationError({"roll_no": "Roll number applies only to students."})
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
    batch = serializers.CharField(source="batch.name", read_only=True, default="")

    class Meta:
        model = User
        fields = ["id", "username", "full_name", "role", "roll_no", "batch", "department_name"]

    def get_full_name(self, obj):
        return obj.get_full_name() or obj.username


class SubjectSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source="department.name", read_only=True)
    teacher_names = serializers.SerializerMethodField()
    student_count = serializers.SerializerMethodField()
    teachers = serializers.ListField(child=serializers.IntegerField(), required=False)
    students = serializers.ListField(child=serializers.IntegerField(), required=False)

    class Meta:
        model = Subject
        fields = ["id", "name", "code", "semester", "academic_year", "department", "department_name",
                  "teachers", "teacher_names", "students", "student_count"]
        extra_kwargs = {"students": {"required": False}, "teachers": {"required": False}}

    def get_teacher_names(self, obj):
        teachers = User.objects.filter(
            role=User.Role.TEACHER,
            subject_memberships__subject=obj,
        )
        return [t.get_full_name() or t.username for t in teachers]

    def get_student_count(self, obj):
        return User.objects.filter(
            role=User.Role.STUDENT,
            subject_memberships__subject=obj,
        ).count()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["teachers"] = list(
            User.objects.filter(role=User.Role.TEACHER, subject_memberships__subject=instance)
            .values_list("pk", flat=True)
        )
        data["students"] = list(
            User.objects.filter(role=User.Role.STUDENT, subject_memberships__subject=instance)
            .values_list("pk", flat=True)
        )
        req = self.context.get("request")
        if req and req.user.is_student:
            data.pop("students", None)
        return data

    def create(self, validated_data):
        teacher_ids = validated_data.pop("teachers", [])
        student_ids = validated_data.pop("students", [])
        subject = Subject.objects.create(**validated_data)
        self._sync_memberships(subject, User.Role.TEACHER, teacher_ids)
        self._sync_memberships(subject, User.Role.STUDENT, student_ids)
        return subject

    def update(self, instance, validated_data):
        teacher_ids = validated_data.pop("teachers", None)
        student_ids = validated_data.pop("students", None)
        for key, value in validated_data.items():
            setattr(instance, key, value)
        instance.save()
        if teacher_ids is not None:
            self._sync_memberships(instance, User.Role.TEACHER, teacher_ids)
        if student_ids is not None:
            self._sync_memberships(instance, User.Role.STUDENT, student_ids)
        return instance

    def _sync_memberships(self, subject, role, user_ids):
        users = list(User.objects.filter(pk__in=user_ids, role=role))
        if len(users) != len(set(user_ids)):
            raise serializers.ValidationError(
                {role + "s": "All user IDs must exist and match the selected role."}
            )
        existing_ids = set(
            SubjectMembership.objects.filter(subject=subject, user__role=role)
            .values_list("user_id", flat=True)
        )
        selected_ids = {user.pk for user in users}
        SubjectMembership.objects.filter(
            subject=subject,
            user__role=role,
        ).exclude(user_id__in=selected_ids).delete()
        for user in users:
            if user.pk not in existing_ids:
                SubjectMembership.objects.create(subject=subject, user=user)


class CollegeSettingsSerializer(serializers.ModelSerializer):
    has_record_template = serializers.SerializerMethodField()
    has_section_template = serializers.SerializerMethodField()

    class Meta:
        model = CollegeSettings
        fields = ["college_name", "college_address", "logo", "record_title", "record_footer",
                  "students_secure_browser_only", "record_template", "section_template",
                  "has_record_template", "has_section_template"]

    def get_has_record_template(self, obj):
        return bool(obj.record_template)

    def get_has_section_template(self, obj):
        return bool(obj.section_template)
