import re
from datetime import datetime, timedelta

from django.contrib.admin.models import LogEntry
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.shortcuts import render as django_render
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes, renderer_classes, throttle_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.negotiation import BaseContentNegotiation
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from accounts.excel_utils import SpreadsheetError, build_student_import_template_xlsx, parse_spreadsheet
from accounts.models import Batch, Department, Subject, SubjectMembership, User
from accounts.permissions import IsAdminRole, IsStudent, IsTeacherOrAdmin
from accounts.serializers import split_full_name
from accounts.views import _parse_int, _parse_semester, _send_invitation_email, paginate_collection

from . import records, section_records
from .ai_review import AIUnavailable, ai_enabled, summarize_submission
from .executor import ExecutorError, evaluate_test_cases, run_code
from .indicators import compute_indicators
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
from .secure_browser import is_secure_browser_request
from .serializers import (
    ClassroomSubjectSerializer,
    EventSerializer,
    ExecutionSerializer,
    PracticalSerializer,
    QuestionSectionSerializer,
    SectionQuestionSerializer,
    StudentPracticalSerializer,
    SubmissionSerializer,
    VersionSerializer,
    compute_submission_test_results,
)

MAX_CODE_CHARS = 100_000
MAX_STDIN_CHARS = 20_000


class RunThrottle(UserRateThrottle):
    scope = "run"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def teacher_can_access_subject(user, subject: Subject) -> bool:
    return bool(
        subject
        and (
            user.is_admin_role
            or SubjectMembership.objects.filter(subject=subject, user=user).exists()
        )
    )


def teacher_can_access_practical(user, practical: Practical) -> bool:
    if user.is_admin_role:
        return True
    if practical.subject and teacher_can_access_subject(user, practical.subject):
        return True
    return False


def student_can_access_practical(user, practical: Practical) -> bool:
    return bool(
        practical.subject
        and SubjectMembership.objects.filter(subject=practical.subject, user=user).exists()
    )


def get_student_practical(request, practical_id) -> Practical:
    p = get_object_or_404(
        Practical.objects.select_related("subject"),
        pk=practical_id,
        is_published=True,
    )
    if not student_can_access_practical(request.user, p):
        raise PermissionDenied("You are not enrolled in this subject.")
    if p.require_secure_browser and not is_secure_browser_request(request):
        raise PermissionDenied(
            {
                "detail": "This practical can only be opened in the LABORA Secure Browser.",
                "code": "secure_browser_required",
            }
        )
    return p


def get_submission(request, practical) -> Submission:
    sub, _ = Submission.objects.get_or_create(
        practical=practical,
        student=request.user,
        defaults={"code": practical.starter_code},
    )
    return sub


def add_version(sub: Submission, code: str):
    last = sub.versions.order_by("-number").first()
    if last and last.code == code:
        return last
    return CodeVersion.objects.create(
        submission=sub, number=(last.number + 1 if last else 1), code=code
    )


def clean_code(data, key="code", limit=MAX_CODE_CHARS):
    val = data.get(key, "")
    if not isinstance(val, str):
        raise ValidationError({key: "Must be text."})
    if len(val) > limit:
        raise ValidationError({key: f"Too long (max {limit} characters)."})
    return val


def ensure_editable(sub: Submission):
    if sub.is_locked:
        raise PermissionDenied({"detail": "This practical has been submitted and is locked.", "code": "locked"})


# ---------------------------------------------------------------------------
# Classrooms (faculty CRUD, student assignment, bulk Excel import)
# ---------------------------------------------------------------------------
def _classroom_student_dict(st: User) -> dict:
    return {
        "id": st.id,
        "username": st.username,
        "full_name": st.get_full_name() or st.username,
        "email": st.email,
        "roll_no": st.roll_no,
        "batch": st.batch.name if st.batch else "",
        "programme_code": st.department.code if st.department else "",
        "is_active": st.is_active,
    }


def _parse_classroom_sheet_rows(rows: list[list[str]], subject: Subject):
    if not rows:
        return {"error": "The file has no rows.", "rows": []}

    header_row = [str(c or "").strip() for c in rows[0]]
    hdr_lower = [h.lower() for h in header_row]

    def col(name):
        try:
            return hdr_lower.index(name.lower())
        except ValueError:
            return -1

    c_name = col("Student Name")
    c_email = col("Student Email")
    c_user = col("Username")
    c_reg = col("Register Number")
    c_prog = col("Programme")

    if c_name < 0:
        c_name = next((i for i, h in enumerate(hdr_lower) if "name" in h), -1)
    if c_email < 0:
        c_email = next((i for i, h in enumerate(hdr_lower) if "mail" in h), -1)
    if c_reg < 0:
        c_reg = next((i for i, h in enumerate(hdr_lower) if "reg" in h or "roll" in h), -1)
    if c_user < 0:
        c_user = next((i for i, h in enumerate(hdr_lower) if "user" in h), -1)

    missing_cols = [
        lbl for lbl, idx in [("Student Name", c_name), ("Student Email", c_email), ("Register Number", c_reg)] if idx < 0
    ]
    if missing_cols:
        return {"error": "Missing required column(s): " + ", ".join(missing_cols), "rows": []}

    existing_emails = {
        u.email.lower(): u for u in User.objects.exclude(email="").select_related("department")
    }
    existing_users = {u.username.lower(): u for u in User.objects.select_related("department")}
    existing_rolls = {
        u.roll_no.upper(): u
        for u in User.objects.filter(role=User.Role.STUDENT).exclude(roll_no="").select_related("department")
    }
    enrolled_ids = set(subject.students.values_list("id", flat=True))
    dept_code = subject.department.code if subject.department else ""

    seen_email, seen_user, seen_reg = {}, {}, {}
    out = []
    for idx, raw in enumerate(rows[1:], start=2):
        def cell(i):
            return raw[i].strip() if 0 <= i < len(raw) else ""

        name = cell(c_name)
        email = cell(c_email).lower()
        uname = (cell(c_user) or email).lower()
        reg = cell(c_reg).upper()
        prog = cell(c_prog)
        if not any([name, email, uname, reg, prog]):
            continue

        errs = []
        if not name:
            errs.append("Student Name is missing")
        if not email:
            errs.append("Student Email is missing")
        elif not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", email):
            errs.append("Student Email is not a valid address")
        if uname and (len(uname) < 3 or re.search(r"\s", uname)):
            errs.append("Username needs 3+ characters and no spaces")
        if not reg:
            errs.append("Register Number is missing")
        if prog and dept_code and prog.lower() != dept_code.lower():
            errs.append(f"Programme {prog} does not match subject programme {dept_code}")

        matched_user = None
        action_status = "new"
        u_email = existing_emails.get(email)
        u_user = existing_users.get(uname)
        u_reg = existing_rolls.get(reg)
        candidates = {u.id: u for u in [u_email, u_user, u_reg] if u is not None}

        if len(candidates) > 1:
            errs.append("Email, username, and register number belong to different existing accounts")
        elif len(candidates) == 1:
            u = next(iter(candidates.values()))
            if not u.is_student:
                errs.append("This email/username belongs to a non-student account")
            elif u.id in enrolled_ids:
                errs.append("Already enrolled in this subject")
            else:
                matched_user = u
                action_status = "enroll_existing"

        for field_key, lbl, val, seen_map in [
            ("email", "Email", email, seen_email),
            ("user", "Username", uname, seen_user),
            ("reg", "Register Number", reg, seen_reg),
        ]:
            if not val:
                continue
            if val in seen_map:
                errs.append(f"{lbl} repeats row {seen_map[val]}")
            else:
                seen_map[val] = idx

        out.append({
            "row": idx,
            "name": name,
            "email": email,
            "username": uname,
            "roll_no": reg,
            "programme": dept_code,
            "classroom_name": subject.name,
            "action": action_status,
            "existing_user_id": matched_user.id if matched_user else None,
            "ok": len(errs) == 0,
            "reason": "; ".join(errs),
        })

    if not out:
        return {"error": "The file has no student rows below the header.", "rows": []}
    return {"error": "", "rows": out}


