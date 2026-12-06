from django.db import transaction
from rest_framework import serializers

from accounts.models import Department

from .executor import normalize_language
from .models import (
    ActivityEvent,
    Classroom,
    CodeVersion,
    Execution,
    Practical,
    PracticalTestCase,
    QuestionSection,
    SectionQuestion,
    Submission,
)


class ClassroomSerializer(serializers.ModelSerializer):
    programme_name = serializers.CharField(source="programme.name", read_only=True, default="")
    faculty_names = serializers.SerializerMethodField()
    student_count = serializers.SerializerMethodField()
    practical_count = serializers.SerializerMethodField()
    pending_count = serializers.SerializerMethodField()

    class Meta:
        model = Classroom
        fields = [
            "id", "name", "course_code", "subject_name",
            "programme", "programme_code", "programme_name",
            "batch", "join_code", "subject",
            "created_by", "faculty_names", "student_count",
            "practical_count", "pending_count", "created_at",
        ]
        read_only_fields = ["join_code", "created_by", "created_at"]

    def validate(self, attrs):
        course_code = (attrs.get("course_code") or (self.instance.course_code if self.instance else "")).strip().upper()
        if not course_code:
            raise serializers.ValidationError({"course_code": "Course code is required."})
        attrs["course_code"] = course_code

        prog = attrs.get("programme", self.instance.programme if self.instance else None)
        prog_code = (attrs.get("programme_code") or (self.instance.programme_code if self.instance else "")).strip()
        if prog and not prog_code:
            prog_code = prog.code
        elif prog_code and not prog:
            prog = Department.objects.filter(code__iexact=prog_code).first()
            if prog:
                prog_code = prog.code
        attrs["programme"] = prog
        attrs["programme_code"] = prog_code

        batch = (attrs.get("batch") if "batch" in attrs else (self.instance.batch if self.instance else "")).strip()
        attrs["batch"] = batch

        qs = Classroom.objects.filter(
            course_code__iexact=course_code,
            batch__iexact=batch,
            programme_code__iexact=prog_code,
        )
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(
                {"detail": f"A classroom for {course_code}" + (f" ({batch})" if batch else "") + " already exists."}
            )
        return attrs

    def get_faculty_names(self, obj):
        names = [t.get_full_name() or t.username for t in obj.teachers.all()]
        if not names and obj.created_by:
            names = [obj.created_by.get_full_name() or obj.created_by.username]
        return names

    def get_student_count(self, obj):
        return obj.students.count()

    def get_practical_count(self, obj):
        req = self.context.get("request")
        qs = obj.practicals.all()
        if req and req.user.is_authenticated and req.user.is_student:
            qs = qs.filter(is_published=True)
        return qs.count()

    def get_pending_count(self, obj):
        return Submission.objects.filter(
            practical__classroom=obj, status=Submission.Status.SUBMITTED
        ).count()


class PracticalTestCaseSerializer(serializers.ModelSerializer):
    class Meta:
        model = PracticalTestCase
        fields = ["id", "order", "input_data", "expected_output", "is_hidden"]


