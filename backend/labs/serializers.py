from rest_framework import serializers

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


class PracticalSerializer(serializers.ModelSerializer):
    subject_name = serializers.CharField(source="subject.name", read_only=True)
    subject_code = serializers.CharField(source="subject.code", read_only=True)

    class Meta:
        model = Practical
        fields = ["id", "subject", "subject_name", "subject_code", "experiment_no", "title", "aim", "question",
                  "language", "starter_code", "sample_input", "restricted", "require_secure_browser",
                  "is_published", "due_date", "created_at"]
        read_only_fields = ["created_at"]


class StudentPracticalSerializer(PracticalSerializer):
    my_status = serializers.SerializerMethodField()

    class Meta(PracticalSerializer.Meta):
        fields = PracticalSerializer.Meta.fields + ["my_status"]

    def get_my_status(self, obj):
        subs = self.context.get("my_subs", {})
        return subs.get(obj.id, "not_started")


class ExecutionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Execution
        fields = ["id", "submission", "test_case", "stdin", "stdout", "stderr", "compile_output", "status", "time", "memory", "created_at"]
        read_only_fields = ["submission", "created_at"]


class PracticalTestCaseSerializer(serializers.ModelSerializer):
    class Meta:
        model = PracticalTestCase
        fields = [
            "id", "practical", "test_case_no", "input_data",
            "expected_output", "is_hidden", "is_active",
            "created_at", "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def validate(self, attrs):
        practical = attrs.get("practical", getattr(self.instance, "practical", None))
        test_case_no = attrs.get("test_case_no", getattr(self.instance, "test_case_no", None))
        if practical and test_case_no is not None:
            qs = PracticalTestCase.objects.filter(practical=practical, test_case_no=test_case_no)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError({
                    "test_case_no": "Test case number must be unique within the practical.",
                })
        return attrs


class VersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CodeVersion
        fields = ["id", "number", "code", "reason", "created_at"]


class EventSerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source="get_kind_display", read_only=True)

    class Meta:
        model = ActivityEvent
        fields = ["id", "kind", "kind_label", "chars", "detail", "client_time", "created_at", "secure_browser"]


class SubmissionSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    roll_no = serializers.CharField(source="student.roll_no", read_only=True)
    locked = serializers.BooleanField(source="is_locked", read_only=True)

    class Meta:
        model = Submission
        fields = ["id", "practical", "student", "student_name", "roll_no", "code", "status", "locked", "result",
                  "teacher_note", "started_at", "updated_at", "submitted_at", "approved_at", "record_execution"]

    def get_student_name(self, obj):
        return obj.student.get_full_name() or obj.student.username

    def validate(self, attrs):
        record_execution = attrs.get("record_execution", getattr(self.instance, "record_execution", None))
        practical = attrs.get("practical", getattr(self.instance, "practical", None))
        student = attrs.get("student", getattr(self.instance, "student", None))
        if record_execution:
            if record_execution.submission_id != getattr(self.instance, "pk", None):
                raise serializers.ValidationError({
                    "record_execution": "The selected execution must belong to this submission.",
                })
        if practical and student:
            qs = Submission.objects.filter(practical=practical, student=student)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError("A submission already exists for this practical and student.")
        return attrs


# ---------------------------------------------------------------------------
# Section-wise Question serializers
# ---------------------------------------------------------------------------
class SectionQuestionSerializer(serializers.ModelSerializer):
    class Meta:
        model = SectionQuestion
        fields = [
            "id", "section", "question_no", "text", "marks",
            "created_at", "updated_at",
        ]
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

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name() if obj.created_by else ""

    def get_question_count(self, obj):
        return obj.questions.count()
