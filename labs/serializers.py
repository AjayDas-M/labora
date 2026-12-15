from django.db import transaction
from rest_framework import serializers

from accounts.models import Department, Subject, User
from accounts.serializers import StrictSemesterField, subject_members_for_role

from .executor import compare_output, normalize_language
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


class ClassroomSubjectSerializer(serializers.ModelSerializer):
    """Subject-backed compatibility serializer for classroom endpoints used by Faculty/Student portals."""

    course_code = serializers.CharField(source="code", required=False)
    subject_name = serializers.CharField(source="name", required=False)
    programme = serializers.PrimaryKeyRelatedField(
        source="department", queryset=Department.objects.all(), required=False, allow_null=True
    )
    programme_code = serializers.CharField(write_only=True, required=False, allow_blank=True)
    programme_name = serializers.CharField(source="department.name", read_only=True, default="")
    batch = serializers.CharField(source="academic_year", required=False, allow_blank=True)
    semester = StrictSemesterField(default=1)
    join_code = serializers.SerializerMethodField()
    subject = serializers.IntegerField(source="id", read_only=True)
    created_by = serializers.SerializerMethodField()
    faculty_names = serializers.SerializerMethodField()
    student_count = serializers.SerializerMethodField()
    practical_count = serializers.SerializerMethodField()
    pending_count = serializers.SerializerMethodField()
    created_at = serializers.SerializerMethodField()

    class Meta:
        model = Subject
        fields = [
            "id", "name", "course_code", "subject_name",
            "programme", "programme_code", "programme_name",
            "batch", "semester", "join_code", "subject",
            "created_by", "faculty_names", "student_count",
            "practical_count", "pending_count", "created_at",
        ]
        extra_kwargs = {"name": {"required": False}}

    def to_internal_value(self, data):
        mutable = dict(data)
        if not mutable.get("subject_name") and mutable.get("name"):
            mutable["subject_name"] = mutable["name"]
        elif not mutable.get("name") and mutable.get("subject_name"):
            mutable["name"] = mutable["subject_name"]
        return super().to_internal_value(mutable)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["programme_code"] = instance.department.code if instance.department else ""
        return data

    def validate(self, attrs):
        inst = self.instance
        course_code = (attrs.get("code") or (inst.code if inst else "")).strip().upper()
        if not course_code:
            raise serializers.ValidationError({"course_code": "Course code is required."})
        attrs["code"] = course_code

        name = (attrs.get("name") or (inst.name if inst else "")).strip()
        if not name:
            raise serializers.ValidationError({"subject_name": "Subject name is required."})
        attrs["name"] = name

        prog = attrs.get("department", inst.department if inst else None)
        prog_code = attrs.pop("programme_code", "").strip()
        if prog_code and not prog:
            prog = Department.objects.filter(code__iexact=prog_code).first()
        if not prog:
            prog = Department.objects.first()
        if not prog:
            raise serializers.ValidationError({"programme": "A department/programme must exist first."})
        attrs["department"] = prog

        batch = (attrs.get("academic_year") if "academic_year" in attrs else (inst.academic_year if inst else "")).strip()[:20]
        attrs["academic_year"] = batch

        qs = Subject.objects.filter(code__iexact=course_code, academic_year__iexact=batch)
        if inst:
            qs = qs.exclude(pk=inst.pk)
        if qs.exists():
            raise serializers.ValidationError(
                {"detail": f"A subject/classroom for {course_code}" + (f" ({batch})" if batch else "") + " already exists."}
            )
        return attrs

    def get_join_code(self, obj):
        return f"{obj.code[:3].upper()}{obj.id:03d}"[:12]

    def get_created_by(self, obj):
        teachers = sorted(subject_members_for_role(obj, User.Role.TEACHER), key=lambda t: t.id)
        return teachers[0].id if teachers else None

    def get_faculty_names(self, obj):
        return [t.get_full_name() or t.username for t in subject_members_for_role(obj, User.Role.TEACHER)]

    def get_student_count(self, obj):
        return len(subject_members_for_role(obj, User.Role.STUDENT))

    def get_practical_count(self, obj):
        req = self.context.get("request")
        cache = getattr(obj, "_prefetched_objects_cache", {})
        if "practicals" in cache:
            pracs = list(obj.practicals.all())
            if req and req.user.is_authenticated and req.user.is_student:
                return sum(1 for p in pracs if p.is_published)
            return len(pracs)
        qs = obj.practicals.all()
        if req and req.user.is_authenticated and req.user.is_student:
            qs = qs.filter(is_published=True)
        return qs.count()

    def get_pending_count(self, obj):
        return Submission.objects.filter(
            practical__subject=obj, status=Submission.Status.SUBMITTED
        ).count()

    def get_created_at(self, obj):
        return None


