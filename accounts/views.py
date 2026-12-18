import io
import logging
import re
import secrets

from django.conf import settings
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.auth import authenticate
from django.contrib.auth.models import update_last_login
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce, Concat
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes, throttle_classes
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken

from labs.secure_browser import is_secure_browser_request

from .docx_editor import docx_to_html, html_to_docx

from .excel_utils import (
    SpreadsheetError,
    build_admin_import_template_xlsx,
    build_batch_student_import_template_xlsx,
    parse_spreadsheet,
)
from .models import Batch, CollegeSettings, Department, Subject, SubjectMembership, User
from .permissions import IsAdminRole, IsTeacherOrAdmin, ReadOnlyOrAdmin
from .serializers import (
    BatchSerializer,
    CollegeSettingsSerializer,
    DepartmentSerializer,
    MeSerializer,
    SubjectMembershipSerializer,
    SubjectSerializer,
    UserSerializer,
    split_full_name,
)


admin_logger = logging.getLogger("labora.admin")


def log_admin_action(actor, obj, action_flag: int, message: str, model_cls=None, obj_id=None, obj_repr=None):
    """Persist an administrative audit entry using Django's built-in LogEntry and server logger."""
    if not actor or not getattr(actor, "is_authenticated", False):
        return
    cls = model_cls or (obj.__class__ if obj is not None else User)
    oid = str(obj_id if obj_id is not None else (getattr(obj, "pk", "") or ""))
    orepr = str(obj_repr if obj_repr is not None else (str(obj) if obj is not None else cls.__name__))[:200]
    admin_logger.info("admin_action actor=%s flag=%s model=%s id=%s msg=%s", actor.username, action_flag, cls.__name__, oid, message)
    try:
        LogEntry.objects.create(
            user_id=actor.pk,
            content_type=ContentType.objects.get_for_model(cls),
            object_id=oid[:200],
            object_repr=orepr,
            action_flag=action_flag,
            change_message=message[:500],
        )
    except Exception:
        admin_logger.exception("Failed to write LogEntry for %s", cls.__name__)


class LoginThrottle(AnonRateThrottle):
    rate = "30/min"


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([LoginThrottle])
def login(request):
    ident = (request.data.get("username") or request.data.get("email") or "").strip()
    password = request.data.get("password", "")
    user = authenticate(username=ident, password=password)
    if user is None and ident:
        by_email = User.objects.filter(email__iexact=ident).first()
        if by_email is not None:
            user = authenticate(username=by_email.username, password=password)
    if user is None or not user.is_active or user.status == User.AccountStatus.DISABLED:
        return Response({"detail": "Invalid username or password."}, status=status.HTTP_401_UNAUTHORIZED)
    if user.is_student and CollegeSettings.load().secure_browser_enabled and not is_secure_browser_request(request):
        return Response(
            {"detail": "Students must sign in from the LABORA Secure Browser.", "code": "secure_browser_required"},
            status=status.HTTP_403_FORBIDDEN,
        )
    update_last_login(None, user)
    refresh = RefreshToken.for_user(user)
    return Response({"access": str(refresh.access_token), "refresh": str(refresh), "user": MeSerializer(user).data})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def me(request):
    return Response(MeSerializer(request.user).data)


@api_view(["GET"])
@permission_classes([AllowAny])
def client_status(request):
    """Lets the UI show whether the server recognised the secure browser."""
    return Response({"secure_browser": is_secure_browser_request(request), "college_name": CollegeSettings.load().college_name})


MAX_TEMPLATE_BYTES = 5 * 1024 * 1024
MAX_LOGO_BYTES = 2 * 1024 * 1024
ALLOWED_LOGO_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def _parse_int(value, field_name: str = "id") -> int:
    """Parse an integer strictly (rejects booleans, decimals, and non-numeric strings)."""
    if isinstance(value, bool):
        raise ValidationError({field_name: f"Invalid {field_name}: must be an integer."})
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        raise ValidationError({field_name: f"Invalid {field_name}: must be a whole integer."})
    raw = str(value or "").strip()
    if not raw or not re.fullmatch(r"-?\d+", raw):
        raise ValidationError({field_name: f"Invalid {field_name}: must be an integer."})
    return int(raw)


def _parse_int_list(values, field_name: str = "ids") -> list[int]:
    """Validate and parse a non-empty list of integers."""
    if not isinstance(values, list) or not values:
        raise ValidationError({"detail": f"Provide a non-empty list of {field_name}."})
    return [_parse_int(v, field_name) for v in values]


def _parse_semester(value, field_name: str = "semester") -> int:
    """Parse and enforce academic semester range 1..10."""
    sem = _parse_int(value, field_name)
    if sem < 1 or sem > 10:
        raise ValidationError({field_name: "Semester must be between 1 and 10."})
    return sem


def paginate_collection(request, items, serialize_fn=None, default_page_size: int = 20):
    """Optionally paginate a QuerySet or sequence when ?page= is passed."""
    page_param = request.query_params.get("page")
    if page_param is None:
        return serialize_fn(items) if serialize_fn else items
    try:
        page = max(1, int(page_param))
        page_size = min(100, max(1, int(request.query_params.get("page_size", default_page_size))))
    except ValueError:
        raise ValidationError({"detail": "Invalid pagination parameters."})
    total = items.count() if hasattr(items, "count") and callable(items.count) and not isinstance(items, (list, tuple)) else len(items)
    start = (page - 1) * page_size
    sliced = items[start:start + page_size]
    return {
        "count": total,
        "page": page,
        "page_size": page_size,
        "results": serialize_fn(sliced) if serialize_fn else list(sliced),
    }