class ClassroomViewSet(viewsets.ModelViewSet):
    """Subject-backed compatibility ViewSet preserving Faculty/Student classroom workflows."""

    serializer_class = ClassroomSubjectSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_permissions(self):
        if self.action in ("create", "update", "partial_update", "destroy"):
            return [IsTeacherOrAdmin()]
        return [IsAuthenticated()]

    def get_queryset(self):
        u = self.request.user
        qs = Subject.objects.select_related("department").prefetch_related("memberships__user", "practicals")
        if u.is_admin_role:
            return qs
        return qs.filter(memberships__user=u).distinct()

    def _require_manage(self, subject: Subject):
        if self.request.user.is_student or not teacher_can_access_subject(self.request.user, subject):
            raise PermissionDenied("You do not have permission to manage this subject.")

    def perform_create(self, serializer):
        u = self.request.user
        if u.is_student:
            raise PermissionDenied("Students cannot create classrooms.")
        subject = serializer.save()
        if u.is_teacher:
            subject.add_teacher(u)

    def perform_update(self, serializer):
        self._require_manage(serializer.instance)
        serializer.save()

    def perform_destroy(self, instance):
        self._require_manage(instance)
        instance.delete()

    @action(detail=True, methods=["get"])
    def students(self, request, pk=None):
        subject = self.get_object()
        self._require_manage(subject)
        rows = [
            _classroom_student_dict(st)
            for st in subject.students.select_related("department", "batch").order_by("roll_no", "username")
        ]
        return Response(rows)

    @action(detail=True, methods=["get"], url_path="available-students")
    def available_students(self, request, pk=None):
        subject = self.get_object()
        self._require_manage(subject)
        q = (request.query_params.get("q") or "").strip()
        enrolled_ids = subject.students.values_list("id", flat=True)
        qs = (
            User.objects.filter(role=User.Role.STUDENT, is_active=True)
            .exclude(id__in=enrolled_ids)
            .select_related("department", "batch")
        )
        if q:
            qs = qs.filter(
                Q(username__icontains=q)
                | Q(email__icontains=q)
                | Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
                | Q(roll_no__icontains=q)
            )
        return Response([_classroom_student_dict(st) for st in qs.order_by("roll_no", "username")[:50]])

    @action(detail=True, methods=["post"], url_path="add-student")
    def add_student(self, request, pk=None):
        """Add an existing student (by student_id or identifier) OR create & invite a new student."""
        subject = self.get_object()
        self._require_manage(subject)

        student_id = request.data.get("student_id")
        identifier = (request.data.get("identifier") or "").strip()
        if student_id not in (None, ""):
            st = get_object_or_404(User, pk=_parse_int(student_id, "student_id"), role=User.Role.STUDENT)
            subject.add_student(st)
            return Response({"added": True, "created": False, "student": _classroom_student_dict(st)})

        if identifier:
            st = User.objects.filter(role=User.Role.STUDENT).filter(
                Q(username__iexact=identifier) | Q(email__iexact=identifier) | Q(roll_no__iexact=identifier)
            ).first()
            if not st:
                return Response({"detail": f"No student found matching '{identifier}'."}, status=status.HTTP_404_NOT_FOUND)
            subject.add_student(st)
            return Response({"added": True, "created": False, "student": _classroom_student_dict(st)})

        full_name = (request.data.get("full_name") or request.data.get("name") or "").strip()
        email = (request.data.get("email") or "").strip().lower()
        uname = (request.data.get("username") or email).strip().lower()
        roll_no = (request.data.get("roll_no") or request.data.get("reg") or "").strip().upper()
        password = request.data.get("password") or ""

        if not full_name:
            return Response({"detail": "Enter the full name."}, status=status.HTTP_400_BAD_REQUEST)
        if not email or len(uname) < 3 or re.search(r"\s", uname):
            return Response({"detail": "Enter a valid email / username (3+ chars, no spaces)."}, status=status.HTTP_400_BAD_REQUEST)
        if not roll_no:
            return Response({"detail": "Enter the register number."}, status=status.HTTP_400_BAD_REQUEST)

        existing_student = User.objects.filter(email__iexact=email, role=User.Role.STUDENT).first()
        if existing_student:
            subject.add_student(existing_student)
            return Response({
                "added": True,
                "created": False,
                "student": _classroom_student_dict(existing_student),
                "message": "Existing student enrolled in subject.",
            })

        dup_reasons = []
        if User.objects.filter(username__iexact=uname).exists():
            dup_reasons.append("username")
        if User.objects.filter(role=User.Role.STUDENT, roll_no__iexact=roll_no).exists():
            dup_reasons.append("register number")
        if dup_reasons:
            return Response(
                {"detail": f"This {' / '.join(dup_reasons)} is already registered."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        fn, ln = split_full_name(full_name)
        batch_obj = None
        if subject.academic_year and subject.department:
            batch_obj = Batch.objects.filter(name=subject.academic_year, department=subject.department).first()
        st = User(
            username=uname,
            email=email,
            first_name=fn,
            last_name=ln,
            role=User.Role.STUDENT,
            roll_no=roll_no,
            department=subject.department,
            batch=batch_obj,
            status=User.AccountStatus.ACTIVE if password else User.AccountStatus.PENDING_ACTIVATION,
        )
        if password:
            st.set_password(password)
            st.save()
        else:
            st.set_unusable_password()
            st.save()
            token = st.generate_activation_token()
            _send_invitation_email(st, token, request, is_faculty=False, classroom_name=subject.name)

        subject.add_student(st)
        return Response({
            "added": True,
            "created": True,
            "student": _classroom_student_dict(st),
            "message": "Student created and enrolled.",
        }, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="remove-student")
    def remove_student(self, request, pk=None):
        subject = self.get_object()
        self._require_manage(subject)
        student_id = request.data.get("student_id")
        if student_id in (None, ""):
            return Response({"detail": "student_id is required."}, status=status.HTTP_400_BAD_REQUEST)
        st = get_object_or_404(User, pk=_parse_int(student_id, "student_id"), role=User.Role.STUDENT)
        subject.remove_student(st)
        return Response({"removed": True, "student_id": st.id})

    @action(detail=True, methods=["get"], url_path="excel-template")
    def excel_template(self, request, pk=None):
        subject = self.get_object()
        self._require_manage(subject)
        data = build_student_import_template_xlsx(subject=subject)
        resp = HttpResponse(
            data,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = 'attachment; filename="labora-students-template.xlsx"'
        return resp

    @action(detail=True, methods=["post"], url_path="import-students/preview")
    def import_students_preview(self, request, pk=None):
        subject = self.get_object()
        self._require_manage(subject)
        f = request.FILES.get("file")
        if not f:
            return Response({"detail": "Upload an .xlsx or .csv file as 'file'."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            raw_rows = parse_spreadsheet(f)
        except SpreadsheetError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        res = _parse_classroom_sheet_rows(raw_rows, subject)
        if res["error"]:
            return Response({"detail": res["error"]}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"file": f.name, "rows": res["rows"]})

    @action(detail=True, methods=["post"], url_path="import-students")
    def import_students(self, request, pk=None):
        subject = self.get_object()
        self._require_manage(subject)
        f = request.FILES.get("file")
        if not f:
            return Response({"detail": "Upload an .xlsx or .csv file as 'file'."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            raw_rows = parse_spreadsheet(f)
        except SpreadsheetError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        res = _parse_classroom_sheet_rows(raw_rows, subject)
        if res["error"]:
            return Response({"detail": res["error"]}, status=status.HTTP_400_BAD_REQUEST)

        added, enrolled_existing, fail = 0, 0, []
        with transaction.atomic():
            for r in res["rows"]:
                if not r["ok"]:
                    fail.append({"row": r["row"], "reason": r["reason"]})
                    continue
                if r["action"] == "enroll_existing" and r["existing_user_id"]:
                    st = User.objects.get(pk=r["existing_user_id"])
                    subject.add_student(st)
                    enrolled_existing += 1
                    added += 1
                    continue

                fn, ln = split_full_name(r["name"])
                batch_obj = None
                if subject.academic_year and subject.department:
                    batch_obj = Batch.objects.filter(name=subject.academic_year, department=subject.department).first()
                st = User(
                    username=r["username"],
                    email=r["email"],
                    first_name=fn,
                    last_name=ln,
                    role=User.Role.STUDENT,
                    roll_no=r["roll_no"],
                    department=subject.department,
                    batch=batch_obj,
                    status=User.AccountStatus.PENDING_ACTIVATION,
                )
                st.set_unusable_password()
                st.save()
                token = st.generate_activation_token()
                _send_invitation_email(st, token, request, is_faculty=False, classroom_name=subject.name)
                subject.add_student(st)
                added += 1

        return Response({
            "added": added,
            "enrolled_existing": enrolled_existing,
            "failed": len(fail),
            "errors": fail,
        })

    @action(detail=True, methods=["get"])
    def submissions(self, request, pk=None):
        subject = self.get_object()
        self._require_manage(subject)
        subs = (
            Submission.objects.filter(practical__subject=subject)
            .select_related("student", "practical", "record_execution")
            .prefetch_related("events", "versions", "executions")
            .order_by("-submitted_at", "-updated_at")
        )
        out = []
        for s in subs:
            evs = list(s.events.all())
            out.append({
                "id": s.id,
                "practical_id": s.practical_id,
                "practical_title": s.practical.title if s.practical else "Archived Practical",
                "experiment_no": s.practical.experiment_no if s.practical else None,
                "student_id": s.student_id,
                "student_name": s.student.get_full_name() or s.student.username,
                "roll_no": s.student.roll_no,
                "status": s.status,
                "code": s.code,
                "result": s.result,
                "teacher_note": s.teacher_note,
                "test_results": compute_submission_test_results(s),
                "submitted_at": s.submitted_at,
                "approved_at": s.approved_at,
                "event_count": len(evs),
                "indicators": compute_indicators(s),
            })
        return Response(out)


# ---------------------------------------------------------------------------
# Practicals (teacher CRUD, student list)
# ---------------------------------------------------------------------------
class PracticalViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        u = self.request.user
        qs = Practical.objects.select_related("subject", "created_by").prefetch_related("test_cases")
        subject = self.request.query_params.get("subject") or self.request.query_params.get("classroom")
        if subject:
            qs = qs.filter(subject_id=_parse_int(subject, "subject"))
        if u.is_admin_role:
            return qs
        if u.is_teacher:
            return qs.filter(subject__memberships__user=u).distinct()
        return qs.filter(subject__memberships__user=u, is_published=True).distinct()

    def get_serializer_class(self):
        return StudentPracticalSerializer if self.request.user.is_student else PracticalSerializer

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        if self.request.user.is_authenticated and self.request.user.is_student:
            subs = Submission.objects.filter(student=self.request.user).values("practical_id", "status", "teacher_note")
            ctx["my_subs"] = {
                row["practical_id"]: {"status": row["status"], "teacher_note": row["teacher_note"]}
                for row in subs
                if row["practical_id"] is not None
            }
        return ctx

    def retrieve(self, request, *args, **kwargs):
        if request.user.is_student:
            p = self.get_object()
            data = {
                k: v
                for k, v in self.get_serializer(p).data.items()
                if k not in ("question", "starter_code", "sample_input", "aim")
            }
            return Response(data)
        return super().retrieve(request, *args, **kwargs)

    def _check_write(self, subject):
        u = self.request.user
        if u.is_student:
            raise PermissionDenied("Students cannot modify practicals.")
        if subject and not teacher_can_access_subject(u, subject):
            raise PermissionDenied("You do not teach this subject.")

    def perform_create(self, serializer):
        self._check_write(serializer.validated_data.get("subject"))
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        self._check_write(serializer.instance.subject)
        if "subject" in serializer.validated_data:
            self._check_write(serializer.validated_data.get("subject"))
        serializer.save()

    def perform_destroy(self, instance):
        self._check_write(instance.subject)
        instance.delete()

    @action(detail=True, methods=["get"], permission_classes=[IsTeacherOrAdmin])
    def submissions(self, request, pk=None):
        """Teacher dashboard table: every enrolled student with status, runs and indicators."""
        p = self.get_object()
        if not teacher_can_access_practical(request.user, p):
            raise PermissionDenied("You do not manage this practical.")
        subs = {
            s.student_id: s
            for s in p.submissions.select_related("student")
            .prefetch_related("events", "versions")
            .annotate(runs=Count("executions", distinct=True))
        }
        student_qs = p.subject.students.order_by("roll_no", "username")

        rows = []
        for st in student_qs:
            s = subs.get(st.id)
            rows.append({
                "student_id": st.id,
                "student_name": st.get_full_name() or st.username,
                "roll_no": st.roll_no,
                "submission_id": s.id if s else None,
                "status": s.status if s else "not_started",
                "runs": s.runs if s else 0,
                "submitted_at": s.submitted_at if s else None,
                "indicators": compute_indicators(s) if s else [],
            })
        return Response({"practical": PracticalSerializer(p).data, "rows": rows})


# ---------------------------------------------------------------------------
# Student workspace (restricted environment)
# ---------------------------------------------------------------------------
def workspace_payload(request, p, sub):
    return {
        "practical": StudentPracticalSerializer(
            p,
            context={
                "request": request,
                "my_subs": {p.id: {"status": sub.status, "teacher_note": sub.teacher_note}},
            },
        ).data,
        "submission": SubmissionSerializer(sub).data,
        "last_execution": ExecutionSerializer(sub.executions.last()).data if sub.executions.exists() else None,
        "secure_browser": is_secure_browser_request(request),
    }


@api_view(["GET"])
@permission_classes([IsStudent])
def workspace(request, practical_id):
    p = get_student_practical(request, practical_id)
    sub = get_submission(request, p)
    recent = sub.events.filter(
        kind=ActivityEvent.Kind.SESSION_START,
        created_at__gte=timezone.now() - timedelta(seconds=10),
    ).exists()
    if not recent:
        ActivityEvent.objects.create(
            submission=sub,
            kind=ActivityEvent.Kind.SESSION_START,
            secure_browser=is_secure_browser_request(request),
            detail={"ua": request.headers.get("User-Agent", "")[:200]},
        )
    return Response(workspace_payload(request, p, sub))


@api_view(["POST"])
@permission_classes([IsStudent])
def workspace_save(request, practical_id):
    p = get_student_practical(request, practical_id)
    sub = get_submission(request, p)
    ensure_editable(sub)
    sub.code = clean_code(request.data)
    sub.save(update_fields=["code", "updated_at"])
    v = add_version(sub, sub.code)
    return Response({"saved_at": timezone.now(), "version": v.number})


@api_view(["POST"])
@permission_classes([IsStudent])
@throttle_classes([RunThrottle])
def workspace_run(request, practical_id):
    p = get_student_practical(request, practical_id)
    sub = get_submission(request, p)
    ensure_editable(sub)
    code = clean_code(request.data)
    stdin = clean_code(request.data, "stdin", MAX_STDIN_CHARS)
    run_tests = bool(request.data.get("run_tests"))
    sub.code = code
    sub.save(update_fields=["code", "updated_at"])
    add_version(sub, code)

    test_summary = None
    try:
        if run_tests and p.test_cases.filter(is_active=True, is_hidden=False).exists():
            test_summary = evaluate_test_cases(p, code, include_hidden=False, redact_hidden=True)
            first_vis = p.test_cases.filter(is_active=True, is_hidden=False).order_by("test_case_no", "id").first()
            eff_stdin = stdin if stdin != "" else (first_vis.input_data if first_vis else p.sample_input)
            res = run_code(p.language, code, eff_stdin)
        else:
            res = run_code(p.language, code, stdin)
            eff_stdin = stdin
    except ExecutorError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    ex = Execution.objects.create(
        submission=sub,
        code=code,
        stdin=eff_stdin,
        stdout=res.stdout[:50_000],
        stderr=res.stderr[:20_000],
        compile_output=res.compile_output[:20_000],
        status=res.status,
        time=res.time,
        memory=res.memory,
    )
    ActivityEvent.objects.create(
        submission=sub,
        kind=ActivityEvent.Kind.RUN,
        detail={"status": res.status},
        secure_browser=is_secure_browser_request(request),
    )
    data = ExecutionSerializer(ex).data
    if test_summary is not None:
        clean_results = [{k: v for k, v in r.items() if not k.startswith("_")} for r in test_summary["results"]]
        data["test_summary"] = {
            "total": test_summary["total"],
            "passed": test_summary["passed"],
            "all_passed": test_summary["all_passed"],
            "results": clean_results,
        }
    return Response(data)


ALLOWED_CLIENT_EVENTS = {
    ActivityEvent.Kind.INSERT,
    ActivityEvent.Kind.DELETE,
    ActivityEvent.Kind.INTERNAL_PASTE,
    ActivityEvent.Kind.PASTE_BLOCKED,
    ActivityEvent.Kind.DROP_BLOCKED,
    ActivityEvent.Kind.PASTE,
    ActivityEvent.Kind.COPY,
    ActivityEvent.Kind.CUT,
    ActivityEvent.Kind.RESTRICTED_KEY,
    ActivityEvent.Kind.CONTEXT_MENU,
    ActivityEvent.Kind.FOCUS_LOST,
    ActivityEvent.Kind.FOCUS_BACK,
    ActivityEvent.Kind.FULLSCREEN_EXIT,
    ActivityEvent.Kind.SECURE_ALERT,
}

EVENT_TYPE_ALIASES = {
    "workspace_opened": ActivityEvent.Kind.SESSION_START,
    "code_run": ActivityEvent.Kind.RUN,
}


@api_view(["POST"])
@permission_classes([IsStudent])
def workspace_events(request, practical_id):
    p = get_student_practical(request, practical_id)
    sub = get_submission(request, p)
    raw_events = request.data.get("events")
    if raw_events is None and "type" in request.data:
        raw_events = [request.data]
    if not isinstance(raw_events, list) or len(raw_events) > 500:
        raise ValidationError({"events": "Send a list of at most 500 events."})
    secure = is_secure_browser_request(request)
    objs = []
    for e in raw_events:
        if not isinstance(e, dict):
            continue
        kind = e.get("kind") or e.get("type")
        kind = EVENT_TYPE_ALIASES.get(kind, kind)
        if kind not in ALLOWED_CLIENT_EVENTS:
            continue
        ct = None
        try:
            if e.get("t"):
                ct = datetime.fromtimestamp(int(e["t"]) / 1000, tz=timezone.get_current_timezone())
            elif e.get("ts"):
                ct = datetime.fromisoformat(str(e["ts"]).replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError, OSError):
            ct = None
        detail = e.get("detail") if isinstance(e.get("detail"), dict) else {}
        clean_detail = {k: str(v)[:300] for k, v in list(detail.items())[:10]}
        if "blocked" in e and e.get("blocked") in (True, False):
            clean_detail["blocked"] = e.get("blocked")
        if e.get("origin"):
            clean_detail["origin"] = str(e.get("origin"))[:32]
        if e.get("session") or e.get("session_id"):
            clean_detail["session_id"] = str(e.get("session") or e.get("session_id"))[:64]
        objs.append(
            ActivityEvent(
                submission=sub,
                kind=kind,
                chars=int(e.get("chars") or 0),
                detail=clean_detail,
                client_time=ct,
                secure_browser=bool(e.get("secure")) if "secure" in e else secure,
            )
        )
    ActivityEvent.objects.bulk_create(objs)
    return Response({"stored": len(objs)})


@api_view(["POST"])
@permission_classes([IsStudent])
def workspace_submit(request, practical_id):
    p = get_student_practical(request, practical_id)
    sub = get_submission(request, p)
    ensure_editable(sub)
    code = clean_code(request.data)

    test_summary = None
    active_tcs = p.test_cases.filter(is_active=True).order_by("test_case_no", "id")
    if active_tcs.exists():
        try:
            test_summary = evaluate_test_cases(p, code, include_hidden=True, redact_hidden=True)
        except ExecutorError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        # Persist per-test-case Execution rows linked to PracticalTestCase (ERD Note 5)
        first_accepted_ex = None
        tc_map = {tc.id: tc for tc in active_tcs}
        for entry in test_summary["results"]:
            tc = tc_map.get(entry["id"])
            res_single = entry.get("_raw")
            ex_row = Execution.objects.create(
                submission=sub,
                test_case=tc,
                code=code,
                stdin=entry.get("_stdin", ""),
                stdout=(res_single.stdout[:50_000] if res_single else ""),
                stderr=(res_single.stderr[:20_000] if res_single else ""),
                compile_output=(res_single.compile_output[:20_000] if res_single else ""),
                status=(res_single.status if res_single else entry["status"]),
                time=(res_single.time if res_single else ""),
                memory=(res_single.memory if res_single else None),
            )
            if first_accepted_ex is None and res_single and res_single.status == "Accepted":
                first_accepted_ex = ex_row

        if first_accepted_ex is None:
            res = run_code(p.language, code, p.sample_input or "")
            first_accepted_ex = Execution.objects.create(
                submission=sub, code=code, stdin=p.sample_input or "",
                stdout=res.stdout[:50_000], stderr=res.stderr[:20_000],
                compile_output=res.compile_output[:20_000], status=res.status,
                time=res.time, memory=res.memory,
            )
        sub.record_execution = first_accepted_ex
    else:
        last_ok = sub.executions.filter(status="Accepted").order_by("-created_at").first()
        if not last_ok or last_ok.code != code:
            return Response(
                {
                    "detail": "Run your final program successfully before submitting, so the record contains its real output.",
                    "code": "run_required",
                },
                status=400,
            )
        sub.record_execution = last_ok

    sub.code = code
    sub.status = Submission.Status.SUBMITTED
    sub.submitted_at = timezone.now()
    sub.save()
    add_version(sub, code)
    ActivityEvent.objects.create(
        submission=sub,
        kind=ActivityEvent.Kind.SUBMIT,
        secure_browser=is_secure_browser_request(request),
    )
    payload = workspace_payload(request, p, sub)
    if test_summary is not None:
        clean_results = [{k: v for k, v in r.items() if not k.startswith("_")} for r in test_summary["results"]]
        payload["test_summary"] = {
            "total": test_summary["total"],
            "passed": test_summary["passed"],
            "all_passed": test_summary["all_passed"],
            "results": clean_results,
        }
    return Response(payload)


# ---------------------------------------------------------------------------
# Teacher review
# ---------------------------------------------------------------------------
def get_teacher_submission(request, pk) -> Submission:
    sub = get_object_or_404(
        Submission.objects.select_related("practical__subject", "student"),
        pk=pk,
    )
    if request.user.is_admin_role:
        return sub
    if sub.practical and teacher_can_access_practical(request.user, sub.practical):
        return sub
    raise PermissionDenied("You do not manage this submission.")


@api_view(["GET"])
@permission_classes([IsTeacherOrAdmin])
def submission_detail(request, pk):
    sub = get_teacher_submission(request, pk)
    return Response({
        "submission": SubmissionSerializer(sub).data,
        "practical": PracticalSerializer(sub.practical).data if sub.practical else None,
        "versions": VersionSerializer(sub.versions.all(), many=True).data,
        "events": EventSerializer(sub.events.all(), many=True).data,
        "executions": ExecutionSerializer(sub.executions.all(), many=True).data,
        "indicators": compute_indicators(sub),
        "ai_enabled": ai_enabled(),
    })


@api_view(["POST"])
@permission_classes([IsTeacherOrAdmin])
def submission_approve(request, pk):
    sub = get_teacher_submission(request, pk)
    if sub.status not in (Submission.Status.SUBMITTED, Submission.Status.CORRECTION):
        return Response({"detail": "Only submitted work can be approved."}, status=400)
    ex_id = request.data.get("execution_id")
    if ex_id:
        # ERD Note 4: ensure selected execution belongs to this submission
        sub.record_execution = get_object_or_404(Execution, pk=ex_id, submission=sub, code=sub.code)
    sub.result = str(request.data.get("result", "") or sub.result)[:2000]
    sub.teacher_note = str(request.data.get("note", "") or request.data.get("feedback", "") or "")[:2000]
    sub.status = Submission.Status.APPROVED
    sub.approved_at = timezone.now()
    sub.approved_by = request.user
    sub.save()
    return Response(SubmissionSerializer(sub).data)


@api_view(["POST"])
@permission_classes([IsTeacherOrAdmin])
def submission_request_correction(request, pk):
    sub = get_teacher_submission(request, pk)
    if sub.status not in (Submission.Status.SUBMITTED, Submission.Status.APPROVED):
        return Response({"detail": "Nothing to send back."}, status=400)
    sub.status = Submission.Status.CORRECTION
    sub.teacher_note = str(request.data.get("note", "") or request.data.get("feedback", "") or "")[:2000]
    sub.approved_at = None
    sub.approved_by = None
    sub.save()
    return Response(SubmissionSerializer(sub).data)


@api_view(["POST"])
@permission_classes([IsTeacherOrAdmin])
def submission_ai_summary(request, pk):
    sub = get_teacher_submission(request, pk)
    if not sub.practical:
        return Response({"detail": "Practical no longer exists."}, status=400)
    try:
        text = summarize_submission(
            sub.practical.get_language_display(),
            sub.practical.question,
            sub.code,
            compute_indicators(sub),
            sub.versions.count(),
        )
    except AIUnavailable as exc:
        return Response({"detail": str(exc)}, status=503)
    return Response({"summary": text, "note": "AI output is a review aid only, not proof."})


class PassthroughContentNegotiation(BaseContentNegotiation):
    """Allows query parameters like ?format=pdf or ?format=docx without DRF 404ing on content negotiation."""

    def select_renderer(self, request, renderers, format_suffix=None):
        return (renderers[0], renderers[0].media_type)


class PDFRenderer(BaseRenderer):
    media_type = "application/pdf"
    format = "pdf"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data


class DocxRenderer(BaseRenderer):
    media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    format = "docx"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data


def passthrough_conneg(view_func):
    if hasattr(view_func, "cls"):
        view_func.cls.content_negotiation_class = PassthroughContentNegotiation
    return view_func


# ---------------------------------------------------------------------------
# Records (approved practicals only, PDF page slicing, programme templates)
# ---------------------------------------------------------------------------
def _file_response(ctx, kind, filename, pages_spec=""):
    if kind == "docx":
        data = records.build_docx(ctx)
        ctype = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        try:
            data, _, _ = records.build_pdf_with_pages(ctx, pages_spec=pages_spec)
        except records.RecordRangeError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            return Response({"detail": f"PDF generation error: {exc}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        ctype = "application/pdf"
        kind = "pdf"
    resp = HttpResponse(data, content_type=ctype)
    resp["Content-Disposition"] = f'attachment; filename="{filename}.{kind}"'
    return resp


def _filter_approved_by_experiments(subs_qs, all_practicals_qs, exp_spec: str):
    """Ensure only APPROVED experiments can ever be selected."""
    approved_list = list(subs_qs)
    if not (exp_spec or "").strip():
        return approved_list

    exp_nums = records.parse_range_spec(exp_spec, "program numbers")
    by_exp = {s.practical.experiment_no: s for s in approved_list if s.practical}
    existing_exps = set(all_practicals_qs.values_list("experiment_no", flat=True))
    selected = []
    for n in exp_nums:
        if n in by_exp:
            selected.append(by_exp[n])
        elif n in existing_exps:
            raise records.RecordRangeError(f"Exp {n} is not approved yet, so it cannot be printed.")
        else:
            raise records.RecordRangeError(f"Exp {n} does not exist in this classroom.")
    return selected


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def record_overview(request):
    """Student: approved practicals per subject, ready for the record."""
    u = request.user
    if not u.is_student:
        return Response({"detail": "Students only."}, status=403)

    classrooms_out = []
    subjects_out = []
    for subj in Subject.objects.filter(memberships__user=u).select_related("department").prefetch_related("practicals").order_by("code"):
        subs = (
            Submission.objects.filter(student=u, practical__subject=subj, status=Submission.Status.APPROVED)
            .select_related("practical", "approved_by", "record_execution")
            .order_by("practical__experiment_no")
        )
        practicals = subj.practicals.filter(is_published=True)
        lang = practicals.values_list("language", flat=True).first() or ""
        facs = [t.get_full_name() or t.username for t in subj.teachers]
        classrooms_out.append({
            "classroom": {
                "id": subj.id,
                "name": subj.name,
                "course_code": subj.code,
                "subject_name": subj.name,
                "programme_code": subj.department.code if subj.department else "",
                "batch": subj.academic_year,
                "faculty_names": facs,
            },
            "total": practicals.count(),
            "approved": [records.record_entry(s) for s in subs],
        })
        subjects_out.append({
            "subject": {"id": subj.id, "name": subj.name, "code": subj.code, "language": lang},
            "total": practicals.count(),
            "approved": [
                {
                    "submission_id": s.id,
                    "experiment_no": s.practical.experiment_no,
                    "title": s.practical.title,
                    "language": s.practical.language,
                    "approved_at": s.approved_at,
                }
                for s in subs
                if s.practical
            ],
        })

    if request.query_params.get("legacy") == "1":
        return Response(subjects_out)
    return Response({"classrooms": classrooms_out, "subjects": subjects_out})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def record_classroom_preview(request, classroom_id):
    subject = get_object_or_404(Subject.objects.select_related("department"), pk=classroom_id)
    u = request.user
    if u.is_student:
        student = u
        if not SubjectMembership.objects.filter(subject=subject, user=u).exists():
            raise PermissionDenied("You are not enrolled in this subject.")
    else:
        if not teacher_can_access_subject(u, subject):
            raise PermissionDenied("You do not manage this subject.")
        student_id = request.query_params.get("student")
        student = get_object_or_404(User, pk=student_id, role=User.Role.STUDENT) if student_id else None
        if not student:
            return Response({"detail": "student parameter is required."}, status=400)

    subs_qs = (
        Submission.objects.filter(
            student=student,
            practical__subject=subject,
            status=Submission.Status.APPROVED,
        )
        .select_related("practical", "approved_by", "record_execution")
        .order_by("practical__experiment_no")
    )
    entries = [records.record_entry(s) for s in subs_qs]
    return Response({
        "classroom": ClassroomSubjectSerializer(subject, context={"request": request}).data,
        "student": {
            "id": student.id,
            "name": student.get_full_name() or student.username,
            "roll_no": student.roll_no,
        },
        "total_published": subject.practicals.filter(is_published=True).count(),
        "approved": entries,
    })


def _serve_subject_record(
    request,
    subject: Subject,
    *,
    filename_fn,
    missing_student_msg: str,
    empty_msg: str,
    allow_lang: bool = False,
    allow_ranges: bool = True,
):
    """Shared student/faculty record download workflow across record_classroom, records_download, and record_subject."""
    u = request.user
    if u.is_student:
        student = u
        if not SubjectMembership.objects.filter(subject=subject, user=u).exists():
            raise PermissionDenied("You are not enrolled in this subject.")
    else:
        if not teacher_can_access_subject(u, subject):
            raise PermissionDenied("You do not manage this subject.")
        stu_param = request.query_params.get("student") or request.GET.get("student")
        if stu_param in (None, ""):
            return Response({"detail": missing_student_msg}, status=status.HTTP_400_BAD_REQUEST)
        student = get_object_or_404(User, pk=_parse_int(stu_param, "student"), role=User.Role.STUDENT)

    subs_qs = (
        Submission.objects.filter(
            student=student,
            practical__subject=subject,
            status=Submission.Status.APPROVED,
        )
        .select_related("practical", "approved_by", "record_execution")
        .order_by("practical__experiment_no")
    )
    lang = None
    if allow_lang:
        lang = request.query_params.get("language") or request.GET.get("language")
        if lang:
            subs_qs = subs_qs.filter(practical__language=lang.lower().strip())
    if not subs_qs.exists():
        return Response({"detail": empty_msg}, status=status.HTTP_404_NOT_FOUND)

    exp_spec = request.query_params.get("experiments") or request.query_params.get("exp") or ""
    pages_spec = request.query_params.get("pages") or ""
    if allow_ranges:
        try:
            selected_subs = _filter_approved_by_experiments(subs_qs, subject.practicals.filter(is_published=True), exp_spec)
        except records.RecordRangeError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    else:
        selected_subs = list(subs_qs)

    ctx = records.record_context(student, subject, selected_subs)
    fmt = (
        request.query_params.get("format")
        or request.query_params.get("type")
        or request.GET.get("format")
        or request.GET.get("type", "pdf")
    ).lower().strip()
    return _file_response(ctx, fmt, filename_fn(student, subject, lang), pages_spec=pages_spec if (allow_ranges and fmt != "docx") else "")


@passthrough_conneg
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@renderer_classes([JSONRenderer, PDFRenderer, DocxRenderer])
def record_classroom(request, classroom_id):
    subject = get_object_or_404(Subject.objects.select_related("department"), pk=classroom_id)
    return _serve_subject_record(
        request,
        subject,
        filename_fn=lambda st, subj, _lang: f"LabRecord_{st.roll_no or st.username}_{subj.code}",
        missing_student_msg="student parameter is required for faculty.",
        empty_msg="No approved practicals yet for this subject.",
    )


@passthrough_conneg
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@renderer_classes([JSONRenderer, PDFRenderer, DocxRenderer])
def records_download(request):
    classroom_id = request.query_params.get("classroom_id")
    if classroom_id:
        return record_classroom(request._request, classroom_id)

    subject_id = request.query_params.get("subject_id") or request.GET.get("subject_id")
    if not subject_id:
        return Response(
            {"detail": "subject_id or classroom_id parameter is required.", "code": "subject_id_required"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    subject = get_object_or_404(Subject.objects.select_related("department"), pk=subject_id)
    return _serve_subject_record(
        request,
        subject,
        filename_fn=lambda st, subj, lang: f"LabRecord_{subj.code}_{st.roll_no or st.username}" + (f"_{lang}" if lang else ""),
        missing_student_msg="student parameter is required for teachers.",
        empty_msg=f"No approved practicals found for {subject.code} · {subject.name}.",
        allow_lang=True,
    )


@passthrough_conneg
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@renderer_classes([JSONRenderer, PDFRenderer, DocxRenderer])
def record_subject(request, subject_id):
    subject = get_object_or_404(Subject.objects.select_related("department"), pk=subject_id)
    return _serve_subject_record(
        request,
        subject,
        filename_fn=lambda st, subj, _lang: f"LabRecord_{subj.code}_{st.roll_no or st.username}",
        missing_student_msg="Query parameter 'student' is required.",
        empty_msg="No approved practicals yet.",
        allow_lang=True,
        allow_ranges=False,
    )


@passthrough_conneg
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@renderer_classes([JSONRenderer, PDFRenderer, DocxRenderer])
def record_single(request, pk):
    sub = get_object_or_404(
        Submission.objects.select_related("practical__subject", "student", "student__batch", "student__department"),
        pk=pk,
        status=Submission.Status.APPROVED,
    )
    u = request.user
    if u.is_student and sub.student_id != u.id:
        raise PermissionDenied()
    if not u.is_student and not (sub.practical and teacher_can_access_practical(u, sub.practical)):
        raise PermissionDenied()
    if not sub.practical:
        return Response({"detail": "Practical no longer exists."}, status=404)
    ctx = records.record_context(sub.student, sub.practical.subject, [sub])
    exp_no = sub.practical.experiment_no
    name = f"Exp{exp_no}_{sub.student.roll_no or sub.student.username}"
    return _file_response(ctx, request.query_params.get("type", "pdf"), name)


# ---------------------------------------------------------------------------
# Admin Dashboard & User Monitoring
# ---------------------------------------------------------------------------
@api_view(["GET"])
@permission_classes([IsAdminRole])
def admin_overview(request):
    raw_dept = request.query_params.get("department")
    dept_id = _parse_int(raw_dept, "department") if raw_dept not in (None, "") else None
    raw_batch = request.query_params.get("batch")
    batch_id = _parse_int(raw_batch, "batch") if raw_batch not in (None, "") else None
    year = (request.query_params.get("academic_year") or "").strip()
    raw_sem = request.query_params.get("semester")
    sem = _parse_semester(raw_sem, "semester") if raw_sem not in (None, "") else None

    departments = list(Department.objects.all())
    batches_qs = Batch.objects.select_related("department").all()
    if dept_id is not None:
        batches_qs = batches_qs.filter(department_id=dept_id)
    if batch_id is not None:
        batches_qs = batches_qs.filter(pk=batch_id)
    if year:
        batches_qs = batches_qs.filter(name__iexact=year)
    if sem is not None:
        batches_qs = batches_qs.filter(semester=sem)
    batches = list(batches_qs)

    students_qs = User.objects.filter(role=User.Role.STUDENT).select_related("department", "batch")
    faculty_qs = User.objects.filter(role=User.Role.TEACHER).select_related("department")
    subjects_qs = Subject.objects.select_related("department").prefetch_related("memberships__user", "practicals")
    practicals_qs = Practical.objects.select_related("subject", "created_by")
    submissions_qs = Submission.objects.select_related("student", "practical", "approved_by")

    if dept_id is not None:
        students_qs = students_qs.filter(department_id=dept_id)
        faculty_qs = faculty_qs.filter(department_id=dept_id)
        subjects_qs = subjects_qs.filter(department_id=dept_id)
        practicals_qs = practicals_qs.filter(subject__department_id=dept_id)
        submissions_qs = submissions_qs.filter(practical__subject__department_id=dept_id)
    if batch_id is not None:
        batch_obj = Batch.objects.filter(pk=batch_id).first()
        students_qs = students_qs.filter(batch_id=batch_id)
        submissions_qs = submissions_qs.filter(student__batch_id=batch_id)
        if batch_obj is not None:
            faculty_qs = faculty_qs.filter(department_id=batch_obj.department_id)
            subjects_qs = subjects_qs.filter(
                department_id=batch_obj.department_id,
                academic_year__iexact=batch_obj.name,
                semester=batch_obj.semester,
            )
            practicals_qs = practicals_qs.filter(
                subject__department_id=batch_obj.department_id,
                subject__academic_year__iexact=batch_obj.name,
                subject__semester=batch_obj.semester,
            )
        else:
            faculty_qs = faculty_qs.none()
            subjects_qs = subjects_qs.none()
            practicals_qs = practicals_qs.none()
    if year:
        students_qs = students_qs.filter(batch__name__iexact=year)
        subjects_qs = subjects_qs.filter(academic_year__iexact=year)
        practicals_qs = practicals_qs.filter(subject__academic_year__iexact=year)
        submissions_qs = submissions_qs.filter(practical__subject__academic_year__iexact=year)
    if sem is not None:
        students_qs = students_qs.filter(batch__semester=sem)
        subjects_qs = subjects_qs.filter(semester=sem)
        practicals_qs = practicals_qs.filter(subject__semester=sem)
        submissions_qs = submissions_qs.filter(practical__subject__semester=sem)

    students = list(students_qs)
    faculty = list(faculty_qs)
    subjects = list(subjects_qs)
    practicals = list(practicals_qs)
    recent_subs = list(submissions_qs.order_by("-updated_at")[:50])

    sub_status_counts = dict(submissions_qs.values_list("status").annotate(c=Count("id")))
    years = {b.name for b in batches}
    kpis = {
        "total_departments": len(departments),
        "total_academic_years": len(years),
        "total_batches": len(batches),
        "programmes": [d.code for d in departments],
        "total_students": len(students),
        "active_students": sum(1 for s in students if s.is_active),
        "pending_students": sum(1 for s in students if s.status == User.AccountStatus.PENDING_ACTIVATION),
        "disabled_students": sum(1 for s in students if s.status == User.AccountStatus.DISABLED or not s.is_active),
        "total_faculty": len(faculty),
        "active_faculty": sum(1 for f in faculty if f.is_active),
        "pending_faculty": sum(1 for f in faculty if f.status == User.AccountStatus.PENDING_ACTIVATION),
        "total_subjects": len(subjects),
        "subjects_without_faculty": sum(1 for s in subjects if not any(m.user.is_teacher for m in s.memberships.all())),
        "total_practicals": len(practicals),
        "published_practicals": sum(1 for p in practicals if p.is_published),
        "total_submissions": sum(sub_status_counts.values()),
        "in_progress_submissions": sub_status_counts.get(Submission.Status.IN_PROGRESS, 0),
        "pending_submissions": sub_status_counts.get(Submission.Status.SUBMITTED, 0),
        "correction_submissions": sub_status_counts.get(Submission.Status.CORRECTION, 0),
        "approved_submissions": sub_status_counts.get(Submission.Status.APPROVED, 0),
        "total_executions": Execution.objects.count(),
        "total_question_sections": QuestionSection.objects.count(),
        "total_section_questions": SectionQuestion.objects.count(),
    }

    subj_sub_stats = {
        row["practical__subject_id"]: row
        for row in submissions_qs.filter(practical__isnull=False)
        .values("practical__subject_id")
        .annotate(
            total=Count("id"),
            approved=Count("id", filter=Q(status=Submission.Status.APPROVED)),
            pending=Count("id", filter=Q(status=Submission.Status.SUBMITTED)),
        )
    }

    overview_rows = []
    for s in subjects:
        members = [m.user for m in s.memberships.all()]
        fac_names = [t.get_full_name() or t.username for t in members if t.role == User.Role.TEACHER]
        stu_count = sum(1 for st in members if st.role == User.Role.STUDENT)
        st_stat = subj_sub_stats.get(s.id, {})
        overview_rows.append({
            "kind": "subject",
            "id": s.id,
            "name": s.name,
            "code": s.code,
            "subject_name": s.name,
            "semester": s.semester,
            "academic_year": s.academic_year,
            "department_code": s.department.code,
            "faculty_names": fac_names,
            "academic_label": f"{s.department.code} · {s.academic_year or ('Sem ' + str(s.semester))}",
            "student_count": stu_count,
            "practical_count": s.practicals.count(),
            "submission_count": st_stat.get("total", 0),
            "approved_count": st_stat.get("approved", 0),
            "pending_count": st_stat.get("pending", 0),
        })

    events = []
    for st in students:
        events.append({
            "at": st.date_joined.isoformat(),
            "icon": "cap",
            "who": st.get_full_name() or st.username,
            "role": "Student",
            "text": " was added as a student",
        })
    for fc in faculty:
        events.append({
            "at": fc.date_joined.isoformat(),
            "icon": "user",
            "who": fc.get_full_name() or fc.username,
            "role": "Faculty",
            "text": " was added as faculty",
        })
    for p in practicals:
        who = (p.created_by.get_full_name() or p.created_by.username) if p.created_by else "Faculty"
        events.append({
            "at": p.created_at.isoformat(),
            "icon": "layers",
            "who": who,
            "role": "Faculty",
            "text": f' {"published" if p.is_published else "saved"} the practical “{p.title}”',
        })
    for m in recent_subs:
        title = m.practical.title if m.practical else "Archived Practical"
        if m.submitted_at:
            events.append({
                "at": m.submitted_at.isoformat(),
                "icon": "upload",
                "who": m.student.get_full_name() or m.student.username,
                "role": "Student",
                "text": f' submitted “{title}”',
            })
        if m.approved_by and m.approved_at:
            events.append({
                "at": m.approved_at.isoformat(),
                "icon": "check",
                "who": m.approved_by.get_full_name() or m.approved_by.username,
                "role": "Faculty",
                "text": f' approved {(m.student.get_full_name() or m.student.username)}’s submission of “{title}”',
            })
    for entry in LogEntry.objects.select_related("user").order_by("-action_time")[:15]:
        who = (entry.user.get_full_name() or entry.user.username) if entry.user else "Admin"
        events.append({
            "at": entry.action_time.isoformat(),
            "icon": "user",
            "who": who,
            "role": "Admin",
            "text": f" {entry.change_message or entry.object_repr}",
        })
    events.sort(key=lambda x: x["at"], reverse=True)

    return Response({
        "kpis": kpis,
        "overview_rows": overview_rows,
        "recent_activity": events[:15],
    })


@api_view(["GET"])
@permission_classes([IsAdminRole])
def admin_reports(request):
    """Institution-wide department, batch, and subject completion statistics."""
    dept_users = {
        row["department_id"]: row
        for row in User.objects.filter(department__isnull=False)
        .values("department_id")
        .annotate(
            students=Count("id", filter=Q(role=User.Role.STUDENT)),
            faculty=Count("id", filter=Q(role=User.Role.TEACHER)),
        )
    }
    dept_subs = {
        row["practical__subject__department_id"]: row
        for row in Submission.objects.filter(practical__subject__department__isnull=False)
        .values("practical__subject__department_id")
        .annotate(
            total=Count("id"),
            approved=Count("id", filter=Q(status=Submission.Status.APPROVED)),
            pending=Count("id", filter=Q(status=Submission.Status.SUBMITTED)),
            correction=Count("id", filter=Q(status=Submission.Status.CORRECTION)),
        )
    }
    dept_rows = []
    for d in Department.objects.annotate(
        batch_count=Count("batches", distinct=True),
        subject_count=Count("subjects", distinct=True),
    ):
        u_stat = dept_users.get(d.id, {})
        sub_stats = dept_subs.get(d.id, {})
        dept_rows.append({
            "department_id": d.id,
            "code": d.code,
            "name": d.name,
            "batches": d.batch_count,
            "subjects": d.subject_count,
            "students": u_stat.get("students", 0),
            "faculty": u_stat.get("faculty", 0),
            "submissions_total": sub_stats.get("total", 0),
            "submissions_approved": sub_stats.get("approved", 0),
            "submissions_pending": sub_stats.get("pending", 0),
            "submissions_correction": sub_stats.get("correction", 0),
        })

    batch_students = dict(
        User.objects.filter(role=User.Role.STUDENT, batch__isnull=False)
        .values("batch_id")
        .annotate(c=Count("id"))
        .values_list("batch_id", "c")
    )
    batch_subs = {
        row["student__batch_id"]: row
        for row in Submission.objects.filter(student__batch__isnull=False)
        .values("student__batch_id")
        .annotate(
            total=Count("id"),
            approved=Count("id", filter=Q(status=Submission.Status.APPROVED)),
            pending=Count("id", filter=Q(status=Submission.Status.SUBMITTED)),
        )
    }
    batch_rows = []
    for b in Batch.objects.select_related("department").all():
        sub_stats = batch_subs.get(b.id, {})
        batch_rows.append({
            "batch_id": b.id,
            "name": b.name,
            "department_code": b.department.code,
            "semester": b.semester,
            "students": batch_students.get(b.id, 0),
            "submissions_total": sub_stats.get("total", 0),
            "submissions_approved": sub_stats.get("approved", 0),
            "submissions_pending": sub_stats.get("pending", 0),
        })

    return Response({"departments": dept_rows, "batches": batch_rows})


@api_view(["GET"])
@permission_classes([IsAdminRole])
def admin_activity(request):
    """Unified administrative, academic, submission, and security activity feed."""
    category = (request.query_params.get("category") or "all").lower().strip()
    q = (request.query_params.get("q") or "").strip().lower()
    items = []

    if category in ("all", "admin"):
        for entry in LogEntry.objects.select_related("user", "content_type").order_by("-action_time")[:100]:
            actor = (entry.user.get_full_name() or entry.user.username) if entry.user else "System"
            items.append({
                "at": entry.action_time.isoformat(),
                "category": "admin",
                "icon": "user",
                "who": actor,
                "role": "Admin",
                "text": f" {entry.change_message or entry.object_repr}",
                "target": entry.object_repr,
            })

    if category in ("all", "academic"):
        for d in Department.objects.order_by("-created_at")[:30]:
            items.append({
                "at": d.created_at.isoformat(),
                "category": "academic",
                "icon": "board",
                "who": "Admin",
                "role": "Admin",
                "text": f" added department {d.code} – {d.name}",
                "target": d.code,
            })
        for b in Batch.objects.select_related("department").order_by("-created_at")[:30]:
            items.append({
                "at": b.created_at.isoformat(),
                "category": "academic",
                "icon": "cal",
                "who": "Admin",
                "role": "Admin",
                "text": f" created batch {b.department.code} · {b.name} (Sem {b.semester})",
                "target": b.name,
            })
        for p in Practical.objects.select_related("subject", "created_by").order_by("-created_at")[:50]:
            who = (p.created_by.get_full_name() or p.created_by.username) if p.created_by else "Faculty"
            items.append({
                "at": p.created_at.isoformat(),
                "category": "academic",
                "icon": "layers",
                "who": who,
                "role": "Faculty",
                "text": f' {"published" if p.is_published else "saved"} practical “{p.title}” ({p.subject.code})',
                "target": p.title,
            })

    if category in ("all", "submission"):
        for m in Submission.objects.select_related("student", "practical", "approved_by").order_by("-updated_at")[:60]:
            title = m.practical.title if m.practical else "Archived Practical"
            if m.submitted_at:
                items.append({
                    "at": m.submitted_at.isoformat(),
                    "category": "submission",
                    "icon": "upload",
                    "who": m.student.get_full_name() or m.student.username,
                    "role": "Student",
                    "text": f' submitted “{title}”',
                    "target": title,
                })
            if m.approved_by and m.approved_at:
                items.append({
                    "at": m.approved_at.isoformat(),
                    "category": "submission",
                    "icon": "check",
                    "who": m.approved_by.get_full_name() or m.approved_by.username,
                    "role": "Faculty",
                    "text": f' approved {(m.student.get_full_name() or m.student.username)}’s submission of “{title}”',
                    "target": title,
                })

    if category in ("all", "security"):
        flagged_kinds = [
            ActivityEvent.Kind.PASTE_BLOCKED,
            ActivityEvent.Kind.DROP_BLOCKED,
            ActivityEvent.Kind.SECURE_ALERT,
            ActivityEvent.Kind.RESTRICTED_KEY,
            ActivityEvent.Kind.FULLSCREEN_EXIT,
            ActivityEvent.Kind.PASTE,
        ]
        for ev in ActivityEvent.objects.filter(kind__in=flagged_kinds).select_related("submission__student", "submission__practical").order_by("-created_at")[:60]:
            if ev.kind == ActivityEvent.Kind.PASTE and not (isinstance(ev.detail, dict) and ev.detail.get("blocked")):
                continue
            stu = ev.submission.student
            title = ev.submission.practical.title if ev.submission.practical else "Practical"
            items.append({
                "at": ev.created_at.isoformat(),
                "category": "security",
                "icon": "doc",
                "who": stu.get_full_name() or stu.username,
                "role": "Student",
                "text": f' triggered {ev.get_kind_display().lower()} in “{title}”',
                "target": title,
            })

    if q:
        items = [
            it for it in items
            if q in it["who"].lower() or q in it["text"].lower() or q in (it.get("target") or "").lower()
        ]

    items.sort(key=lambda x: x["at"], reverse=True)
    if request.query_params.get("page") is not None:
        return Response(paginate_collection(request, items, default_page_size=25))
    return Response({"count": len(items), "results": items[:50]})


@api_view(["GET"])
@permission_classes([IsAdminRole])
def admin_user_detail(request, pk):
    u = get_object_or_404(User.objects.select_related("department", "batch"), pk=pk)
    if u.is_teacher:
        taught_subjects = list(
            Subject.objects.filter(memberships__user=u).select_related("department").prefetch_related("practicals")
        )
        subs_taught = Submission.objects.filter(
            practical__subject__in=taught_subjects
        ).select_related("student", "practical", "approved_by").distinct()
        practicals_created = Practical.objects.filter(created_by=u).select_related("subject")
        return Response({
            "user": {
                "id": u.id, "full_name": u.get_full_name() or u.username, "username": u.username,
                "email": u.email, "role": u.role, "designation": u.designation or "Faculty",
                "status": u.status, "is_active": u.is_active,
                "department_name": u.department.name if u.department else "",
            },
            "subjects": [
                {
                    "id": s.id, "code": s.code, "name": s.name, "semester": s.semester,
                    "academic_year": s.academic_year, "department_code": s.department.code,
                    "student_count": s.students.count(),
                }
                for s in taught_subjects
            ],
            "practicals_created": [
                {
                    "id": p.id, "title": p.title,
                    "code": p.subject.code if p.subject else "",
                    "created_at": p.created_at,
                    "submission_count": p.submissions.count(),
                }
                for p in practicals_created
            ],
            "pending_reviews": [
                {
                    "id": s.id, "student_name": s.student.get_full_name() or s.student.username,
                    "practical_title": s.practical.title if s.practical else "Archived Practical",
                    "submitted_at": s.submitted_at,
                }
                for s in subs_taught if s.status == Submission.Status.SUBMITTED
            ],
            "review_history": [
                {
                    "id": s.id, "student_name": s.student.get_full_name() or s.student.username,
                    "practical_title": s.practical.title if s.practical else "Archived Practical",
                    "status": s.status, "teacher_note": s.teacher_note,
                    "reviewed_at": s.approved_at or s.updated_at,
                }
                for s in subs_taught if s.status in (Submission.Status.APPROVED, Submission.Status.CORRECTION)
            ],
        })

    # Student detail
    subjects = list(
        Subject.objects.filter(memberships__user=u).select_related("department").prefetch_related("practicals")
    )
    subs = list(
        Submission.objects.filter(student=u)
        .select_related("practical", "approved_by")
        .order_by("-submitted_at", "-updated_at")
    )
    sub_by_prac = {s.practical_id: s for s in subs if s.practical_id}

    enrolled = []
    total_pracs, approved_pracs = 0, 0
    for s in subjects:
        pr = list(s.practicals.filter(is_published=True).order_by("experiment_no"))
        total_pracs += len(pr)
        done_here = sum(1 for p in pr if sub_by_prac.get(p.id) and sub_by_prac[p.id].status == Submission.Status.APPROVED)
        approved_pracs += done_here
        enrolled.append({
            "kind": "subject",
            "id": s.id,
            "code": s.code,
            "name": s.name,
            "faculty": ", ".join(t.get_full_name() or t.username for t in s.teachers) or "No faculty assigned",
            "practicals": [
                {
                    "id": p.id, "title": p.title,
                    "status": sub_by_prac[p.id].status if p.id in sub_by_prac else "not_started",
                }
                for p in pr
            ],
            "record_status": (
                "No practicals defined yet"
                if not pr
                else ("Ready to generate (all practicals approved)" if done_here == len(pr) else f"Not ready · {done_here} of {len(pr)} practicals approved")
            ),
        })

    return Response({
        "user": {
            "id": u.id, "full_name": u.get_full_name() or u.username, "username": u.username,
            "email": u.email, "role": u.role, "roll_no": u.roll_no,
            "batch_id": u.batch_id,
            "batch": u.batch.name if u.batch else "",
            "semester": u.batch.semester if u.batch else None,
            "department_name": u.department.name if u.department else "",
            "department_code": u.department.code if u.department else "",
            "status": u.status,
            "is_active": u.is_active,
        },
        "summary": {"total": total_pracs, "approved": approved_pracs},
        "enrolled": enrolled,
        "submissions": [
            {
                "id": s.id,
                "practical_title": s.practical.title if s.practical else "Archived Practical",
                "status": s.status,
                "submitted_at": s.submitted_at or s.updated_at,
                "approved_by": (s.approved_by.get_full_name() or s.approved_by.username) if s.approved_by else "",
                "approved_at": s.approved_at,
                "teacher_note": s.teacher_note,
                "code": s.code,
                "event_count": s.events.count(),
            }
            for s in subs
        ],
    })


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------
@api_view(["GET"])
@permission_classes([IsTeacherOrAdmin])
def subject_report(request, subject_id):
    subject = get_object_or_404(Subject, pk=subject_id)
    if not teacher_can_access_subject(request.user, subject):
        raise PermissionDenied()
    n_students = subject.students.count()
    rows = []
    for p in subject.practicals.all():
        counts = dict(p.submissions.values_list("status").annotate(c=Count("id")))
        flagged = sum(1 for s in p.submissions.prefetch_related("events", "versions") if compute_indicators(s))
        rows.append({
            "practical_id": p.id, "experiment_no": p.experiment_no, "title": p.title,
            "language": p.language, "students": n_students,
            "not_started": n_students - sum(counts.values()),
            "in_progress": counts.get("in_progress", 0), "submitted": counts.get("submitted", 0),
            "correction": counts.get("correction", 0), "approved": counts.get("approved", 0),
            "with_indicators": flagged,
        })
    return Response({"subject": {"id": subject.id, "name": subject.name, "code": subject.code}, "rows": rows})


# ---------------------------------------------------------------------------
# Section-wise Question Management
# ---------------------------------------------------------------------------
def _teacher_can_access_section(user, section: QuestionSection) -> bool:
    return user.is_admin_role or SubjectMembership.objects.filter(subject=section.subject, user=user).exists()


def _student_enrolled_in_section(user, section: QuestionSection) -> bool:
    return SubjectMembership.objects.filter(subject=section.subject, user=user).exists()


class QuestionSectionViewSet(viewsets.ModelViewSet):
    """CRUD for question sections. Students get read-only access to their enrolled subjects."""

    permission_classes = [IsAuthenticated]
    serializer_class = QuestionSectionSerializer

    def get_queryset(self):
        u = self.request.user
        qs = QuestionSection.objects.select_related("subject", "created_by").prefetch_related("questions")
        subject = self.request.query_params.get("subject")
        if subject:
            qs = qs.filter(subject_id=_parse_int(subject, "subject"))
        if u.is_admin_role:
            return qs
        return qs.filter(subject__memberships__user=u).distinct()

    def _require_teacher_access(self, section):
        u = self.request.user
        if u.is_student or not _teacher_can_access_section(u, section):
            raise PermissionDenied("You do not teach this subject.")

    def perform_create(self, serializer):
        subject = serializer.validated_data["subject"]
        u = self.request.user
        if u.is_student or not (u.is_admin_role or SubjectMembership.objects.filter(subject=subject, user=u).exists()):
            raise PermissionDenied("You do not teach this subject.")
        serializer.save(created_by=u)

    def perform_update(self, serializer):
        self._require_teacher_access(serializer.instance)
        serializer.save()

    def perform_destroy(self, instance):
        self._require_teacher_access(instance)
        instance.delete()


class SectionQuestionViewSet(viewsets.ModelViewSet):
    """CRUD for individual questions within a section."""

    permission_classes = [IsAuthenticated]
    serializer_class = SectionQuestionSerializer

    def get_queryset(self):
        u = self.request.user
        qs = SectionQuestion.objects.select_related("section__subject")
        section = self.request.query_params.get("section")
        if section:
            qs = qs.filter(section_id=_parse_int(section, "section"))
        if u.is_admin_role:
            return qs
        return qs.filter(section__subject__memberships__user=u).distinct()

    def _require_teacher_access_to_section(self, section):
        u = self.request.user
        if u.is_student or not _teacher_can_access_section(u, section):
            raise PermissionDenied("You do not teach this subject.")

    def perform_create(self, serializer):
        section = serializer.validated_data["section"]
        self._require_teacher_access_to_section(section)
        serializer.save()

    def perform_update(self, serializer):
        self._require_teacher_access_to_section(serializer.instance.section)
        serializer.save()

    def perform_destroy(self, instance):
        self._require_teacher_access_to_section(instance.section)
        instance.delete()


@passthrough_conneg
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@renderer_classes([JSONRenderer, PDFRenderer, DocxRenderer])
def download_section(request, pk):
    section = get_object_or_404(QuestionSection.objects.select_related("subject", "created_by"), pk=pk)
    u = request.user
    if u.is_student:
        if not _student_enrolled_in_section(u, section):
            raise PermissionDenied("You are not enrolled in this subject.")
    else:
        if not _teacher_can_access_section(u, section):
            raise PermissionDenied("You do not teach this subject.")

    questions = section.questions.order_by("question_no")
    kind = request.query_params.get("type", "pdf").lower()
    safe_title = section.title.replace(" ", "_")[:40]
    filename = f"Section{section.section_number}_{safe_title}_{section.subject.code}"

    if kind == "docx":
        data = section_records.build_section_docx(section, questions)
        ctype = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        try:
            data = section_records.build_section_pdf(section, questions)
        except Exception as exc:
            return Response({"detail": f"PDF generation error: {exc}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        ctype = "application/pdf"
        kind = "pdf"

    resp = HttpResponse(data, content_type=ctype)
    resp["Content-Disposition"] = f'attachment; filename="{filename}.{kind}"'
    return resp


def question_portal_view(request):
    """Serves the standalone Question Portal HTML page."""
    return django_render(request, "labs/question_portal.html")


def login_portal_view(request):
    return django_render(request, "labs/login.html")


def admin_portal_view(request):
    return django_render(request, "labs/admin_portal.html")


def faculty_portal_view(request):
    return django_render(request, "labs/faculty_portal.html")


def student_portal_view(request):
    return django_render(request, "labs/student_portal.html")


def activate_view(request):
    return django_render(request, "labs/activate.html")


def reset_password_view(request):
    return django_render(request, "labs/reset_password.html")


def forgot_password_view(request):
    return django_render(request, "labs/forgot_password.html")


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def sample_record_template(request):
    if not (request.user.is_admin_role or request.user.is_teacher):
        raise PermissionDenied("Admin or faculty only.")

    kind = request.query_params.get("type", "record")
    import io as _io
    from docx import Document as _Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH as _ALIGN
    from docx.shared import Pt as _Pt

    doc = _Document()
    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = _Pt(12)

    if kind == "section":
        h = doc.add_paragraph()
        h.alignment = _ALIGN.CENTER
        h.add_run("{{ college_name }}").bold = True
        doc.add_paragraph("{{ college_address }}").alignment = _ALIGN.CENTER
        doc.add_paragraph()
        sub_p = doc.add_paragraph()
        sub_p.alignment = _ALIGN.CENTER
        sub_p.add_run("Subject: {{ subject_code }} – {{ subject_name }}").bold = True
        sec_p = doc.add_paragraph()
        sec_p.alignment = _ALIGN.CENTER
        sec_p.add_run("Section {{ section_number }}: {{ section_title }}").bold = True
        doc.add_paragraph("{{ section_description }}")
        doc.add_paragraph()
        tbl = doc.add_table(rows=1, cols=3)
        tbl.style = "Table Grid"
        hdr = tbl.rows[0].cells
        hdr[0].text, hdr[1].text, hdr[2].text = "Q.No", "Question", "Marks"
        loop_row = tbl.add_row().cells
        loop_row[0].text = "{% for q in questions %}{{ q.question_no }}"
        loop_row[1].text = "{{ q.text }}"
        loop_row[2].text = "{{ q.marks }}{% endfor %}"
        doc.add_paragraph()
        doc.add_paragraph("Approved by: {{ approved_by }}    Date: {{ approved_at }}    Generated: {{ generated_at }}")
        filename = "LABORA_Section_Template_SAMPLE"
    else:
        h = doc.add_paragraph()
        h.alignment = _ALIGN.CENTER
        h.add_run("{{ college_name }}").bold = True
        doc.add_paragraph("{{ college_address }}").alignment = _ALIGN.CENTER
        doc.add_paragraph()
        t = doc.add_paragraph()
        t.alignment = _ALIGN.CENTER
        t.add_run("{{ record_title }}").bold = True
        info_tbl = doc.add_table(rows=0, cols=2)
        info_tbl.style = "Table Grid"
        for label, placeholder in [
            ("Name", "{{ student_name }}"),
            ("Roll No", "{{ roll_no }}"),
            ("Batch", "{{ batch }}"),
            ("Department", "{{ department }}"),
            ("Subject", "{{ subject_code }} – {{ subject_name }}"),
            ("Semester", "{{ semester }}"),
            ("Academic Year", "{{ academic_year }}"),
        ]:
            row = info_tbl.add_row().cells
            row[0].text = label
            row[1].text = placeholder
        doc.add_paragraph()
        doc.add_paragraph("{% for entry in entries %}")
        p = doc.add_paragraph()
        p.add_run("Experiment No: {{ entry.experiment_no }}").bold = True
        p.add_run("          Date: {{ entry.date }}")
        doc.add_paragraph("Title: {{ entry.title }}")
        doc.add_paragraph("Aim: {{ entry.aim }}")
        doc.add_paragraph("Language: {{ entry.language }}")
        doc.add_paragraph("Source Code:\n{{ entry.code }}")
        doc.add_paragraph("Input:\n{{ entry.stdin }}")
        doc.add_paragraph("Output:\n{{ entry.output }}")
        doc.add_paragraph("Result: {{ entry.result }}")
        doc.add_paragraph("Approved by: {{ entry.approved_by }}    Date: {{ entry.approved_on }}")
        doc.add_paragraph("{% endfor %}")
        filename = "LABORA_LabRecord_Template_SAMPLE"

    buf = _io.BytesIO()
    doc.save(buf)
    ctype = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    resp = HttpResponse(buf.getvalue(), content_type=ctype)
    resp["Content-Disposition"] = f'attachment; filename="{filename}.docx"'
    return resp