class PracticalSerializer(serializers.ModelSerializer):
    subject_name = serializers.SerializerMethodField()
    subject_code = serializers.SerializerMethodField()
    classroom_name = serializers.CharField(source="classroom.name", read_only=True, default="")
    language_label = serializers.CharField(source="get_language_display", read_only=True)
    status = serializers.SerializerMethodField()
    test_cases = PracticalTestCaseSerializer(many=True, required=False)

    class Meta:
        model = Practical
        fields = [
            "id", "subject", "subject_name", "subject_code",
            "classroom", "classroom_name",
            "experiment_no", "title", "aim", "question", "constraints",
            "language", "language_label", "starter_code", "expected_structure",
            "sample_input", "sample_output", "extra_instructions",
            "time_limit", "memory_limit", "comparison_mode",
            "submission_instructions", "submission_type",
            "max_marks", "evaluation_criteria", "required_details",
            "restricted", "require_secure_browser",
            "is_published", "status", "due_date", "test_cases", "created_at",
        ]
        read_only_fields = ["created_at"]

    def get_subject_name(self, obj):
        if obj.classroom:
            return obj.classroom.subject_name
        return obj.subject.name if obj.subject else ""

    def get_subject_code(self, obj):
        if obj.classroom:
            return obj.classroom.course_code
        return obj.subject.code if obj.subject else ""

    def get_status(self, obj):
        return "published" if obj.is_published else "draft"

    def to_internal_value(self, data):
        mutable = dict(data)
        if "language" in mutable and mutable["language"]:
            mutable["language"] = normalize_language(str(mutable["language"]))
        if "status" in mutable and "is_published" not in mutable:
            mutable["is_published"] = str(mutable["status"]).lower() == "published"
        if "max_marks" in mutable and mutable["max_marks"] == "":
            mutable["max_marks"] = None
        if "due_date" in mutable and mutable["due_date"] == "":
            mutable["due_date"] = None
        return super().to_internal_value(mutable)

    def validate(self, attrs):
        inst = self.instance
        classroom = attrs.get("classroom", inst.classroom if inst else None)
        subject = attrs.get("subject", inst.subject if inst else None)
        if not classroom and not subject:
            raise serializers.ValidationError({"classroom": "Either classroom or subject is required."})
        if classroom and not subject and classroom.subject:
            attrs["subject"] = classroom.subject

        exp_no = attrs.get("experiment_no", inst.experiment_no if inst else None)
        if exp_no is None or exp_no < 1:
            raise serializers.ValidationError({"experiment_no": "Experiment number must be 1 or more."})

        if classroom:
            dup_qs = Practical.objects.filter(classroom=classroom, experiment_no=exp_no)
            if inst:
                dup_qs = dup_qs.exclude(pk=inst.pk)
            if dup_qs.exists():
                raise serializers.ValidationError({"experiment_no": f"Experiment {exp_no} already exists in this classroom."})
        elif subject:
            dup_qs = Practical.objects.filter(classroom__isnull=True, subject=subject, experiment_no=exp_no)
            if inst:
                dup_qs = dup_qs.exclude(pk=inst.pk)
            if dup_qs.exists():
                raise serializers.ValidationError({"experiment_no": f"Experiment {exp_no} already exists in this subject."})

        max_marks = attrs.get("max_marks", inst.max_marks if inst else None)
        criteria = attrs.get("evaluation_criteria", inst.evaluation_criteria if inst else [])
        if max_marks is not None and float(max_marks) <= 0:
            raise serializers.ValidationError({"max_marks": "Maximum marks must be a positive number."})
        if criteria:
            total = 0.0
            for c in criteria:
                if not str(c.get("name", "")).strip() or c.get("marks") in (None, ""):
                    raise serializers.ValidationError({"evaluation_criteria": "Every criterion needs a name and marks."})
                total += float(c["marks"])
            if max_marks is not None and abs(total - float(max_marks)) > 1e-6:
                raise serializers.ValidationError(
                    {"evaluation_criteria": f"Criteria add up to {total:g} but maximum marks is {float(max_marks):g}."}
                )

        is_pub = attrs.get("is_published", inst.is_published if inst else True)
        tcs = attrs.get("test_cases")
        if is_pub and classroom is not None and tcs is not None:
            filled = [t for t in tcs if str(t.get("expected_output", "")).strip() != ""]
            if not filled:
                raise serializers.ValidationError({"test_cases": "Add at least one test case with an expected output before publishing."})
            if any(str(t.get("expected_output", "")).strip() == "" and str(t.get("input_data", "")).strip() != "" for t in tcs):
                raise serializers.ValidationError({"test_cases": "Every test case needs an expected output."})

        return attrs

    def _sync_test_cases(self, practical, tcs_data):
        if tcs_data is None:
            return
        practical.test_cases.all().delete()
        objs = []
        for idx, tc in enumerate(tcs_data, start=1):
            inp = str(tc.get("input_data", "") or "")
            out = str(tc.get("expected_output", "") or "")
            if not inp.strip() and not out.strip():
                continue
            objs.append(
                PracticalTestCase(
                    practical=practical,
                    order=tc.get("order") or idx,
                    input_data=inp,
                    expected_output=out,
                    is_hidden=bool(tc.get("is_hidden", False)),
                )
            )
        if objs:
            PracticalTestCase.objects.bulk_create(objs)

    @transaction.atomic
    def create(self, validated_data):
        tcs_data = validated_data.pop("test_cases", None)
        if not validated_data.get("aim") and validated_data.get("question"):
            validated_data["aim"] = validated_data["question"][:400]
        practical = super().create(validated_data)
        self._sync_test_cases(practical, tcs_data)
        return practical

    @transaction.atomic
    def update(self, instance, validated_data):
        tcs_data = validated_data.pop("test_cases", None)
        if "question" in validated_data and not validated_data.get("aim") and not instance.aim:
            validated_data["aim"] = validated_data["question"][:400]
        practical = super().update(instance, validated_data)
        self._sync_test_cases(practical, tcs_data)
        return practical