class PracticalTestCaseSerializer(serializers.ModelSerializer):
    order = serializers.IntegerField(source="test_case_no", required=False)

    class Meta:
        model = PracticalTestCase
        fields = [
            "id", "test_case_no", "order", "input_data", "expected_output",
            "is_hidden", "is_active", "created_at", "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]
        extra_kwargs = {"test_case_no": {"required": False}}


class PracticalSerializer(serializers.ModelSerializer):
    subject_name = serializers.CharField(source="subject.name", read_only=True, default="")
    subject_code = serializers.CharField(source="subject.code", read_only=True, default="")
    classroom = serializers.IntegerField(source="subject_id", read_only=True)
    aim = serializers.CharField(source="question", read_only=True)
    language_label = serializers.CharField(source="get_language_display", read_only=True)
    status = serializers.SerializerMethodField()
    test_cases = PracticalTestCaseSerializer(many=True, required=False)

    class Meta:
        model = Practical
        fields = [
            "id", "subject", "subject_name", "subject_code", "classroom",
            "experiment_no", "title", "aim", "question",
            "language", "language_label", "starter_code", "sample_input",
            "restricted", "require_secure_browser",
            "is_published", "status", "due_date", "created_by", "created_at",
            "test_cases",
        ]
        read_only_fields = ["created_by", "created_at"]

    def get_status(self, obj):
        return "published" if obj.is_published else "draft"

    def to_internal_value(self, data):
        mutable = dict(data)
        if not mutable.get("subject") and mutable.get("classroom"):
            mutable["subject"] = mutable["classroom"]
        if not (mutable.get("question") or "").strip() and (mutable.get("aim") or "").strip():
            mutable["question"] = mutable["aim"]
        if "language" in mutable and mutable["language"]:
            mutable["language"] = normalize_language(str(mutable["language"]))
        if "status" in mutable and "is_published" not in mutable:
            mutable["is_published"] = str(mutable["status"]).lower() == "published"
        if "due_date" in mutable and mutable["due_date"] == "":
            mutable["due_date"] = None
        return super().to_internal_value(mutable)

    def validate(self, attrs):
        inst = self.instance
        subject = attrs.get("subject", inst.subject if inst else None)
        if not subject:
            raise serializers.ValidationError({"subject": "Subject is required."})

        exp_no = attrs.get("experiment_no", inst.experiment_no if inst else None)
        if exp_no is None or exp_no < 1:
            raise serializers.ValidationError({"experiment_no": "Experiment number must be 1 or more."})

        dup_qs = Practical.objects.filter(subject=subject, experiment_no=exp_no)
        if inst:
            dup_qs = dup_qs.exclude(pk=inst.pk)
        if dup_qs.exists():
            raise serializers.ValidationError({"experiment_no": f"Experiment {exp_no} already exists in this subject."})

        is_pub = attrs.get("is_published", inst.is_published if inst else True)
        tcs = attrs.get("test_cases")
        if is_pub and tcs is not None and len(tcs) > 0:
            has_content = any(
                str(t.get("expected_output", "")).strip() != "" or str(t.get("input_data", "")).strip() != ""
                for t in tcs
            )
            if has_content and any(
                str(t.get("expected_output", "")).strip() == "" and str(t.get("input_data", "")).strip() != ""
                for t in tcs
            ):
                raise serializers.ValidationError({"test_cases": "Every test case with input needs an expected output."})

        return attrs

    def _sync_test_cases(self, practical, tcs_data):
        if tcs_data is None:
            return
        practical.test_cases.all().delete()
        objs = []
        used_nos = set()
        next_no = 1
        for tc in tcs_data:
            inp = str(tc.get("input_data", "") or "")
            out = str(tc.get("expected_output", "") or "")
            if not inp.strip() and not out.strip():
                continue
            no = tc.get("test_case_no") or next_no
            while no in used_nos:
                no += 1
            used_nos.add(no)
            next_no = max(next_no, no + 1)
            objs.append(
                PracticalTestCase(
                    practical=practical,
                    test_case_no=no,
                    input_data=inp,
                    expected_output=out,
                    is_hidden=bool(tc.get("is_hidden", False)),
                    is_active=bool(tc.get("is_active", True)),
                )
            )
        if objs:
            PracticalTestCase.objects.bulk_create(objs)

    @transaction.atomic
    def create(self, validated_data):
        tcs_data = validated_data.pop("test_cases", None)
        practical = super().create(validated_data)
        self._sync_test_cases(practical, tcs_data)
        return practical

    @transaction.atomic
    def update(self, instance, validated_data):
        tcs_data = validated_data.pop("test_cases", None)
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
            {
                "id": tc.id,
                "test_case_no": tc.test_case_no,
                "order": tc.test_case_no,
                "input_data": tc.input_data,
                "expected_output": tc.expected_output,
            }
            for tc in obj.test_cases.filter(is_active=True, is_hidden=False).order_by("test_case_no", "id")
        ]

    def get_hidden_test_count(self, obj):
        return obj.test_cases.filter(is_active=True, is_hidden=True).count()


class ExecutionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Execution
        fields = [
            "id", "test_case", "stdin", "stdout", "stderr",
            "compile_output", "status", "time", "memory", "created_at",
        ]


class VersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CodeVersion
        fields = ["id", "number", "code", "created_at"]


class EventSerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source="get_kind_display", read_only=True)
    blocked = serializers.SerializerMethodField()
    origin = serializers.SerializerMethodField()

    class Meta:
        model = ActivityEvent
        fields = [
            "id", "kind", "kind_label", "chars", "detail",
            "blocked", "origin", "client_time", "created_at", "secure_browser",
        ]

    def get_blocked(self, obj):
        return obj.detail.get("blocked") if isinstance(obj.detail, dict) else None

    def get_origin(self, obj):
        return obj.detail.get("origin", "") if isinstance(obj.detail, dict) else ""


def compute_submission_test_results(sub: Submission) -> list[dict]:
    """Derive per-test-case pass/fail summary from Execution records linked to PracticalTestCase."""
    if not sub.practical_id:
        return []
    tcs = list(sub.practical.test_cases.filter(is_active=True).order_by("test_case_no", "id"))
    if not tcs:
        return []
    latest_by_tc = {}
    for ex in sub.executions.filter(test_case__isnull=False).order_by("created_at", "id"):
        if ex.code == sub.code:
            latest_by_tc[ex.test_case_id] = ex
    out = []
    for tc in tcs:
        ex = latest_by_tc.get(tc.id)
        if ex is None:
            continue
        ok = ex.status == "Accepted" and compare_output(ex.stdout, tc.expected_output, "trim")
        out.append({
            "id": tc.id,
            "test_case_no": tc.test_case_no,
            "is_hidden": tc.is_hidden,
            "passed": ok,
            "status": ex.status if ex.status != "Accepted" or ok else "Wrong Answer",
        })
    return out


class SubmissionSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    student_email = serializers.CharField(source="student.email", read_only=True)
    roll_no = serializers.CharField(source="student.roll_no", read_only=True)
    locked = serializers.BooleanField(source="is_locked", read_only=True)
    practical_title = serializers.SerializerMethodField()
    experiment_no = serializers.SerializerMethodField()
    test_results = serializers.SerializerMethodField()

    class Meta:
        model = Submission
        fields = [
            "id", "practical", "practical_title", "experiment_no",
            "student", "student_name", "student_email", "roll_no",
            "code", "status", "locked", "result", "teacher_note",
            "started_at", "updated_at", "submitted_at", "approved_at",
            "approved_by", "record_execution", "test_results",
        ]

    def get_student_name(self, obj):
        return obj.student.get_full_name() or obj.student.username

    def get_practical_title(self, obj):
        return obj.practical.title if obj.practical else "Archived Practical"

    def get_experiment_no(self, obj):
        return obj.practical.experiment_no if obj.practical else None

    def get_test_results(self, obj):
        return compute_submission_test_results(obj)


class SectionQuestionSerializer(serializers.ModelSerializer):
    class Meta:
        model = SectionQuestion
        fields = ["id", "section", "question_no", "text", "created_at", "updated_at"]
        read_only_fields = ["created_at", "updated_at"]


class QuestionSectionSerializer(serializers.ModelSerializer):
    questions = SectionQuestionSerializer(many=True, read_only=True)
    created_by_name = serializers.SerializerMethodField()
    question_count = serializers.SerializerMethodField()
    subject_name = serializers.CharField(source="subject.name", read_only=True)
    subject_code = serializers.CharField(source="subject.code", read_only=True)

    class Meta:
        model = QuestionSection
        fields = [
            "id", "subject", "subject_name", "subject_code",
            "section_number", "title", "description",
            "created_by", "created_by_name", "created_at", "updated_at",
            "question_count", "questions",
        ]
        read_only_fields = ["created_by", "created_at", "updated_at"]

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name() if obj.created_by else ""

    def get_question_count(self, obj):
        return obj.questions.count()
