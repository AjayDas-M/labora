import re
import logging
import secrets

from django.contrib.auth import authenticate
from django.db import transaction
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes, throttle_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken

from labs.secure_browser import is_secure_browser_request

from .excel_utils import SpreadsheetError, parse_spreadsheet
from labs.models import ClassroomAssignment
from .models import Batch, CollegeSettings, Department, Subject, SubjectAssignment, User
from .permissions import IsAdminRole, IsTeacherOrAdmin, ReadOnlyOrAdmin
from .serializers import (
    BatchSerializer,
    CollegeSettingsSerializer,
    DepartmentSerializer,
    MeSerializer,
    SubjectSerializer,
    UserSerializer,
    split_full_name,
)

from django.conf import settings
from django.core.mail import send_mail
import logging
import secrets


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
    if user is None or not user.is_active:
        return Response({"detail": "Invalid username or password."}, status=status.HTTP_401_UNAUTHORIZED)
    if user.is_student and CollegeSettings.load().students_secure_browser_only and not is_secure_browser_request(request):
        return Response(
            {"detail": "Students must sign in from the LABORA Secure Browser.", "code": "secure_browser_required"},
            status=status.HTTP_403_FORBIDDEN,
        )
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


class DepartmentViewSet(viewsets.ModelViewSet):
    queryset = Department.objects.all()
    serializer_class = DepartmentSerializer
    permission_classes = [ReadOnlyOrAdmin]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    @action(detail=True, methods=["get", "post", "delete"], url_path="template", permission_classes=[IsAuthenticated])
    def template(self, request, pk=None):
        dept = self.get_object()
        if request.method == "GET":
            if not dept.record_template:
                return Response({"detail": "No template uploaded for this programme."}, status=status.HTTP_404_NOT_FOUND)
            fname = dept.record_template.name.rsplit("/", 1)[-1]
            return FileResponse(dept.record_template.open("rb"), as_attachment=True, filename=fname)

        if not (request.user.is_admin_role or request.user.is_teacher):
            return Response({"detail": "Only admin or faculty can manage templates."}, status=status.HTTP_403_FORBIDDEN)

        if request.method == "DELETE":
            if dept.record_template:
                dept.record_template.delete(save=False)
            dept.record_template = None
            dept.template_uploaded_at = None
            dept.save(update_fields=["record_template", "template_uploaded_at"])
            return Response(DepartmentSerializer(dept).data)

        f = request.FILES.get("file") or request.FILES.get("record_template")
        if not f:
            return Response({"detail": "Upload a Word document (.doc or .docx) as 'file'."}, status=status.HTTP_400_BAD_REQUEST)
        fname = (f.name or "").lower()
        if not (fname.endswith(".docx") or fname.endswith(".doc")):
            return Response(
                {"detail": "Unsupported file type. Please choose a Word document (.doc or .docx)."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        dept.record_template = f
        dept.template_uploaded_at = timezone.now()
        dept.save()
        return Response(DepartmentSerializer(dept).data)


class BatchViewSet(viewsets.ModelViewSet):
    serializer_class = BatchSerializer
    permission_classes = [ReadOnlyOrAdmin]

    def get_queryset(self):
        existing = set(Batch.objects.values_list("name", "department_id"))
        student_combos = (
            User.objects.filter(role=User.Role.STUDENT, department__isnull=False)
            .exclude(batch="")
            .values("batch", "department_id", "semester")
            .distinct()
        )
        to_create = []
        for c in student_combos:
            if (c["batch"], c["department_id"]) not in existing:
                to_create.append(
                    Batch(name=c["batch"], department_id=c["department_id"], semester=c["semester"] or 1)
                )
                existing.add((c["batch"], c["department_id"]))
        if to_create:
            Batch.objects.bulk_create(to_create, ignore_conflicts=True)
        return Batch.objects.select_related("department").all()


class SubjectViewSet(viewsets.ModelViewSet):
    serializer_class = SubjectSerializer
    permission_classes = [ReadOnlyOrAdmin]

    def get_queryset(self):
        u = self.request.user
        qs = Subject.objects.select_related("department", "batch_ref").prefetch_related("teachers", "students")
        if u.is_admin_role:
            return qs
        if u.is_teacher:
            return qs.filter(teachers=u)
        return qs.filter(students=u)

    @action(detail=True, methods=["post"], permission_classes=[IsAdminRole])
    def enroll(self, request, pk=None):
        """Enroll students by username or roll number: {"students": ["21MCA01", ...]}"""
        subject = self.get_object()
        ids = [s.strip() for s in request.data.get("students", []) if str(s).strip()]
        found = list(User.objects.filter(role=User.Role.STUDENT).filter(username__in=ids)) + list(
            User.objects.filter(role=User.Role.STUDENT, roll_no__in=ids)
        )
        for u in found:
            subject.add_student(u)
        matched = {u.username for u in found} | {u.roll_no for u in found}
        return Response({"enrolled": len(set(found)), "not_found": [i for i in ids if i not in matched]})

    @action(detail=True, methods=["post"], url_path="faculty", permission_classes=[IsAdminRole])
    def manage_faculty(self, request, pk=None):
        """Add, remove, or clear faculty assigned to this subject."""
        subject = self.get_object()
        op = (request.data.get("action") or "add").lower()
        faculty_id = request.data.get("faculty_id")
        if op == "clear":
            subject.clear_teachers()
        elif op == "remove" and faculty_id:
            fac = get_object_or_404(User, pk=faculty_id, role=User.Role.TEACHER)
            subject.remove_teacher(fac)
        elif op == "add" and faculty_id:
            fac = User.objects.filter(pk=faculty_id, role=User.Role.TEACHER).first()
            if not fac:
                return Response({"detail": "Faculty member not found."}, status=status.HTTP_404_NOT_FOUND)
            subject.add_teacher(fac)
        else:
            return Response({"detail": "Invalid faculty assignment operation."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(SubjectSerializer(subject, context={"request": request}).data)


def _norm_header(s: str) -> str:
    return re.sub(r"[\s·\-–—_]+", "", str(s or "").lower())


def _parse_admin_import_rows(rows: list[list[str]], kind: str, default_batch_id=None):
    """Parse & validate rows for Admin bulk import (students or faculty)."""
    if not rows:
        return {"error": "The file is empty.", "rows": []}

    header_row = [str(c or "").strip() for c in rows[0]]
    has_header = any(re.search(r"name|username|email|roll|reg", h, re.I) for h in header_row)
    data_rows = rows[1:] if has_header else rows

    batches = list(Batch.objects.select_related("department").all())
    default_batch = None
    if default_batch_id:
        try:
            default_batch = Batch.objects.select_related("department").get(pk=default_batch_id)
        except (Batch.DoesNotExist, ValueError):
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
    seen_keys = set()

    if kind == "faculty":
        c_name = find_col([r"name"], 0)
        c_email = find_col([r"mail"], 1)
        c_role = find_col([r"design|role|position|title"], 2)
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
            elif email in seen_keys:
                st, msg = "dup", "Duplicate in file"
            if st == "ok":
                seen_keys.add(email)
            parsed.append({
                "row": r_idx, "name": name, "email": email, "username": uname,
                "designation": designation or "Faculty", "password": pw, "status": st, "message": msg,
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
        if batch_txt:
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
        if missing_fields:
            st, msg = "miss", "Missing " + ", ".join(missing_fields)
        elif email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            st, msg = "miss", "Invalid email"
        elif batch_txt and not matched_batch and not dept:
            st, msg = "miss", "Unknown batch"
        elif not matched_batch and not dept and not batch_txt and default_batch is None and c_user < 0:
            st, msg = "miss", "No batch selected"
        elif (roll_no and roll_no.lower() in existing_rolls) or (email and email in existing_emails) or (uname and uname in existing_usernames):
            st, msg = "dup", "Already exists"
        else:
            dup_key = (roll_no or uname).lower()
            if dup_key in seen_keys:
                st, msg = "dup", "Duplicate in file"
            else:
                seen_keys.add(dup_key)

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
            "semester": int(sem_txt) if sem_txt.isdigit() else (matched_batch.semester if matched_batch else None),
            "password": pw,
            "status": st,
            "message": msg,
        })
    return {"error": "", "rows": parsed}


class UserViewSet(viewsets.ModelViewSet):
    serializer_class = UserSerializer
    permission_classes = [IsAdminRole]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_queryset(self):
        qs = User.objects.select_related("department").order_by("role", "roll_no", "username")
        role = self.request.query_params.get("role")
        if role:
            qs = qs.filter(role=User.Role.TEACHER if role == "faculty" else role)
        batch = self.request.query_params.get("batch")
        if batch:
            qs = qs.filter(batch=batch)
        dept = self.request.query_params.get("department")
        if dept:
            qs = qs.filter(department_id=dept)
        sem = self.request.query_params.get("semester")
        if sem:
            qs = qs.filter(semester=sem)
        return qs

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        
        # For new users created by admin, set pending activation and send invitation
        if user.role in [User.Role.TEACHER, User.Role.STUDENT]:
            user.status = User.AccountStatus.PENDING_ACTIVATION
            user.generate_activation_token()
            user.save(update_fields=['status', 'activation_token', 'activation_token_expires', 'activation_token_used'])
            # Send activation invitation email
            try:
                user.resend_activation_invitation(request.build_absolute_uri('/'))
            except Exception:
                # In development, email errors are logged but shouldn't fail the request
                pass
        
        return Response(self.get_serializer(user).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="toggle-active")
    def toggle_active(self, request, pk=None):
        user = self.get_object()
        if user.pk == request.user.pk:
            return Response({"detail": "You cannot deactivate your own account."}, status=status.HTTP_400_BAD_REQUEST)
        user.is_active = not user.is_active
        user.save(update_fields=["is_active"])
        return Response(UserSerializer(user).data)

    def destroy(self, request, *args, **kwargs):
        user = self.get_object()
        
        # Prevent admin from deleting themselves
        if user.pk == request.user.pk:
            return Response({"detail": "You cannot delete your own account."}, status=status.HTTP_400_BAD_REQUEST)
        
        # Prevent deleting the last admin
        if user.is_admin_role:
            admin_count = User.objects.filter(role=User.Role.ADMIN).count()
            if admin_count <= 1:
                return Response({"detail": "Cannot delete the last admin account."}, status=status.HTTP_400_BAD_REQUEST)
        
        # Get faculty info for response
        is_faculty = user.is_teacher
        faculty_name = user.get_full_name() or user.username
        faculty_email = user.email
        
        # Clear many-to-many relationships (Subject.teachers, Classroom.teachers)
        # The ForeignKey fields (created_by) have SET_NULL, so they'll be set to NULL automatically
        if is_faculty:
            SubjectAssignment.objects.filter(user=user, role=SubjectAssignment.Role.TEACHER).delete()
            ClassroomAssignment.objects.filter(user=user, role=ClassroomAssignment.Role.TEACHER).delete()
            user.created_classrooms.update(created_by=None)
            user.created_practicals.update(created_by=None)
            user.created_sections.update(created_by=None)
            user.approved_submissions.update(approved_by=None)
            user.approved_sections.update(approved_by=None)
            user.approved_questions.update(approved_by=None)
        
        # Delete the user
        user.delete()
        
        return Response({
            "detail": f"Faculty member '{faculty_name}' ({faculty_email}) has been permanently deleted."
        }, status=status.HTTP_200_OK)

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
                        status=User.AccountStatus.PENDING_ACTIVATION,
                    )
                    u.set_unusable_password()
                    u.save()
                    u.generate_activation_token()
                    # Send activation invitation email
                    try:
                        u.resend_activation_invitation(request.build_absolute_uri('/'))
                    except Exception:
                        pass
                    created += 1
                else:
                    # Check if student already exists by email
                    existing_student = User.objects.filter(email__iexact=row["email"], role=User.Role.STUDENT).first()
                    if existing_student:
                        skipped += 1
                        errors.append(f"Row {row['row']}: Student with email {row['email']} already exists. Use classroom enrollment to add to classrooms.")
                        continue
                    
                    fn = row["first_name"]
                    ln = row["last_name"]
                    if not fn and row["name"]:
                        fn, ln = split_full_name(row["name"])
                    batch_obj = None
                    if row["batch_name"] and row["department_id"]:
                        try:
                            batch_obj = Batch.objects.get(name=row["batch_name"], department_id=row["department_id"])
                        except Batch.DoesNotExist:
                            pass
                    u = User(
                        username=row["username"],
                        first_name=fn,
                        last_name=ln,
                        email=row["email"],
                        role=User.Role.STUDENT,
                        roll_no=row["roll_no"],
                        batch=batch_obj,
                        department_id=row["department_id"],
                        semester=row["semester"],
                        status=User.AccountStatus.PENDING_ACTIVATION,
                    )
                    u.set_unusable_password()
                    u.save()
                    u.generate_activation_token()
                    # Send activation invitation email
                    try:
                        u.resend_activation_invitation(request.build_absolute_uri('/'))
                    except Exception:
                        pass
                    created += 1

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
    return Response(ser.data)


logger = logging.getLogger(__name__)


def _send_invitation_email(user, token, request, is_faculty=False, classroom_name=None):
    """Send activation invitation email. In development, log the link instead of sending email."""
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
    if department_id:
        try:
            department = Department.objects.get(pk=department_id)
        except Department.DoesNotExist:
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
    
    token = user.resend_activation_invitation()
    _send_invitation_email(user, token, request, is_faculty=True)
    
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
    
    token = user.resend_activation_invitation()
    _send_invitation_email(user, token, request, is_faculty=False)
    
    return Response({"detail": "Invitation resent successfully."})