def paginate_always(request, items, serialize_fn=None, default_page_size: int = 20):
    """Always paginate a QuerySet or sequence (defaults to page=1)."""
    raw_page = request.query_params.get("page", "1")
    raw_size = request.query_params.get("page_size", str(default_page_size))
    page = _parse_int(raw_page, "page")
    page_size = _parse_int(raw_size, "page_size")
    if page < 1 or page_size < 1:
        raise ValidationError({"detail": "Invalid pagination parameters."})
    page_size = min(100, page_size)
    total = items.count() if hasattr(items, "count") and callable(items.count) and not isinstance(items, (list, tuple)) else len(items)
    total_pages = max(1, (total + page_size - 1) // page_size)
    start = (page - 1) * page_size
    sliced = items[start:start + page_size]
    return {
        "count": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "results": serialize_fn(sliced) if serialize_fn else list(sliced),
    }


def _student_search_queryset(qs, request):
    """Apply search/filter parameters to a student User queryset."""
    qs = qs.annotate(full_name_db=Concat("first_name", Value(" "), "last_name"))
    dept = request.query_params.get("department")
    if dept:
        qs = qs.filter(department_id=_parse_int(dept, "department"))
    acc_status = (request.query_params.get("status") or "").strip()
    if acc_status:
        qs = qs.filter(status=acc_status)
    is_act = request.query_params.get("is_active")
    if is_act in ("true", "1", "false", "0"):
        qs = qs.filter(is_active=is_act in ("true", "1"))
    q = (request.query_params.get("q") or request.query_params.get("search") or "").strip()
    if q:
        qs = qs.filter(
            Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(full_name_db__icontains=q)
            | Q(roll_no__icontains=q)
            | Q(email__icontains=q)
            | Q(username__icontains=q)
        )
    return qs.order_by("roll_no", "first_name", "username")


def _safe_docx_filename(name: str | None, fallback: str) -> str:
    """Build a sanitized .docx filename from a custom template name or fallback."""
    base_fallback = (fallback or "template.docx").rsplit("/", 1)[-1]
    raw = (name or "").strip()
    if not raw:
        return base_fallback
    if raw.lower().endswith(".docx"):
        raw = raw[:-5]
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", raw).strip(" ._")
    if not stem:
        return base_fallback
    return f"{stem[:80]}.docx"


def _extract_docx_preview(f_obj) -> dict:
    """Extract HTML and structured preview blocks from an uploaded .docx template."""
    fname = f_obj.name.rsplit("/", 1)[-1]
    try:
        size = f_obj.size
    except Exception:
        size = 0
    if not fname.lower().endswith(".docx"):
        return {
            "preview_available": False,
            "filename": fname,
            "size": size,
            "detail": "Inline preview is only supported for .docx files. Download the file to view it.",
            "html": "",
            "blocks": [],
        }
    res = docx_to_html(f_obj)
    if not res.get("preview_available"):
        res.setdefault("detail", "Unable to render inline preview for this file. Download it to inspect locally.")
    return res


def _handle_docx_template_request(request, cs: CollegeSettings, field_name: str, kind: str, response_serializer_fn):
    """Shared GET/DELETE/POST DOCX template management on CollegeSettings."""
    if request.method == "GET":
        f_obj = getattr(cs, field_name)
        if not f_obj:
            return Response({"detail": f"No {kind} template uploaded." if kind else "No template uploaded."}, status=status.HTTP_404_NOT_FOUND)
        if str(request.query_params.get("preview", "")).lower() in ("1", "true", "yes"):
            return Response(_extract_docx_preview(f_obj))
        fname = f_obj.name.rsplit("/", 1)[-1]
        return FileResponse(f_obj.open("rb"), as_attachment=True, filename=fname)

    if request.method == "DELETE":
        f_obj = getattr(cs, field_name)
        if f_obj:
            f_obj.delete(save=False)
        setattr(cs, field_name, None)
        cs.save(update_fields=[field_name])
        log_admin_action(request.user, cs, CHANGE, f"Removed {kind} template")
        return Response(response_serializer_fn())

    f = request.FILES.get("file") or request.FILES.get(field_name)
    if not f:
        return Response({"detail": "Upload a Word document (.docx) as 'file'."}, status=status.HTTP_400_BAD_REQUEST)
    if getattr(f, "size", 0) == 0:
        return Response({"detail": "Uploaded template file is empty."}, status=status.HTTP_400_BAD_REQUEST)
    if getattr(f, "size", 0) > MAX_TEMPLATE_BYTES:
        return Response({"detail": "Template file exceeds the 5 MB limit."}, status=status.HTTP_400_BAD_REQUEST)
    fname = (f.name or "").lower()
    if not (fname.endswith(".docx") or fname.endswith(".doc")):
        return Response(
            {"detail": "Unsupported file type. Please upload a Word document (.doc or .docx)."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if fname.endswith(".docx"):
        try:
            from docx import Document as _DocxDoc
            _DocxDoc(f)
            f.seek(0)
        except Exception:
            return Response(
                {"detail": "The uploaded file is not a valid .docx Word document."},
                status=status.HTTP_400_BAD_REQUEST,
            )
    custom_name = (request.data.get("name") or "").strip()
    if custom_name and fname.endswith(".docx"):
        f.name = _safe_docx_filename(custom_name, f.name)
    old_file = getattr(cs, field_name)
    if old_file:
        old_file.delete(save=False)
    setattr(cs, field_name, f)
    cs.save(update_fields=[field_name])
    log_admin_action(request.user, cs, CHANGE, f"Uploaded {kind} template ({f.name})")
    return Response(response_serializer_fn())


def _resend_pending_invitation(user: User, request, is_faculty: bool):
    """Regenerate and dispatch activation invitation when pending or expired."""
    token = user.resend_activation_invitation()
    _send_invitation_email(user, token, request, is_faculty=is_faculty)


class DepartmentViewSet(viewsets.ModelViewSet):
    serializer_class = DepartmentSerializer
    permission_classes = [ReadOnlyOrAdmin]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_queryset(self):
        qs = Department.objects.annotate(
            _batch_count=Count("batches", distinct=True),
            _subject_count=Count("subjects", distinct=True),
        )
        q = (self.request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q))
        return qs

    def perform_create(self, serializer):
        try:
            dept = serializer.save()
        except IntegrityError:
            raise ValidationError({"detail": "A department with this code already exists."})
        log_admin_action(self.request.user, dept, ADDITION, f"Created department {dept.code}")

    def perform_update(self, serializer):
        try:
            dept = serializer.save()
        except IntegrityError:
            raise ValidationError({"detail": "A department with this code already exists."})
        log_admin_action(self.request.user, dept, CHANGE, f"Updated department {dept.code}")

    def destroy(self, request, *args, **kwargs):
        dept = self.get_object()
        force = str(request.query_params.get("force", "")).lower() in ("1", "true", "yes")
        if not force and (dept.batches.exists() or dept.subjects.exists()):
            return Response(
                {
                    "detail": (
                        f"Department '{dept.code}' has {dept.batches.count()} batch(es) and "
                        f"{dept.subjects.count()} subject(s). Pass ?force=true to delete and cascade."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        dept_id, dept_repr, dept_code = dept.pk, str(dept), dept.code
        resp = super().destroy(request, *args, **kwargs)
        log_admin_action(request.user, None, DELETION, f"Deleted department {dept_code}", model_cls=Department, obj_id=dept_id, obj_repr=dept_repr)
        return resp

    @action(detail=True, methods=["get", "post", "delete"], url_path="template", permission_classes=[IsAuthenticated])
    def template(self, request, pk=None):
        """Compatibility endpoint delegating lab record template management to CollegeSettings."""
        dept = self.get_object()
        cs = CollegeSettings.load()
        if request.method != "GET" and not (request.user.is_admin_role or request.user.is_teacher):
            return Response({"detail": "Only admin or faculty can manage templates."}, status=status.HTTP_403_FORBIDDEN)

        def _dept_payload():
            data = DepartmentSerializer(dept).data
            data["has_record_template"] = bool(cs.record_template)
            return data

        return _handle_docx_template_request(request, cs, "record_template", "record", _dept_payload)


def _batch_annotated_queryset():
    subject_count_subq = (
        Subject.objects.filter(
            department_id=OuterRef("department_id"),
            academic_year=OuterRef("name"),
        )
        .order_by()
        .values("department_id")
        .annotate(c=Count("id"))
        .values("c")[:1]
    )
    return Batch.objects.select_related("department").annotate(
        _student_count=Count("users", filter=Q(users__role=User.Role.STUDENT), distinct=True),
        _subject_count=Coalesce(Subquery(subject_count_subq), 0),
    )


class BatchViewSet(viewsets.ModelViewSet):
    serializer_class = BatchSerializer
    permission_classes = [ReadOnlyOrAdmin]

    def get_queryset(self):
        qs = _batch_annotated_queryset()

        dept = self.request.query_params.get("department")
        if dept:
            qs = qs.filter(department_id=_parse_int(dept, "department"))

        subject_id = self.request.query_params.get("subject")
        if subject_id:
            qs = qs.filter(
                subject_memberships__subject_id=_parse_int(subject_id, "subject")
            )

        sem = self.request.query_params.get("semester")
        if sem:
            qs = qs.filter(semester=_parse_semester(sem, "semester"))

        name = (self.request.query_params.get("name") or "").strip()
        if name:
            qs = qs.filter(name__iexact=name)

        q = (self.request.query_params.get("q") or "").strip()
        if q and self.action == "list":
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(department__code__icontains=q)
                | Q(department__name__icontains=q)
            )

        return qs

    def perform_create(self, serializer):
        try:
            batch = serializer.save()
        except IntegrityError:
            raise ValidationError({"detail": "This batch already exists for the selected department and semester."})
        log_admin_action(self.request.user, batch, ADDITION, f"Created batch {batch}")

    def perform_update(self, serializer):
        try:
            batch = serializer.save()
        except IntegrityError:
            raise ValidationError({"detail": "This batch already exists for the selected department and semester."})
        log_admin_action(self.request.user, batch, CHANGE, f"Updated batch {batch}")

    def destroy(self, request, *args, **kwargs):
        batch = self.get_object()
        force = str(request.query_params.get("force", "")).lower() in ("1", "true", "yes")
        stu_count = batch.users.filter(role=User.Role.STUDENT).count()
        if not force and stu_count > 0:
            return Response(
                {
                    "detail": f"Batch '{batch.name}' has {stu_count} assigned student(s). Pass ?force=true to unlink and delete."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        bid, brepr = batch.pk, str(batch)
        resp = super().destroy(request, *args, **kwargs)
        log_admin_action(request.user, None, DELETION, f"Deleted batch {brepr}", model_cls=Batch, obj_id=bid, obj_repr=brepr)
        return resp

    @action(detail=True, methods=["get"], permission_classes=[IsAdminRole])
    def students(self, request, pk=None):
        batch = self.get_object()
        qs = batch.users.filter(role=User.Role.STUDENT).select_related("department", "batch").order_by("roll_no", "username")
        return Response(UserSerializer(qs, many=True).data)

    @action(detail=True, methods=["post"], url_path="assign-students", permission_classes=[IsAdminRole])
    def assign_students(self, request, pk=None):
        batch = self.get_object()
        student_ids = _parse_int_list(request.data.get("student_ids"), "student_ids")
        with transaction.atomic():
            updated = User.objects.filter(pk__in=student_ids, role=User.Role.STUDENT).update(
                batch=batch,
                department=batch.department,
            )
        batch = self.get_queryset().get(pk=batch.pk)
        log_admin_action(request.user, batch, CHANGE, f"Assigned {updated} student(s) to batch {batch}")
        return Response({"assigned": updated, "batch": BatchSerializer(batch).data})

    @action(detail=True, methods=["post"], permission_classes=[IsAdminRole])
    def promote(self, request, pk=None):
        batch = self.get_object()
        target = request.data.get("semester")
        if target not in (None, ""):
            next_sem = _parse_semester(target, "semester")
        else:
            next_sem = batch.semester + 1
            if next_sem < 1 or next_sem > 10:
                return Response({"detail": "Semester must be between 1 and 10."}, status=status.HTTP_400_BAD_REQUEST)
        batch.semester = next_sem
        try:
            batch.full_clean()
            batch.save(update_fields=["semester"])
        except IntegrityError:
            return Response(
                {"detail": "A batch with this department, name, and semester already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        log_admin_action(request.user, batch, CHANGE, f"Promoted batch {batch.name} to semester {next_sem}")
        return Response(BatchSerializer(batch).data)


class AdminBatchViewSet(BatchViewSet):
    """Admin-only batch cohort and roster management endpoints."""

    permission_classes = [IsAdminRole]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    @action(detail=True, methods=["get", "post"], url_path="students", permission_classes=[IsAdminRole])
    def students(self, request, pk=None):
        batch = self.get_object()
        if request.method == "GET":
            qs = _student_search_queryset(
                batch.users.filter(role=User.Role.STUDENT).select_related("department", "batch"),
                request,
            )
            payload = paginate_always(request, qs, lambda items: UserSerializer(items, many=True).data)
            payload["batch"] = BatchSerializer(batch).data
            return Response(payload)

        raw_ids = _parse_int_list(request.data.get("student_ids"), "student_ids")
        student_ids = list(dict.fromkeys(raw_ids))
        raw_move = request.data.get("move", False)
        move = raw_move is True or str(raw_move).strip().lower() in ("1", "true", "yes")

        users_map = {
            u.id: u
            for u in User.objects.select_related("batch", "batch__department").filter(pk__in=student_ids)
        }
        errors = []
        to_assign = []
        already_in_batch = []
        moved = 0

        for sid in student_ids:
            u = users_map.get(sid)
            if u is None:
                errors.append({"id": sid, "code": "not_found", "message": f"User #{sid} does not exist."})
                continue
            name = u.get_full_name() or u.username
            if u.role != User.Role.STUDENT:
                errors.append({
                    "id": sid,
                    "name": name,
                    "role": u.role,
                    "code": "invalid_role",
                    "message": f"{name} is not a student (role: {u.role_label}).",
                })
                continue
            if u.batch_id == batch.id:
                already_in_batch.append(u)
                continue
            if u.batch_id is not None and not move:
                cur_label = f"{u.batch.department.code} · {u.batch.name}"
                errors.append({
                    "id": sid,
                    "name": name,
                    "roll_no": u.roll_no,
                    "code": "already_assigned",
                    "current_batch_id": u.batch_id,
                    "current_batch": cur_label,
                    "message": f"{name} is already assigned to {cur_label}.",
                })
                continue
            if u.batch_id is not None:
                moved += 1
            to_assign.append(u)

        if errors:
            detail = errors[0]["message"] if len(errors) == 1 else f"{len(errors)} student(s) could not be added to this batch."
            return Response({"detail": detail, "errors": errors, "added": 0}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            if to_assign:
                User.objects.filter(pk__in=[u.id for u in to_assign], role=User.Role.STUDENT).update(
                    batch=batch,
                    department=batch.department,
                )
                log_admin_action(
                    request.user,
                    batch,
                    CHANGE,
                    f"Added {len(to_assign)} student(s) to batch {batch}" + (f" (moved {moved})" if moved else ""),
                )

        refreshed = self.get_queryset().get(pk=batch.pk)
        return Response({
            "added": len(to_assign),
            "moved": moved,
            "already_in_batch": len(already_in_batch),
            "batch": BatchSerializer(refreshed).data,
        })

    @action(detail=True, methods=["get"], url_path="students/import-template", permission_classes=[IsAdminRole])
    def import_template(self, request, pk=None):
        batch = self.get_object()
        data = build_batch_student_import_template_xlsx(batch)
        safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{batch.department.code}_{batch.name}").strip("_")
        return FileResponse(
            io.BytesIO(data),
            as_attachment=True,
            filename=f"labora-batch-{safe_name}-students-template.xlsx",
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    @action(
        detail=True,
        methods=["post"],
        url_path="students/import",
        permission_classes=[IsAdminRole],
        parser_classes=[MultiPartParser, FormParser, JSONParser],
    )
    def import_students(self, request, pk=None):
        batch = self.get_object()
        f = request.FILES.get("file")
        if not f:
            return Response({"detail": "Upload a .csv or .xlsx file as 'file'."}, status=status.HTTP_400_BAD_REQUEST)
        if getattr(f, "size", 0) == 0:
            return Response({"detail": "The uploaded file is empty."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            raw_rows = parse_spreadsheet(f)
        except SpreadsheetError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        res = _parse_admin_import_rows(
            raw_rows,
            "student",
            default_batch_id=batch.id,
            force_batch=batch,
            require_email=True,
        )
        if res["error"]:
            return Response({"detail": res["error"]}, status=status.HTTP_400_BAD_REQUEST)
        if not res["rows"]:
            return Response({"detail": "No student records were found in this file."}, status=status.HTTP_400_BAD_REQUEST)

        raw_preview = request.data.get("preview") if "preview" in request.data else request.query_params.get("preview")
        raw_confirm = request.data.get("confirm") if "confirm" in request.data else request.query_params.get("confirm")
        step = str(request.data.get("step") or request.query_params.get("step") or "").strip().lower()
        is_preview = (
            str(raw_preview).strip().lower() in ("1", "true", "yes")
            or step == "preview"
            or (raw_confirm is not None and str(raw_confirm).strip().lower() in ("0", "false", "no"))
        )

        sanitized_rows = [
            {
                "row": r["row"],
                "name": r["name"],
                "roll_no": r["roll_no"],
                "email": r["email"],
                "username": r["username"],
                "batch_id": batch.id,
                "batch_label": r["batch_label"],
                "status": r["status"],
                "valid": r["status"] == "ok",
                "message": r["message"],
            }
            for r in res["rows"]
        ]
        summary = {
            "total": len(sanitized_rows),
            "valid": sum(1 for r in sanitized_rows if r["status"] == "ok"),
            "invalid": sum(1 for r in sanitized_rows if r["status"] == "miss"),
            "duplicate": sum(1 for r in sanitized_rows if r["status"] == "dup"),
        }

        if is_preview:
            return Response({
                "preview": True,
                "file": f.name,
                "batch_id": batch.id,
                "batch_label": f"{batch.department.code} · {batch.name}",
                "summary": summary,
                "rows": sanitized_rows,
            })

        created, skipped, errors, row_results = 0, 0, [], []
        with transaction.atomic():
            for row in res["rows"]:
                if row["status"] != "ok":
                    skipped += 1
                    errors.append(f"Row {row['row']}: {row['message']}")
                    row_results.append({
                        "row": row["row"],
                        "name": row["name"],
                        "roll_no": row["roll_no"],
                        "email": row["email"],
                        "status": row["status"],
                        "valid": False,
                        "message": row["message"],
                    })
                    continue

                dup_msg = _check_student_db_duplicate(row["email"], row["roll_no"], row["username"])
                if dup_msg:
                    skipped += 1
                    errors.append(f"Row {row['row']}: {dup_msg}")
                    row_results.append({
                        "row": row["row"],
                        "name": row["name"],
                        "roll_no": row["roll_no"],
                        "email": row["email"],
                        "status": "dup",
                        "valid": False,
                        "message": dup_msg,
                    })
                    continue

                u = _create_imported_student(row, batch, batch.department_id, request)
                created += 1
                row_results.append({
                    "row": row["row"],
                    "id": u.id,
                    "name": row["name"],
                    "roll_no": row["roll_no"],
                    "email": row["email"],
                    "status": "created",
                    "valid": True,
                    "message": "Imported and invited",
                })

        log_admin_action(
            request.user,
            batch,
            ADDITION,
            f"Imported {created} student(s) into batch {batch} (skipped {skipped})",
        )
        refreshed = self.get_queryset().get(pk=batch.pk)
        return Response({
            "preview": False,
            "created": created,
            "skipped": skipped,
            "errors": errors,
            "rows": row_results,
            "batch": BatchSerializer(refreshed).data,
        })

    @action(detail=True, methods=["delete"], url_path=r"students/(?P<student_id>[^/.]+)", permission_classes=[IsAdminRole])
    def remove_student(self, request, pk=None, student_id=None):
        batch = self.get_object()
        sid = _parse_int(student_id, "student_id")
        student = User.objects.filter(pk=sid).first()
        if student is None:
            return Response({"detail": "Student not found."}, status=status.HTTP_404_NOT_FOUND)
        if student.role != User.Role.STUDENT:
            return Response({"detail": "Only students can be removed from an academic batch."}, status=status.HTTP_400_BAD_REQUEST)
        if student.batch_id != batch.id:
            return Response({"detail": "Student is not assigned to this batch."}, status=status.HTTP_404_NOT_FOUND)

        with transaction.atomic():
            student.batch = None
            student.full_clean()
            student.save(update_fields=["batch"])
            log_admin_action(
                request.user,
                batch,
                CHANGE,
                f"Removed student {student.get_full_name() or student.username} ({student.roll_no or student.id}) from batch {batch}",
            )

        refreshed = self.get_queryset().get(pk=batch.pk)
        return Response({"removed": True, "student_id": student.id, "batch": BatchSerializer(refreshed).data})


@api_view(["GET"])
@permission_classes([IsAdminRole])
def admin_unassigned_students(request):
    """Searchable paginated list of student accounts not assigned to any batch."""
    qs = _student_search_queryset(
        User.objects.filter(role=User.Role.STUDENT, batch__isnull=True).select_related("department", "batch"),
        request,
    )
    return Response(paginate_always(request, qs, lambda items: UserSerializer(items, many=True).data, default_page_size=50))


class SubjectViewSet(viewsets.ModelViewSet):
    serializer_class = SubjectSerializer
    permission_classes = [ReadOnlyOrAdmin]

    def get_queryset(self):
        u = self.request.user
        qs = Subject.objects.select_related("department").prefetch_related("memberships__user")
        if not u.is_admin_role:
            qs = qs.filter(memberships__user=u).distinct()
        dept = self.request.query_params.get("department")
        if dept:
            qs = qs.filter(department_id=_parse_int(dept, "department"))
        sem = self.request.query_params.get("semester")
        if sem:
            qs = qs.filter(semester=_parse_semester(sem, "semester"))
        year = (self.request.query_params.get("academic_year") or "").strip()
        if year:
            qs = qs.filter(academic_year__iexact=year)
        q = (self.request.query_params.get("q") or self.request.query_params.get("search") or "").strip()
        if q:
            qs = qs.filter(Q(code__icontains=q) | Q(name__icontains=q))
        return qs

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        return Response(paginate_collection(request, qs, lambda items: self.get_serializer(items, many=True).data))

    def perform_create(self, serializer):
        try:
            subj = serializer.save()
        except IntegrityError:
            raise ValidationError({"detail": "A subject with this code already exists for this semester and academic year."})
        log_admin_action(self.request.user, subj, ADDITION, f"Created subject {subj.code}")

    def perform_update(self, serializer):
        try:
            subj = serializer.save()
        except IntegrityError:
            raise ValidationError({"detail": "A subject with this code already exists for this semester and academic year."})
        log_admin_action(self.request.user, subj, CHANGE, f"Updated subject {subj.code}")

    def perform_destroy(self, instance):
        sid, srepr, scode = instance.pk, str(instance), instance.code
        instance.delete()
        log_admin_action(self.request.user, None, DELETION, f"Deleted subject {scode}", model_cls=Subject, obj_id=sid, obj_repr=srepr)

    @action(detail=True, methods=["get"], permission_classes=[IsTeacherOrAdmin])
    def members(self, request, pk=None):
        subject = self.get_object()
        if not request.user.is_admin_role and not SubjectMembership.objects.filter(subject=subject, user=request.user).exists():
            return Response({"detail": "You do not have access to this subject."}, status=status.HTTP_403_FORBIDDEN)
        qs = subject.memberships.select_related("user").order_by("user__role", "user__roll_no", "user__username")
        role = request.query_params.get("role")
        if role:
            qs = qs.filter(user__role=User.Role.TEACHER if role == "faculty" else role)
        return Response(SubjectMembershipSerializer(qs, many=True).data)

    @action(detail=True, methods=["post"], permission_classes=[IsAdminRole])
    def enroll(self, request, pk=None):
        """Enroll students by student_ids or username/roll_no: {"students": ["21MCA01", ...], "student_ids": [1, 2]}."""
        subject = self.get_object()
        raw_student_ids = request.data.get("student_ids")
        if raw_student_ids not in (None, []):
            student_ids = _parse_int_list(raw_student_ids, "student_ids")
        else:
            student_ids = []
        raw_students = request.data.get("students", [])
        if raw_students is None:
            raw_students = []
        if not isinstance(raw_students, list):
            return Response({"detail": "'students' must be a list."}, status=status.HTTP_400_BAD_REQUEST)
        ids = [str(s).strip() for s in raw_students if str(s).strip()]

        enrolled_users = set()
        with transaction.atomic():
            if student_ids:
                for st in User.objects.filter(pk__in=student_ids, role=User.Role.STUDENT):
                    subject.add_student(st)
                    enrolled_users.add(st.id)
            if ids:
                found = list(User.objects.filter(role=User.Role.STUDENT, username__in=ids)) + list(
                    User.objects.filter(role=User.Role.STUDENT, roll_no__in=ids)
                )
                for u in found:
                    subject.add_student(u)
                    enrolled_users.add(u.id)
                matched = {u.username for u in found} | {u.roll_no for u in found}
                not_found = [i for i in ids if i not in matched]
            else:
                not_found = []

        return Response({"enrolled": len(enrolled_users), "not_found": not_found})

    @action(detail=True, methods=["post"], url_path="enroll-batch", permission_classes=[IsAdminRole])
    def enroll_batch(self, request, pk=None):
        """Bulk-enroll all active students of a Batch into this subject."""
        subject = self.get_object()
        batch_id = request.data.get("batch_id")
        if batch_id in (None, ""):
            return Response({"detail": "batch_id is required."}, status=status.HTTP_400_BAD_REQUEST)
        batch = get_object_or_404(Batch, pk=_parse_int(batch_id, "batch_id"))
        students = list(batch.users.filter(role=User.Role.STUDENT, is_active=True))
        with transaction.atomic():
            existing = set(
                SubjectMembership.objects.filter(subject=subject, user_id__in=[s.id for s in students])
                .values_list("user_id", flat=True)
            )
            to_create = [
                SubjectMembership(subject=subject, user=s)
                for s in students
                if s.id not in existing
            ]
            if to_create:
                SubjectMembership.objects.bulk_create(to_create, ignore_conflicts=True)
        log_admin_action(request.user, subject, CHANGE, f"Enrolled {len(to_create)} student(s) from batch {batch.name} into {subject.code}")
        return Response({
            "enrolled": len(to_create),
            "already_enrolled": len(existing),
            "total_batch_students": len(students),
        })

    @action(detail=True, methods=["post"], url_path="remove-student", permission_classes=[IsAdminRole])
    def remove_student(self, request, pk=None):
        subject = self.get_object()
        student_id = request.data.get("student_id")
        if student_id in (None, ""):
            return Response({"detail": "student_id is required."}, status=status.HTTP_400_BAD_REQUEST)
        st = get_object_or_404(User, pk=_parse_int(student_id, "student_id"), role=User.Role.STUDENT)
        subject.remove_student(st)
        return Response({"removed": True, "student_id": st.id})

    @action(detail=True, methods=["post"], url_path="faculty", permission_classes=[IsAdminRole])
    def manage_faculty(self, request, pk=None):
        """Add, remove, or clear faculty assigned to this subject."""
        subject = self.get_object()
        op = (request.data.get("action") or "add").lower()
        faculty_id = request.data.get("faculty_id")
        if op == "clear":
            subject.clear_teachers()
        elif op == "remove" and faculty_id not in (None, ""):
            fac = get_object_or_404(User, pk=_parse_int(faculty_id, "faculty_id"), role=User.Role.TEACHER)
            subject.remove_teacher(fac)
        elif op == "add" and faculty_id not in (None, ""):
            fac = User.objects.filter(pk=_parse_int(faculty_id, "faculty_id"), role=User.Role.TEACHER).first()
            if not fac:
                return Response({"detail": "Faculty member not found."}, status=status.HTTP_404_NOT_FOUND)
            subject.add_teacher(fac)
        else:
            return Response({"detail": "Invalid faculty assignment operation."}, status=status.HTTP_400_BAD_REQUEST)
        log_admin_action(request.user, subject, CHANGE, f"Updated faculty assignment ({op}) for {subject.code}")
        return Response(SubjectSerializer(subject, context={"request": request}).data)


def _norm_header(s: str) -> str:
    return re.sub(r"[\s·\-–—_]+", "", str(s or "").lower())


def _parse_admin_import_rows(
    rows: list[list[str]],
    kind: str,
    default_batch_id=None,
    force_batch=None,
    require_email: bool = False,
):
    """Parse & validate rows for Admin bulk import (students or faculty)."""
    if not rows:
        return {"error": "The file is empty.", "rows": []}

    header_row = [str(c or "").strip() for c in rows[0]]
    has_header = any(re.search(r"name|username|email|roll|reg", h, re.I) for h in header_row)
    data_rows = rows[1:] if has_header else rows

    batches = list(Batch.objects.select_related("department").all())
    default_batch = force_batch
    if default_batch is None and default_batch_id not in (None, ""):
        try:
            default_batch = Batch.objects.select_related("department").get(pk=int(default_batch_id))
        except (Batch.DoesNotExist, ValueError, TypeError):
            pass

    depts = {d.code.upper(): d for d in Department.objects.all()}
    depts_by_name = {d.name.lower(): d for d in Department.objects.all()}

    def find_col(patterns, fallback_idx=None):
        if has_header:
            for idx, h in enumerate(header_row):
                if any(re.search(p, h, re.I) for p in patterns):
                    return idx
            return -1
        return fallback_idx if fallback_idx is not None else -1

    existing_usernames = set(u.lower() for u in User.objects.values_list("username", flat=True))
    existing_emails = set(e.lower() for e in User.objects.exclude(email="").values_list("email", flat=True))
    existing_rolls = set(
        r.lower() for r in User.objects.filter(role=User.Role.STUDENT).exclude(roll_no="").values_list("roll_no", flat=True)
    )

    parsed = []
    seen_emails = set()
    seen_rolls = set()
    seen_usernames = set()

    if kind == "faculty":
        c_name = find_col([r"name"], 0)
        c_email = find_col([r"mail"], 1)
        c_role = find_col([r"design|role|position|title"], 2)
        c_dept = find_col([r"dept|department|prog"], -1)
        c_user = find_col([r"user"], -1)
        c_pw = find_col([r"pass"], -1)
        if has_header:
            missing = [lbl for lbl, col in [("Faculty Name", c_name), ("Email", c_email)] if col < 0]
            if missing:
                return {"error": f"Column not found: {', '.join(missing)}. Check the header row.", "rows": []}
        for r_idx, raw in enumerate(data_rows, start=2 if has_header else 1):
            def cell(i):
                return raw[i].strip() if 0 <= i < len(raw) else ""

            name = cell(c_name)
            email = cell(c_email).lower()
            designation = cell(c_role)
            dept_txt = cell(c_dept)
            dept = depts.get(dept_txt.upper()) or depts_by_name.get(dept_txt.lower())
            uname = (cell(c_user) or email).lower()
            pw = cell(c_pw)
            if not any([name, email, designation, uname]):
                continue
            st, msg = "ok", "Ready"
            if not name or not email:
                st, msg = "miss", "Missing " + ", ".join(k for k, v in [("faculty name", name), ("email", email)] if not v)
            elif not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
                st, msg = "miss", "Invalid email"
            elif email in existing_emails or uname in existing_usernames:
                st, msg = "dup", "Already exists"
            elif email in seen_emails or (uname and uname in seen_usernames):
                st, msg = "dup", "Duplicate in file"
            if st == "ok":
                seen_emails.add(email)
                if uname:
                    seen_usernames.add(uname)
            parsed.append({
                "row": r_idx, "name": name, "email": email, "username": uname,
                "designation": designation or "Faculty",
                "department_id": dept.id if dept else None,
                "password": pw, "status": st, "message": msg,
            })
        return {"error": "", "rows": parsed}

    # Student / general import
    c_user = find_col([r"^username$"], -1)
    c_name = find_col([r"student\s*name|^name$"], 0)
    c_fn = find_col([r"first_?name"], -1)
    c_ln = find_col([r"last_?name"], -1)
    c_roll = find_col([r"roll|reg"], 1)
    c_email = find_col([r"mail"], 2)
    c_batch = find_col([r"batch|class"], 3)
    c_dept = find_col([r"dept|department|prog"], -1)
    c_sem = find_col([r"sem"], -1)
    c_pw = find_col([r"pass"], -1)

    if has_header and c_name < 0 and c_fn < 0 and c_user < 0:
        return {"error": "Column not found: Student Name (or username). Check the header row.", "rows": []}

    for r_idx, raw in enumerate(data_rows, start=2 if has_header else 1):
        def cell(i):
            return raw[i].strip() if 0 <= i < len(raw) else ""

        name = cell(c_name)
        fn = cell(c_fn)
        ln = cell(c_ln)
        if not name and (fn or ln):
            name = f"{fn} {ln}".strip()
        roll_no = cell(c_roll)
        email = cell(c_email).lower()
        uname = (cell(c_user) or email or roll_no).lower()
        batch_txt = cell(c_batch)
        dept_txt = cell(c_dept)
        sem_txt = cell(c_sem)
        pw = cell(c_pw)

        if not any([name, roll_no, email, uname, batch_txt]):
            continue

        matched_batch = None
        if force_batch is not None:
            matched_batch = force_batch
        elif batch_txt:
            nb = _norm_header(batch_txt)
            for b in batches:
                lbl = _norm_header(f"{b.department.code}{b.name}")
                if nb in (_norm_header(b.name), lbl):
                    matched_batch = b
                    break
        elif default_batch:
            matched_batch = default_batch

        dept = (
            (matched_batch.department if matched_batch else None)
            or depts.get(dept_txt.upper())
            or depts_by_name.get(dept_txt.lower())
            or (default_batch.department if default_batch else None)
        )
        batch_label = f"{matched_batch.department.code} · {matched_batch.name}" if matched_batch else (batch_txt or "")

        st, msg = "ok", "Ready"
        missing_fields = []
        if not name:
            missing_fields.append("student name")
        if not roll_no and c_user < 0:
            missing_fields.append("roll number")
        if require_email and not email:
            missing_fields.append("email")
        if missing_fields:
            st, msg = "miss", "Missing " + ", ".join(missing_fields)
        elif email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            st, msg = "miss", "Invalid email"
        elif force_batch is None and batch_txt and not matched_batch and not dept:
            st, msg = "miss", "Unknown batch"
        elif not matched_batch and not dept and not batch_txt and default_batch is None and c_user < 0:
            st, msg = "miss", "No batch selected"
        elif (roll_no and roll_no.lower() in existing_rolls) or (email and email in existing_emails) or (uname and uname in existing_usernames):
            st, msg = "dup", "Already exists"

        parsed_sem = None
        if force_batch is not None:
            parsed_sem = force_batch.semester
        elif sem_txt:
            if re.fullmatch(r"-?\d+", sem_txt):
                parsed_sem = int(sem_txt)
                if parsed_sem < 1 or parsed_sem > 10:
                    st, msg = "miss", "Semester must be between 1 and 10"
            else:
                st, msg = "miss", "Semester must be between 1 and 10"
        else:
            parsed_sem = matched_batch.semester if matched_batch else None

        if st == "ok":
            roll_key = roll_no.lower() if roll_no else ""
            if (roll_key and roll_key in seen_rolls) or (email and email in seen_emails) or (uname and uname in seen_usernames):
                st, msg = "dup", "Duplicate in file"
            else:
                if roll_key:
                    seen_rolls.add(roll_key)
                if email:
                    seen_emails.add(email)
                if uname:
                    seen_usernames.add(uname)

        parsed.append({
            "row": r_idx,
            "name": name,
            "first_name": fn,
            "last_name": ln,
            "roll_no": roll_no,
            "email": email,
            "username": uname,
            "batch_id": matched_batch.id if matched_batch else None,
            "batch_name": matched_batch.name if matched_batch else batch_txt,
            "batch_label": batch_label,
            "department_id": dept.id if dept else None,
            "semester": parsed_sem,
            "password": pw,
            "status": st,
            "message": msg,
        })
    return {"error": "", "rows": parsed}


def _check_student_db_duplicate(email: str, roll_no: str, username: str) -> str:
    if email and User.objects.filter(email__iexact=email).exists():
        return f"User with email {email} already exists."
    if roll_no and User.objects.filter(role=User.Role.STUDENT, roll_no__iexact=roll_no).exists():
        return f"Student with roll number {roll_no} already exists."
    if username and User.objects.filter(username__iexact=username).exists():
        return f"User with username {username} already exists."
    return ""


def _create_imported_student(row: dict, batch_obj, dept_id, request) -> User:
    fn = row["first_name"]
    ln = row["last_name"]
    if not fn and row["name"]:
        fn, ln = split_full_name(row["name"])
    u = User(
        username=row["username"],
        first_name=fn,
        last_name=ln,
        email=row["email"],
        role=User.Role.STUDENT,
        roll_no=row["roll_no"],
        batch=batch_obj,
        department_id=dept_id or (batch_obj.department_id if batch_obj else None),
        status=User.AccountStatus.PENDING_ACTIVATION,
    )
    if row.get("password"):
        u.set_password(row["password"])
        u.status = User.AccountStatus.ACTIVE
        u.save()
    else:
        u.set_unusable_password()
        u.save()
        if u.email:
            token = u.generate_activation_token()
            classroom_label = f"{batch_obj.department.code} · {batch_obj.name}" if batch_obj else None
            _send_invitation_email(u, token, request, is_faculty=False, classroom_name=classroom_label)
    return u


class UserViewSet(viewsets.ModelViewSet):
    serializer_class = UserSerializer
    permission_classes = [IsAdminRole]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_queryset(self):
        qs = User.objects.select_related("department", "batch").order_by("role", "roll_no", "username")
        role = self.request.query_params.get("role")
        if role:
            qs = qs.filter(role=User.Role.TEACHER if role == "faculty" else role)
        batch = self.request.query_params.get("batch")
        if batch:
            if str(batch).isdigit():
                qs = qs.filter(batch_id=int(batch))
            else:
                qs = qs.filter(batch__name=batch)
        dept = self.request.query_params.get("department")
        if dept:
            qs = qs.filter(department_id=_parse_int(dept, "department"))
        subject_id = self.request.query_params.get("subject")
        if subject_id:
            qs = qs.filter(subject_memberships__subject_id=_parse_int(subject_id, "subject"))
        sem = self.request.query_params.get("semester")
        if sem:
            qs = qs.filter(batch__semester=_parse_semester(sem, "semester"))
        acc_status = (self.request.query_params.get("status") or "").strip()
        if acc_status:
            qs = qs.filter(status=acc_status)
        is_act = self.request.query_params.get("is_active")
        if is_act in ("true", "1", "false", "0"):
            qs = qs.filter(is_active=is_act in ("true", "1"))
        q = (self.request.query_params.get("q") or self.request.query_params.get("search") or "").strip()
        if q:
            qs = qs.filter(
                Q(username__icontains=q)
                | Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
                | Q(email__icontains=q)
                | Q(roll_no__icontains=q)
                | Q(designation__icontains=q)
            )
        return qs

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        return Response(paginate_collection(request, qs, lambda items: self.get_serializer(items, many=True).data))

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        has_password = bool((request.data.get("password") or "").strip())
        try:
            user = serializer.save()
        except IntegrityError:
            raise ValidationError({"detail": "A user with this username or email already exists."})

        if has_password:
            log_admin_action(request.user, user, ADDITION, f"Created {user.role_label.lower()} {user.username}")
        elif user.role in [User.Role.TEACHER, User.Role.STUDENT]:
            token = user.generate_activation_token()
            _send_invitation_email(user, token, request, is_faculty=user.is_teacher)
            log_admin_action(request.user, user, ADDITION, f"Invited {user.role_label.lower()} {user.email or user.username}")

        return Response(self.get_serializer(user).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.pk == request.user.pk:
            raw_role = request.data.get("role")
            if raw_role not in (None, ""):
                norm_role = User.Role.TEACHER if str(raw_role).lower() == "faculty" else str(raw_role).lower()
                if norm_role != instance.role:
                    return Response(
                        {"detail": "You cannot change your own role."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            if "is_active" in request.data and request.data.get("is_active") in (False, "false", "False", "0", 0):
                return Response(
                    {"detail": "You cannot deactivate your own account."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if str(request.data.get("status") or "").lower() == User.AccountStatus.DISABLED:
                return Response(
                    {"detail": "You cannot deactivate your own account."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        try:
            user = serializer.save()
        except IntegrityError:
            raise ValidationError({"detail": "A user with this username or email already exists."})
        log_admin_action(self.request.user, user, CHANGE, f"Updated user {user.username}")

    @action(detail=True, methods=["post"], url_path="toggle-active")
    def toggle_active(self, request, pk=None):
        user = self.get_object()
        if user.pk == request.user.pk:
            return Response({"detail": "You cannot deactivate your own account."}, status=status.HTTP_400_BAD_REQUEST)
        user.is_active = not user.is_active
        if not user.is_active:
            user.status = User.AccountStatus.DISABLED
        elif user.status == User.AccountStatus.DISABLED:
            user.status = User.AccountStatus.ACTIVE if user.has_usable_password() else User.AccountStatus.PENDING_ACTIVATION
        user.save(update_fields=["is_active", "status"])
        log_admin_action(request.user, user, CHANGE, f"{'Activated' if user.is_active else 'Deactivated'} user {user.username}")
        return Response(UserSerializer(user).data)

    def destroy(self, request, *args, **kwargs):
        user = self.get_object()

        if user.pk == request.user.pk:
            return Response({"detail": "You cannot delete your own account."}, status=status.HTTP_400_BAD_REQUEST)

        if user.is_admin_role:
            admin_count = User.objects.filter(role=User.Role.ADMIN).count()
            if admin_count <= 1:
                return Response({"detail": "Cannot delete the last admin account."}, status=status.HTTP_400_BAD_REQUEST)

        role_lbl = user.role_label
        full_name = user.get_full_name() or user.username
        email = user.email
        uid, urepr = user.pk, str(user)

        SubjectMembership.objects.filter(user=user).delete()
        user.delete()
        log_admin_action(request.user, None, DELETION, f"Deleted {role_lbl.lower()} {full_name} ({email})", model_cls=User, obj_id=uid, obj_repr=urepr)

        return Response({
            "detail": f"{role_lbl} '{full_name}' ({email}) has been permanently deleted."
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="resend-invitation")
    def resend_invitation(self, request, pk=None):
        user = self.get_object()
        if not user.email:
            return Response(
                {"detail": "This user has no email address on file."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if user.status not in (User.AccountStatus.PENDING_ACTIVATION, User.AccountStatus.INVITATION_EXPIRED):
            return Response(
                {"detail": "Account is already active or not pending activation."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        _resend_pending_invitation(user, request, is_faculty=user.is_teacher)
        log_admin_action(request.user, user, CHANGE, f"Resent activation invitation to {user.email}")
        return Response({"detail": "Activation invitation resent successfully."})

    @action(detail=False, methods=["post"], url_path="bulk-status")
    def bulk_status(self, request):
        user_ids = _parse_int_list(request.data.get("user_ids"), "user_ids")
        is_active = bool(request.data.get("is_active", True))
        target_ids = [uid for uid in user_ids if uid != request.user.pk]
        with transaction.atomic():
            if is_active:
                updated = User.objects.filter(pk__in=target_ids).update(
                    is_active=True,
                    status=User.AccountStatus.ACTIVE,
                )
            else:
                updated = User.objects.filter(pk__in=target_ids).update(
                    is_active=False,
                    status=User.AccountStatus.DISABLED,
                )
        return Response({"updated": updated, "is_active": is_active})

    @action(detail=False, methods=["get"], url_path="import-template")
    def import_template(self, request):
        kind = (request.query_params.get("kind") or "student").lower()
        data = build_admin_import_template_xlsx(kind=kind)
        fname = "labora-faculty-template.xlsx" if kind == "faculty" else "labora-students-template.xlsx"
        resp = FileResponse(
            io.BytesIO(data),
            as_attachment=True,
            filename=fname,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        return resp

    @action(detail=False, methods=["post"], url_path="import-preview")
    def import_preview(self, request):
        f = request.FILES.get("file")
        if not f:
            return Response({"detail": "Upload a .csv or .xlsx file as 'file'."}, status=status.HTTP_400_BAD_REQUEST)
        kind = (request.data.get("kind") or request.query_params.get("kind") or "student").lower()
        default_batch = request.data.get("batch_id") or request.query_params.get("batch_id")
        try:
            rows = parse_spreadsheet(f)
        except SpreadsheetError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        res = _parse_admin_import_rows(rows, kind, default_batch)
        if res["error"]:
            return Response({"detail": res["error"]}, status=status.HTTP_400_BAD_REQUEST)
        if not res["rows"]:
            return Response({"detail": "No records were found in this file."}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"file": f.name, "kind": kind, "rows": res["rows"]})

    @action(detail=False, methods=["post"], url_path="import")
    def import_csv(self, request):
        """Import students or faculty from CSV/XLSX (supports both legacy CSV and new demo spreadsheets)."""
        f = request.FILES.get("file")
        if not f:
            return Response({"detail": "Upload a .csv or .xlsx file as 'file'."}, status=status.HTTP_400_BAD_REQUEST)

        kind = (request.data.get("kind") or request.query_params.get("kind") or "student").lower()
        default_batch = request.data.get("batch_id") or request.query_params.get("batch_id")
        try:
            raw_rows = parse_spreadsheet(f)
        except SpreadsheetError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        res = _parse_admin_import_rows(raw_rows, kind, default_batch)
        if res["error"]:
            return Response({"detail": res["error"]}, status=status.HTTP_400_BAD_REQUEST)

        created, skipped, errors = 0, 0, []
        with transaction.atomic():
            for row in res["rows"]:
                if row["status"] != "ok":
                    skipped += 1
                    errors.append(f"Row {row['row']}: {row['message']}")
                    continue
                if kind == "faculty":
                    fn, ln = split_full_name(row["name"])
                    u = User(
                        username=row["username"],
                        first_name=fn,
                        last_name=ln,
                        email=row["email"],
                        role=User.Role.TEACHER,
                        designation=row["designation"],
                        department_id=row.get("department_id"),
                        status=User.AccountStatus.PENDING_ACTIVATION,
                    )
                    if row.get("password"):
                        u.set_password(row["password"])
                        u.status = User.AccountStatus.ACTIVE
                        u.save()
                    else:
                        u.set_unusable_password()
                        u.save()
                        token = u.generate_activation_token()
                        _send_invitation_email(u, token, request, is_faculty=True)
                    created += 1
                else:
                    existing_student = User.objects.filter(email__iexact=row["email"], role=User.Role.STUDENT).first()
                    if existing_student:
                        skipped += 1
                        errors.append(f"Row {row['row']}: Student with email {row['email']} already exists.")
                        continue

                    batch_obj = None
                    if row["batch_id"]:
                        batch_obj = Batch.objects.select_related("department").filter(pk=row["batch_id"]).first()
                    elif row["batch_name"] and row["department_id"]:
                        batch_obj = Batch.objects.select_related("department").filter(
                            name=row["batch_name"], department_id=row["department_id"]
                        ).first()
                    _create_imported_student(row, batch_obj, row["department_id"], request)
                    created += 1

        log_admin_action(
            request.user, None, ADDITION,
            f"Bulk imported {created} {kind} record(s) (skipped {skipped})",
            model_cls=User, obj_id="", obj_repr=f"Bulk {kind} import",
        )
        return Response({"created": created, "skipped": skipped, "errors": errors})


@api_view(["GET", "PUT", "PATCH"])
@permission_classes([IsAuthenticated])
def college_settings(request):
    cs = CollegeSettings.load()
    if request.method == "GET":
        return Response(CollegeSettingsSerializer(cs).data)
    if not request.user.is_admin_role:
        return Response({"detail": "Admin only."}, status=403)
    ser = CollegeSettingsSerializer(cs, data=request.data, partial=True)
    ser.is_valid(raise_exception=True)
    ser.save()
    log_admin_action(request.user, cs, CHANGE, "Updated college settings")
    return Response(ser.data)


@api_view(["GET", "POST", "DELETE"])
@permission_classes([IsAuthenticated])
def college_settings_template(request):
    """Manage official DOCX record/section templates stored on CollegeSettings."""
    cs = CollegeSettings.load()
    kind = (request.query_params.get("type") or request.data.get("type") or "record").lower().strip()
    if kind not in ("record", "section"):
        return Response({"detail": "Template type must be 'record' or 'section'."}, status=status.HTTP_400_BAD_REQUEST)
    field_name = "section_template" if kind == "section" else "record_template"
    if request.method != "GET" and not request.user.is_admin_role:
        return Response({"detail": "Admin only."}, status=status.HTTP_403_FORBIDDEN)
    return _handle_docx_template_request(
        request, cs, field_name, kind, lambda: CollegeSettingsSerializer(cs).data
    )


@api_view(["POST"])
@permission_classes([IsAdminRole])
def college_settings_template_save_content(request):
    """Regenerate and overwrite an existing DOCX template from edited HTML content."""
    cs = CollegeSettings.load()
    kind = (request.data.get("type") or request.query_params.get("type") or "record").lower().strip()
    if kind not in ("record", "section"):
        return Response({"detail": "Template type must be 'record' or 'section'."}, status=status.HTTP_400_BAD_REQUEST)
    field_name = "section_template" if kind == "section" else "record_template"
    existing = getattr(cs, field_name)
    if not existing:
        return Response(
            {"detail": f"No {kind} template uploaded yet. Upload a .docx template first."},
            status=status.HTTP_404_NOT_FOUND,
        )

    html_str = request.data.get("html")
    docx_bytes = html_to_docx(html_str)
    if len(docx_bytes) > MAX_TEMPLATE_BYTES:
        return Response({"detail": "Generated template exceeds the 5 MB limit."}, status=status.HTTP_400_BAD_REQUEST)

    current_name = existing.name.rsplit("/", 1)[-1]
    fallback_name = current_name if current_name.lower().endswith(".docx") else f"{kind}_template.docx"
    target_name = _safe_docx_filename(request.data.get("name"), fallback_name)

    existing.delete(save=False)
    setattr(cs, field_name, ContentFile(docx_bytes, name=target_name))
    cs.save(update_fields=[field_name])
    log_admin_action(request.user, cs, CHANGE, f"Edited {kind} template content ({target_name})")

    updated_file = getattr(cs, field_name)
    return Response({
        "settings": CollegeSettingsSerializer(cs).data,
        "preview": _extract_docx_preview(updated_file),
    })


@api_view(["POST", "DELETE"])
@permission_classes([IsAdminRole])
def college_settings_logo(request):
    """Upload or remove the institution logo on CollegeSettings."""
    cs = CollegeSettings.load()
    if request.method == "DELETE":
        if cs.logo:
            cs.logo.delete(save=False)
        cs.logo = None
        cs.save(update_fields=["logo"])
        log_admin_action(request.user, cs, CHANGE, "Removed college logo")
        return Response(CollegeSettingsSerializer(cs).data)

    f = request.FILES.get("file") or request.FILES.get("logo")
    if not f:
        return Response({"detail": "Upload an image file as 'file'."}, status=status.HTTP_400_BAD_REQUEST)
    if getattr(f, "size", 0) == 0:
        return Response({"detail": "Uploaded logo file is empty."}, status=status.HTTP_400_BAD_REQUEST)
    if getattr(f, "size", 0) > MAX_LOGO_BYTES:
        return Response({"detail": "Logo image exceeds the 2 MB limit."}, status=status.HTTP_400_BAD_REQUEST)
    fname = (f.name or "").lower()
    if not fname.endswith(ALLOWED_LOGO_EXTENSIONS):
        return Response(
            {"detail": "Unsupported image type. Upload a valid PNG, JPG, GIF, or WEBP image."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        from PIL import Image
        img = Image.open(f)
        img.verify()
        f.seek(0)
    except Exception:
        return Response(
            {"detail": "Uploaded file is not a valid image."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if cs.logo:
        cs.logo.delete(save=False)
    cs.logo = f
    cs.save(update_fields=["logo"])
    log_admin_action(request.user, cs, CHANGE, f"Uploaded college logo ({f.name})")
    return Response(CollegeSettingsSerializer(cs).data)


logger = logging.getLogger(__name__)


def _send_invitation_email(user, token, request, is_faculty=False, classroom_name=None):
    """Send activation invitation email. In development, log the link instead of sending email."""
    if not user.email:
        return False
    activation_url = request.build_absolute_uri(f"/activate/?token={token}")
    
    subject = "Activate your LABORA account"
    if is_faculty:
        message = f"""Hello {user.get_full_name() or user.username},

You have been invited to join LABORA as a Faculty member.

Please click the link below to create your password and activate your account:
{activation_url}

This link will expire in 48 hours.

Once activated, you can sign in at LABORA using your registered email and the password you create.

Regards,
LABORA Team
"""
    else:
        message = f"""Hello {user.get_full_name() or user.username},

You have been added to a classroom in LABORA by your faculty.

Please click the link below to create your password and activate your account:
{activation_url}

This link will expire in 48 hours.

Once activated, you can sign in at LABORA using your registered email and the password you create.
{f"You will have access to the classroom: {classroom_name}." if classroom_name else ""}

Regards,
LABORA Team
"""
    
    # Check if email backend is configured
    email_backend = getattr(settings, 'EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend')
    
    # In development with console backend, log the activation link instead of sending email
    if email_backend == 'django.core.mail.backends.console.EmailBackend':
        logger.info(f"[DEV MODE] Activation email for {user.email}: {activation_url}")
        print(f"\n{'='*60}")
        print(f"[DEV MODE] ACTIVATION LINK for {user.email} ({'Faculty' if is_faculty else 'Student'}):")
        print(f"{activation_url}")
        print(f"{'='*60}\n")
        return True
    
    try:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL if hasattr(settings, 'DEFAULT_FROM_EMAIL') else None,
            [user.email],
            fail_silently=False,
        )
        return True
    except Exception as e:
        logger.error(f"Failed to send activation email to {user.email}: {e}")
        return False


def _send_password_reset_email(user, token, request):
    """Send password reset email. In development, log the link instead of sending email."""
    reset_url = request.build_absolute_uri(f"/reset-password/?token={token}")
    
    subject = "Reset your LABORA password"
    message = f"""Hello {user.get_full_name() or user.username},

You requested to reset your LABORA password.

Please click the link below to create a new password:
{reset_url}

This link will expire in 2 hours.

If you didn't request this, please ignore this email.

Regards,
LABORA Team
"""
    
    email_backend = getattr(settings, 'EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend')
    
    if email_backend == 'django.core.mail.backends.console.EmailBackend':
        logger.info(f"[DEV MODE] Password reset email for {user.email}: {reset_url}")
        print(f"\n{'='*60}")
        print(f"[DEV MODE] PASSWORD RESET LINK for {user.email}:")
        print(f"{reset_url}")
        print(f"{'='*60}\n")
        return True
    
    try:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL if hasattr(settings, 'DEFAULT_FROM_EMAIL') else None,
            [user.email],
            fail_silently=False,
        )
        return True
    except Exception as e:
        logger.error(f"Failed to send password reset email to {user.email}: {e}")
        return False


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([AnonRateThrottle])
def activate_account(request):
    """Activate account using token from invitation email."""
    token = (request.data.get("token") or "").strip()
    password = request.data.get("password", "")
    confirm_password = request.data.get("confirm_password", "")
    
    if not token:
        return Response({"detail": "Activation token is required."}, status=status.HTTP_400_BAD_REQUEST)
    
    if not password:
        return Response({"detail": "Password is required."}, status=status.HTTP_400_BAD_REQUEST)
    
    if password != confirm_password:
        return Response({"detail": "Passwords do not match."}, status=status.HTTP_400_BAD_REQUEST)
    
    if len(password) < 8:
        return Response({"detail": "Password must be at least 8 characters."}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        user = User.objects.get(activation_token=token)
    except User.DoesNotExist:
        return Response({"detail": "Invalid or expired activation link."}, status=status.HTTP_400_BAD_REQUEST)
    
    if not user.verify_activation_token(token):
        return Response({"detail": "Invalid or expired activation link."}, status=status.HTTP_400_BAD_REQUEST)
    
    user.activate_account(password)
    
    return Response({"detail": "Account activated successfully. You can now sign in."})


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([AnonRateThrottle])
def resend_activation(request):
    """Resend activation invitation."""
    email = (request.data.get("email") or "").strip().lower()
    
    if not email:
        return Response({"detail": "Email is required."}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        # Don't reveal if email exists
        return Response({"detail": "If an account with that email exists and is pending activation, a new invitation has been sent."})
    
    if user.status != User.AccountStatus.PENDING_ACTIVATION and user.status != User.AccountStatus.INVITATION_EXPIRED:
        return Response({"detail": "Account is already active or not pending activation."}, status=status.HTTP_400_BAD_REQUEST)
    
    token = user.resend_activation_invitation()
    _send_invitation_email(user, token, request, is_faculty=user.is_teacher)
    
    return Response({"detail": "If an account with that email exists and is pending activation, a new invitation has been sent."})


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([AnonRateThrottle])
def forgot_password(request):
    """Request password reset."""
    email = (request.data.get("email") or "").strip().lower()
    
    if not email:
        return Response({"detail": "Email is required."}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        # Don't reveal if email exists
        return Response({"detail": "If an account with that email exists, a password reset link has been sent."})
    
    if user.status != User.AccountStatus.ACTIVE:
        return Response({"detail": "Account is not active. Please activate your account first."}, status=status.HTTP_400_BAD_REQUEST)
    
    token = user.generate_password_reset_token()
    _send_password_reset_email(user, token, request)
    
    return Response({"detail": "If an account with that email exists, a password reset link has been sent."})


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([AnonRateThrottle])
def reset_password(request):
    """Reset password using token from reset email."""
    token = (request.data.get("token") or "").strip()
    password = request.data.get("password", "")
    confirm_password = request.data.get("confirm_password", "")
    
    if not token:
        return Response({"detail": "Reset token is required."}, status=status.HTTP_400_BAD_REQUEST)
    
    if not password:
        return Response({"detail": "Password is required."}, status=status.HTTP_400_BAD_REQUEST)
    
    if password != confirm_password:
        return Response({"detail": "Passwords do not match."}, status=status.HTTP_400_BAD_REQUEST)
    
    if len(password) < 8:
        return Response({"detail": "Password must be at least 8 characters."}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        user = User.objects.get(password_reset_token=token)
    except User.DoesNotExist:
        return Response({"detail": "Invalid or expired reset link."}, status=status.HTTP_400_BAD_REQUEST)
    
    if not user.verify_password_reset_token(token):
        return Response({"detail": "Invalid or expired reset link."}, status=status.HTTP_400_BAD_REQUEST)
    
    user.reset_password(password)
    
    return Response({"detail": "Password reset successfully. You can now sign in with your new password."})


@api_view(["POST"])
@permission_classes([IsAdminRole])
def invite_faculty(request):
    """Admin invites a new faculty member."""
    full_name = (request.data.get("full_name") or "").strip()
    email = (request.data.get("email") or "").strip().lower()
    designation = (request.data.get("designation") or "Assistant Professor").strip()
    department_id = request.data.get("department")
    
    if not full_name:
        return Response({"detail": "Full name is required."}, status=status.HTTP_400_BAD_REQUEST)
    
    if not email or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return Response({"detail": "Valid email is required."}, status=status.HTTP_400_BAD_REQUEST)
    
    if User.objects.filter(email__iexact=email).exists():
        return Response({"detail": "A user with this email already exists."}, status=status.HTTP_400_BAD_REQUEST)
    
    department = None
    if department_id not in (None, ""):
        try:
            department = Department.objects.get(pk=_parse_int(department_id, "department"))
        except (Department.DoesNotExist, ValidationError):
            return Response({"detail": "Selected department does not exist."}, status=status.HTTP_400_BAD_REQUEST)
    
    fn, ln = split_full_name(full_name)
    uname = email
    
    # Ensure unique username
    base_uname = uname
    counter = 1
    while User.objects.filter(username__iexact=uname).exists():
        uname = f"{base_uname}{counter}"
        counter += 1
    
    user = User(
        username=uname,
        email=email,
        first_name=fn,
        last_name=ln,
        role=User.Role.TEACHER,
        designation=designation,
        department=department,
    )
    user.set_unusable_password()
    user.save()
    
    # Generate activation token and send invitation
    token = user.generate_activation_token()
    _send_invitation_email(user, token, request, is_faculty=True)
    log_admin_action(request.user, user, ADDITION, f"Invited faculty {user.email}")
    
    return Response({
        "detail": "Faculty invited successfully. An activation link has been sent to their email.",
        "user": UserSerializer(user).data
    }, status=status.HTTP_201_CREATED)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def resend_faculty_invitation(request, pk=None):
    """Resend faculty invitation (Admin only)."""
    if not request.user.is_admin_role:
        return Response({"detail": "Admin only."}, status=status.HTTP_403_FORBIDDEN)
    
    try:
        user = User.objects.get(pk=pk, role=User.Role.TEACHER)
    except User.DoesNotExist:
        return Response({"detail": "Faculty not found."}, status=status.HTTP_404_NOT_FOUND)
    
    if user.status != User.AccountStatus.PENDING_ACTIVATION and user.status != User.AccountStatus.INVITATION_EXPIRED:
        return Response({"detail": "Faculty account is already active or not pending activation."}, status=status.HTTP_400_BAD_REQUEST)

    _resend_pending_invitation(user, request, is_faculty=True)
    return Response({"detail": "Invitation resent successfully."})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def resend_student_invitation(request, pk=None):
    """Resend student invitation (Faculty/Admin)."""
    try:
        user = User.objects.get(pk=pk, role=User.Role.STUDENT)
    except User.DoesNotExist:
        return Response({"detail": "Student not found."}, status=status.HTTP_404_NOT_FOUND)
    
    # Check permission - only admin or faculty who manages the student's classroom
    if not request.user.is_admin_role and not request.user.is_teacher:
        return Response({"detail": "Permission denied."}, status=status.HTTP_403_FORBIDDEN)
    
    if user.status != User.AccountStatus.PENDING_ACTIVATION and user.status != User.AccountStatus.INVITATION_EXPIRED:
        return Response({"detail": "Student account is already active or not pending activation."}, status=status.HTTP_400_BAD_REQUEST)

    _resend_pending_invitation(user, request, is_faculty=False)
    return Response({"detail": "Invitation resent successfully."})