class StudentPracticalSerializer(PracticalSerializer):
    """Student-facing practical serializer: hides hidden test cases completely."""

    my_status = serializers.SerializerMethodField()
    teacher_note = serializers.SerializerMethodField()
    visible_tests = serializers.SerializerMethodField()
    hidden_test_count = serializers.SerializerMethodField()

    class Meta(PracticalSerializer.Meta):
        fields = [
            f for f in PracticalSerializer.Meta.fields if f != "test_cases"
        ] + ["my_status", "teacher_note", "visible_tests", "hidden_test_count"]

    def get_my_status(self, obj):
        subs = self.context.get("my_subs", {})
        val = subs.get(obj.id)
        if isinstance(val, dict):
            return val.get("status", "not_started")
        return val or "not_started"

    def get_teacher_note(self, obj):
        subs = self.context.get("my_subs", {})
        val = subs.get(obj.id)
        if isinstance(val, dict):
            return val.get("teacher_note", "")
        return ""

    def get_visible_tests(self, obj):
        return [
            {"id": tc.id, "order": tc.order, "input_data": tc.input_data, "expected_output": tc.expected_output}
            for tc in obj.test_cases.filter(is_hidden=False).order_by("order", "id")
        ]

    def get_hidden_test_count(self, obj):
        return obj.test_cases.filter(is_hidden=True).count()


class ExecutionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Execution
        fields = ["id", "stdin", "stdout", "stderr", "compile_output", "status", "time", "memory", "created_at"]


class VersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CodeVersion
        fields = ["id", "number", "code", "reason", "created_at"]


class EventSerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source="get_kind_display", read_only=True)

    class Meta:
        model = ActivityEvent
        fields = [
            "id", "kind", "kind_label", "chars", "detail",
            "blocked", "origin", "session_id", "client_time", "created_at", "secure_browser",
        ]


class SubmissionSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    student_email = serializers.CharField(source="student.email", read_only=True)
    roll_no = serializers.CharField(source="student.roll_no", read_only=True)
    locked = serializers.BooleanField(source="is_locked", read_only=True)
    practical_title = serializers.SerializerMethodField()
    experiment_no = serializers.SerializerMethodField()

    class Meta:
        model = Submission
        fields = [
            "id", "practical", "practical_title", "experiment_no", "classroom",
            "practical_title_snapshot", "student", "student_name", "student_email", "roll_no",
            "code", "status", "locked", "result", "teacher_note",
            "marks_awarded", "criteria_scores", "test_results",
            "started_at", "updated_at", "submitted_at", "approved_at", "record_execution",
        ]

    def get_student_name(self, obj):
        return obj.student.get_full_name() or obj.student.username

    def get_practical_title(self, obj):
        return obj.practical.title if obj.practical else obj.practical_title_snapshot

    def get_experiment_no(self, obj):
        return obj.practical.experiment_no if obj.practical else None


class SectionQuestionSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    approved_by_name = serializers.SerializerMethodField()

    class Meta:
        model = SectionQuestion
        fields = [
            "id", "section", "question_no", "text", "marks",
            "status", "status_label", "approved_by", "approved_by_name",
            "approved_at", "rejection_reason", "created_at", "updated_at",
        ]
        read_only_fields = ["status", "approved_by", "approved_at", "created_at", "updated_at"]

    def get_approved_by_name(self, obj):
        return obj.approved_by.get_full_name() if obj.approved_by else ""


class QuestionSectionSerializer(serializers.ModelSerializer):
    questions = SectionQuestionSerializer(many=True, read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    approved_by_name = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()
    all_questions_approved = serializers.BooleanField(read_only=True)
    question_count = serializers.SerializerMethodField()
    subject_name = serializers.CharField(source="subject.name", read_only=True)
    subject_code = serializers.CharField(source="subject.code", read_only=True)

    class Meta:
        model = QuestionSection
        fields = [
            "id", "subject", "subject_name", "subject_code",
            "section_number", "title", "description",
            "status", "status_label",
            "approved_by", "approved_by_name", "approved_at", "rejection_reason",
            "created_by", "created_by_name", "created_at", "updated_at",
            "all_questions_approved", "question_count", "questions",
        ]
        read_only_fields = ["status", "approved_by", "approved_at", "created_at", "updated_at"]

    def get_approved_by_name(self, obj):
        return obj.approved_by.get_full_name() if obj.approved_by else ""

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name() if obj.created_by else ""

    def get_question_count(self, obj):
        return obj.questions.count()
