import io
import zipfile
from datetime import timedelta

import xlsxwriter
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Batch, CollegeSettings, Department, Subject, User


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AdminAuthAndPermissionsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Computer Applications")
        self.batch = Batch.objects.create(name="2025-27", department=self.dept, semester=1)
        self.admin = User.objects.create_user(
            "admin", email="admin@labora.edu", password="admin123",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        self.teacher = User.objects.create_user(
            "teacher", email="teacher@labora.edu", password="teacher123",
            role=User.Role.TEACHER, department=self.dept,
            status=User.AccountStatus.ACTIVE,
        )
        self.student = User.objects.create_user(
            "student", email="student@labora.edu", password="student123",
            role=User.Role.STUDENT, department=self.dept, batch=self.batch,
            roll_no="MCA001", status=User.AccountStatus.ACTIVE,
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _auth(self, username, password):
        self.client.credentials()
        res = self.client.post("/api/auth/login/", {"username": username, "password": password}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])
        return res.json()

    def test_admin_login_updates_last_login_and_me(self):
        self.assertIsNone(self.admin.last_login)
        data = self._auth("admin@labora.edu", "admin123")
        self.assertEqual(data["user"]["role"], "admin")
        self.admin.refresh_from_db()
        self.assertIsNotNone(self.admin.last_login)
        me = self.client.get("/api/auth/me/")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["username"], "admin")

    def test_disabled_user_cannot_login(self):
        self.admin.status = User.AccountStatus.DISABLED
        self.admin.save(update_fields=["status"])
        res = self.client.post("/api/auth/login/", {"username": "admin", "password": "admin123"}, format="json")
        self.assertEqual(res.status_code, 401)

    def test_admin_endpoints_reject_unauthenticated_and_non_admin(self):
        for url, method in [
            ("/api/admin/overview/", "get"),
            ("/api/users/", "get"),
            ("/api/departments/", "post"),
            ("/api/batches/", "post"),
            ("/api/subjects/", "post"),
            ("/api/auth/invite-faculty/", "post"),
            ("/api/college-settings/", "patch"),
        ]:
            self.client.credentials()
            r_anon = getattr(self.client, method)(url, {}, format="json")
            self.assertEqual(r_anon.status_code, 401, f"anon {method} {url}")

        for uname, pw in [("teacher", "teacher123"), ("student", "student123")]:
            self._auth(uname, pw)
            for url, method in [
                ("/api/admin/overview/", "get"),
                ("/api/users/", "get"),
                ("/api/departments/", "post"),
                ("/api/batches/", "post"),
                ("/api/subjects/", "post"),
                ("/api/auth/invite-faculty/", "post"),
                ("/api/college-settings/", "patch"),
            ]:
                r = getattr(self.client, method)(url, {}, format="json")
                self.assertEqual(r.status_code, 403, f"{uname} {method} {url}")

    def test_faculty_invite_and_activation_flow(self):
        self._auth("admin", "admin123")
        res = self.client.post(
            "/api/auth/invite-faculty/",
            {"full_name": "Dr. Priya Nair", "email": "priya@labora.edu", "designation": "Professor", "department": self.dept.id},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(len(mail.outbox), 1)
        invited = User.objects.get(email="priya@labora.edu")
        self.assertEqual(invited.status, User.AccountStatus.PENDING_ACTIVATION)
        token = invited.activation_token
        self.assertTrue(token)

        self.client.credentials()
        act = self.client.post(
            "/api/auth/activate/",
            {"token": token, "password": "StrongPassword123", "confirm_password": "StrongPassword123"},
            format="json",
        )
        self.assertEqual(act.status_code, 200, act.content)
        invited.refresh_from_db()
        self.assertEqual(invited.status, User.AccountStatus.ACTIVE)
        self.assertTrue(invited.is_active)
        login_res = self._auth("priya@labora.edu", "StrongPassword123")
        self.assertEqual(login_res["user"]["role"], "teacher")


class AcademicBatchManagementTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Computer Applications")
        self.admin = User.objects.create_user(
            "admin", email="admin@labora.edu", password="admin123",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        res = self.client.post("/api/auth/login/", {"username": "admin", "password": "admin123"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])

    def test_department_and_batch_crud_promote_assign_and_guards(self):
        # Duplicate department blocked case-insensitively
        dup_d = self.client.post("/api/departments/", {"code": "mca", "name": "Other"}, format="json")
        self.assertEqual(dup_d.status_code, 400)

        d2 = self.client.post("/api/departments/", {"code": "msc", "name": "MSc Computer Science"}, format="json")
        self.assertEqual(d2.status_code, 201, d2.content)
        self.assertEqual(d2.json()["code"], "MSC")

        # Create batch, edit batch, & test duplicate guard
        b = self.client.post("/api/batches/", {"department": self.dept.id, "name": "2025-27", "semester": 1}, format="json")
        self.assertEqual(b.status_code, 201, b.content)
        bid = b.json()["id"]
        b_edit = self.client.patch(f"/api/batches/{bid}/", {"name": "2025-2027", "semester": 2}, format="json")
        self.assertEqual(b_edit.status_code, 200)
        self.assertEqual(b_edit.json()["name"], "2025-2027")
        self.assertEqual(b_edit.json()["semester"], 2)
        dup_b = self.client.post("/api/batches/", {"department": self.dept.id, "name": "2025-2027", "semester": 2}, format="json")
        self.assertEqual(dup_b.status_code, 400)

        # Assign student to batch, check student_count, promote semester
        s1 = User.objects.create_user("stu1", role=User.Role.STUDENT, roll_no="MCA101", status=User.AccountStatus.ACTIVE)
        asg = self.client.post(f"/api/batches/{bid}/assign-students/", {"student_ids": [s1.id]}, format="json")
        self.assertEqual(asg.status_code, 200)
        self.assertEqual(asg.json()["assigned"], 1)
        self.assertEqual(asg.json()["batch"]["student_count"], 1)

        st_list = self.client.get(f"/api/batches/{bid}/students/")
        self.assertEqual(st_list.status_code, 200)
        self.assertEqual(len(st_list.json()), 1)

        prom = self.client.post(f"/api/batches/{bid}/promote/", {}, format="json")
        self.assertEqual(prom.status_code, 200)
        self.assertEqual(prom.json()["semester"], 3)

        # Guard: cannot delete batch with students without ?force=true
        del_fail = self.client.delete(f"/api/batches/{bid}/")
        self.assertEqual(del_fail.status_code, 400)
        del_ok = self.client.delete(f"/api/batches/{bid}/?force=true")
        self.assertEqual(del_ok.status_code, 204)
        s1.refresh_from_db()
        self.assertIsNone(s1.batch)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class StudentManagementTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Computer Applications")
        self.batch = Batch.objects.create(name="2025-27", department=self.dept, semester=1)
        self.admin = User.objects.create_user(
            "admin", email="admin@labora.edu", password="admin123",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        res = self.client.post("/api/auth/login/", {"username": "admin", "password": "admin123"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])

    def _xlsx(self, rows):
        buf = io.BytesIO()
        wb = xlsxwriter.Workbook(buf, {"in_memory": True})
        ws = wb.add_worksheet("Students")
        for r_i, row in enumerate(rows):
            for c_i, v in enumerate(row):
                ws.write(r_i, c_i, v)
        wb.close()
        return SimpleUploadedFile("students.xlsx", buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def test_student_crud_filter_pagination_toggle_invite_and_bulk_import(self):
        # Create student without password -> pending_activation + invitation email
        r1 = self.client.post(
            "/api/users/",
            {"full_name": "Ananya Menon", "email": "ananya@labora.edu", "roll_no": "MCA2501", "role": "student", "batch_id": self.batch.id},
            format="json",
        )
        self.assertEqual(r1.status_code, 201, r1.content)
        s1_id = r1.json()["id"]
        self.assertEqual(r1.json()["status"], "pending_activation")
        self.assertEqual(r1.json()["batch_semester"], 1)
        self.assertEqual(len(mail.outbox), 1)

        # Resend invitation
        res_inv = self.client.post(f"/api/users/{s1_id}/resend-invitation/", {}, format="json")
        self.assertEqual(res_inv.status_code, 200)
        self.assertEqual(len(mail.outbox), 2)

        # Create student with password -> active immediately
        r2 = self.client.post(
            "/api/users/",
            {"full_name": "Rahul Dev", "email": "rahul@labora.edu", "roll_no": "MCA2502", "role": "student", "batch_id": self.batch.id, "password": "pw123456"},
            format="json",
        )
        self.assertEqual(r2.status_code, 201, r2.content)
        self.assertEqual(r2.json()["status"], "active")
        s2_id = r2.json()["id"]

        # Duplicate roll_no blocked
        dup = self.client.post(
            "/api/users/",
            {"full_name": "Dup", "email": "dup@labora.edu", "roll_no": "mca2502", "role": "student", "batch_id": self.batch.id},
            format="json",
        )
        self.assertEqual(dup.status_code, 400)

        # Filtering + pagination
        filt = self.client.get(f"/api/users/?role=student&q=rahul&semester=1&page=1&page_size=1")
        self.assertEqual(filt.status_code, 200)
        self.assertEqual(filt.json()["count"], 1)
        self.assertEqual(filt.json()["results"][0]["roll_no"], "MCA2502")

        # Toggle active & bulk status syncs status field
        tog = self.client.post(f"/api/users/{s2_id}/toggle-active/", {}, format="json")
        self.assertEqual(tog.status_code, 200)
        self.assertFalse(tog.json()["is_active"])
        self.assertEqual(tog.json()["status"], "disabled")

        blk = self.client.post("/api/users/bulk-status/", {"user_ids": [s2_id], "is_active": True}, format="json")
        self.assertEqual(blk.status_code, 200)
        self.assertEqual(User.objects.get(pk=s2_id).status, User.AccountStatus.ACTIVE)

        # Template download & bulk XLSX preview + import
        tpl = self.client.get("/api/users/import-template/?kind=student")
        self.assertEqual(tpl.status_code, 200)
        self.assertTrue(b"".join(tpl.streaming_content).startswith(b"PK"))

        f = self._xlsx([
            ["Student Name", "Roll Number", "Email"],
            ["Meera S", "MCA2503", "meera@labora.edu"],
            ["Bad Row", "", "bad@labora.edu"],
        ])
        pv = self.client.post("/api/users/import-preview/", {"file": f, "kind": "student", "batch_id": self.batch.id}, format="multipart")
        self.assertEqual(pv.status_code, 200, pv.content)
        self.assertEqual(pv.json()["rows"][0]["status"], "ok")
        self.assertEqual(pv.json()["rows"][1]["status"], "miss")

        f.seek(0)
        imp = self.client.post("/api/users/import/", {"file": f, "kind": "student", "batch_id": self.batch.id}, format="multipart")
        self.assertEqual(imp.status_code, 200, imp.content)
        self.assertEqual(imp.json()["created"], 1)
        self.assertEqual(imp.json()["skipped"], 1)

        # Delete student returns student label (not faculty!)
        d_res = self.client.delete(f"/api/users/{s1_id}/")
        self.assertEqual(d_res.status_code, 200)
        self.assertIn("Student", d_res.json()["detail"])


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class FacultyManagementTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Computer Applications")
        self.admin = User.objects.create_user(
            "admin", email="admin@labora.edu", password="admin123",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        res = self.client.post("/api/auth/login/", {"username": "admin", "password": "admin123"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])

    def _xlsx(self, rows):
        buf = io.BytesIO()
        wb = xlsxwriter.Workbook(buf, {"in_memory": True})
        ws = wb.add_worksheet("Faculty")
        for r_i, row in enumerate(rows):
            for c_i, v in enumerate(row):
                ws.write(r_i, c_i, v)
        wb.close()
        return SimpleUploadedFile("faculty.xlsx", buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def test_faculty_crud_bulk_import_resend_and_safe_delete(self):
        from labs.models import Practical

        # Download faculty template
        tpl = self.client.get("/api/users/import-template/?kind=faculty")
        self.assertEqual(tpl.status_code, 200)
        self.assertTrue(b"".join(tpl.streaming_content).startswith(b"PK"))

        # Bulk import faculty
        f = self._xlsx([
            ["Faculty Name", "Email", "Designation", "Department"],
            ["Dr. Asha K", "asha@labora.edu", "Professor", "MCA"],
            ["Missing Email", "", "Lecturer", "MCA"],
        ])
        imp = self.client.post("/api/users/import/", {"file": f, "kind": "faculty"}, format="multipart")
        self.assertEqual(imp.status_code, 200, imp.content)
        self.assertEqual(imp.json()["created"], 1)
        self.assertEqual(imp.json()["skipped"], 1)
        self.assertEqual(len(mail.outbox), 1)

        fac = User.objects.get(email="asha@labora.edu")
        self.assertEqual(fac.department, self.dept)
        self.assertEqual(fac.designation, "Professor")

        # Resend faculty invitation
        res_inv = self.client.post(f"/api/auth/resend-faculty-invitation/{fac.id}/", {}, format="json")
        self.assertEqual(res_inv.status_code, 200)
        self.assertEqual(len(mail.outbox), 2)

        # Assign to subject & create practical -> deleting faculty sets Practical.created_by to NULL
        subj = Subject.objects.create(code="MCA105", name="Algorithms Lab", semester=1, academic_year="2025-27", department=self.dept)
        subj.add_teacher(fac)
        prac = Practical.objects.create(subject=subj, experiment_no=1, title="QuickSort", created_by=fac)

        # Faculty detail monitoring endpoint (lightweight: profile + assigned subjects only)
        det = self.client.get(f"/api/admin/users/{fac.id}/detail/")
        self.assertEqual(det.status_code, 200)
        det_json = det.json()
        self.assertEqual(len(det_json["subjects"]), 1)
        self.assertEqual(det_json["user"]["department_code"], "MCA")
        self.assertNotIn("practicals_created", det_json)
        self.assertNotIn("pending_reviews", det_json)
        self.assertNotIn("review_history", det_json)

        del_res = self.client.delete(f"/api/users/{fac.id}/")
        self.assertEqual(del_res.status_code, 200)
        self.assertIn("Faculty", del_res.json()["detail"])
        prac.refresh_from_db()
        self.assertIsNone(prac.created_by)


class SubjectManagementTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Computer Applications")
        self.batch = Batch.objects.create(name="2025-27", department=self.dept, semester=1)
        self.admin = User.objects.create_user(
            "admin", email="admin@labora.edu", password="admin123",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        self.fac = User.objects.create_user(
            "fac1", email="fac1@labora.edu", password="pw12345",
            role=User.Role.TEACHER, department=self.dept, status=User.AccountStatus.ACTIVE,
        )
        self.s1 = User.objects.create_user(
            "s1", email="s1@labora.edu", password="pw12345",
            role=User.Role.STUDENT, department=self.dept, batch=self.batch, roll_no="MCA01",
            status=User.AccountStatus.ACTIVE,
        )
        self.s2 = User.objects.create_user(
            "s2", email="s2@labora.edu", password="pw12345",
            role=User.Role.STUDENT, department=self.dept, batch=self.batch, roll_no="MCA02",
            status=User.AccountStatus.ACTIVE,
        )
        res = self.client.post("/api/auth/login/", {"username": "admin", "password": "admin123"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])

    def test_subject_crud_memberships_and_batch_enroll(self):
        s_res = self.client.post(
            "/api/subjects/",
            {"code": "mca101", "name": "C Programming Lab", "semester": 1, "academic_year": "2025-27", "department": self.dept.id},
            format="json",
        )
        self.assertEqual(s_res.status_code, 201, s_res.content)
        sid = s_res.json()["id"]
        self.assertEqual(s_res.json()["code"], "MCA101")

        # Duplicate subject blocked
        dup = self.client.post(
            "/api/subjects/",
            {"code": "MCA101", "name": "Dup", "semester": 1, "academic_year": "2025-27", "department": self.dept.id},
            format="json",
        )
        self.assertEqual(dup.status_code, 400)

        # Assign faculty & bulk-enroll batch
        asg = self.client.post(f"/api/subjects/{sid}/faculty/", {"action": "add", "faculty_id": self.fac.id}, format="json")
        self.assertEqual(asg.status_code, 200)
        self.assertEqual(asg.json()["teachers"], [self.fac.id])

        enr = self.client.post(f"/api/subjects/{sid}/enroll-batch/", {"batch_id": self.batch.id}, format="json")
        self.assertEqual(enr.status_code, 200)
        self.assertEqual(enr.json()["enrolled"], 2)

        # List members & remove one student
        mem = self.client.get(f"/api/subjects/{sid}/members/")
        self.assertEqual(mem.status_code, 200)
        self.assertEqual(len(mem.json()), 3)

        rem = self.client.post(f"/api/subjects/{sid}/remove-student/", {"student_id": self.s2.id}, format="json")
        self.assertEqual(rem.status_code, 200)
        self.assertEqual(len(self.client.get(f"/api/subjects/{sid}/members/?role=student").json()), 1)

        # Filter & paginate subjects & edit subject
        s_edit = self.client.patch(f"/api/subjects/{sid}/", {"name": "C Lab Updated", "semester": 2}, format="json")
        self.assertEqual(s_edit.status_code, 200)
        self.assertEqual(s_edit.json()["name"], "C Lab Updated")
        filt = self.client.get("/api/subjects/?q=MCA101&page=1&page_size=5")
        self.assertEqual(filt.status_code, 200)
        self.assertEqual(filt.json()["count"], 1)


class CourseRecordTemplateTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.admin = User.objects.create_user(
            "admin", email="admin@labora.edu", password="admin123",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        self.teacher = User.objects.create_user(
            "teacher", email="teacher@labora.edu", password="pw12345",
            role=User.Role.TEACHER, status=User.AccountStatus.ACTIVE,
        )
        res = self.client.post("/api/auth/login/", {"username": "admin", "password": "admin123"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])

    def _docx(self, name="tpl.docx"):
        from docx import Document
        doc = Document()
        doc.add_paragraph("{{ college_name }}")
        buf = io.BytesIO()
        doc.save(buf)
        return SimpleUploadedFile(name, buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    def test_college_settings_and_record_section_templates(self):
        # Update general settings including secure_browser_enabled
        upd = self.client.patch(
            "/api/college-settings/",
            {"college_name": "St. Xavier College", "secure_browser_enabled": True},
            format="json",
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["college_name"], "St. Xavier College")
        self.assertTrue(upd.json()["secure_browser_enabled"])

        # Reject invalid docx
        bad = SimpleUploadedFile("bad.docx", b"not-a-docx", content_type="application/octet-stream")
        bad_res = self.client.post("/api/college-settings/template/?type=record", {"file": bad}, format="multipart")
        self.assertEqual(bad_res.status_code, 400)

        # Upload record & section templates
        r_up = self.client.post("/api/college-settings/template/?type=record", {"file": self._docx("record.docx")}, format="multipart")
        self.assertEqual(r_up.status_code, 200, r_up.content)
        self.assertTrue(r_up.json()["has_record_template"])

        s_up = self.client.post("/api/college-settings/template/?type=section", {"file": self._docx("section.docx")}, format="multipart")
        self.assertEqual(s_up.status_code, 200, s_up.content)
        self.assertTrue(s_up.json()["has_section_template"])

        # Preview, download & delete
        pv_tpl = self.client.get("/api/college-settings/template/?type=record&preview=1")
        self.assertEqual(pv_tpl.status_code, 200, pv_tpl.content)
        self.assertTrue(pv_tpl.json()["preview_available"])
        self.assertTrue(any("{{ college_name }}" in b.get("text", "") for b in pv_tpl.json()["blocks"]))

        dl = self.client.get("/api/college-settings/template/?type=record&download=1")
        self.assertEqual(dl.status_code, 200)
        self.assertTrue(b"".join(dl.streaming_content).startswith(b"PK"))

        rm = self.client.delete("/api/college-settings/template/?type=record")
        self.assertEqual(rm.status_code, 200)
        self.assertFalse(rm.json()["has_record_template"])
        self.assertEqual(self.client.get("/api/college-settings/template/?type=record&preview=1").status_code, 404)

        # Sample templates
        smp = self.client.get("/api/admin/sample-record-template/?type=record")
        self.assertEqual(smp.status_code, 200)
        self.assertTrue(smp.content.startswith(b"PK"))

        # Clean up uploaded section template file from test media
        cs = CollegeSettings.load()
        if cs.section_template:
            cs.section_template.delete(save=True)

    def test_docx_html_preview_in_browser_editing_and_jinja2_preservation(self):
        import tempfile
        from django.test import override_settings
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from labs.records import render_docxtpl_bytes

        with tempfile.TemporaryDirectory() as tmp_media, override_settings(MEDIA_ROOT=tmp_media):
            # 404 when saving content before a template exists
            no_tpl = self.client.post(
                "/api/college-settings/template/save-content/",
                {"type": "record", "html": "<p>Hello</p>"},
                format="json",
            )
            self.assertEqual(no_tpl.status_code, 404)

            # Build a rich sample DOCX with headings, formatting, alignment, lists, table, and Jinja2 tags
            doc = Document()
            h = doc.add_heading("Lab Record Header", level=1)
            h.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p = doc.add_paragraph()
            r1 = p.add_run("Student: ")
            r1.bold = True
            r2 = p.add_run("{{ student_name }}")
            r2.italic = True
            r3 = p.add_run(" | ")
            r4 = p.add_run("{{ register_no }}")
            r4.underline = True
            try:
                doc.add_paragraph("First bullet {{ experiment_title }}", style="List Bullet")
                doc.add_paragraph("Step one", style="List Number")
            except Exception:
                doc.add_paragraph("First bullet {{ experiment_title }}")
            tbl = doc.add_table(rows=2, cols=2)
            tbl.cell(0, 0).text = "Field"
            tbl.cell(0, 1).text = "Value"
            tbl.cell(1, 0).text = "Course"
            tbl.cell(1, 1).text = "{{ subject_code }}"

            buf = io.BytesIO()
            doc.save(buf)
            up = SimpleUploadedFile(
                "orig.docx",
                buf.getvalue(),
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
            up_res = self.client.post(
                "/api/college-settings/template/?type=record",
                {"file": up, "name": "Official Record"},
                format="multipart",
            )
            self.assertEqual(up_res.status_code, 200, up_res.content)
            self.assertEqual(up_res.json()["record_template_name"], "Official_Record.docx")

            # Preview returns formatted HTML preserving Jinja2 placeholders
            pv = self.client.get("/api/college-settings/template/?type=record&preview=1")
            self.assertEqual(pv.status_code, 200, pv.content)
            pv_json = pv.json()
            self.assertTrue(pv_json["preview_available"])
            html_out = pv_json["html"]
            self.assertIn("<h1", html_out)
            self.assertIn("text-align: center", html_out)
            self.assertIn("<strong>Student: </strong>", html_out)
            self.assertIn("{{ student_name }}", html_out)
            self.assertIn("{{ register_no }}", html_out)
            self.assertIn("<table>", html_out)
            self.assertIn("{{ subject_code }}", html_out)

            # Non-admin cannot save edited content
            t_client = APIClient()
            t_tok = t_client.post("/api/auth/login/", {"username": "teacher", "password": "pw12345"}, format="json").json()["access"]
            t_client.credentials(HTTP_AUTHORIZATION="Bearer " + t_tok)
            self.assertEqual(
                t_client.post("/api/college-settings/template/save-content/", {"type": "record", "html": "<p>Nope</p>"}, format="json").status_code,
                403,
            )
            self.assertEqual(
                APIClient().post("/api/college-settings/template/save-content/", {"type": "record", "html": "<p>Anon</p>"}, format="json").status_code,
                401,
            )

            # Reject blank, unsafe script, and broken Jinja2 syntax
            self.assertEqual(
                self.client.post("/api/college-settings/template/save-content/", {"type": "record", "html": "   "}, format="json").status_code,
                400,
            )
            self.assertEqual(
                self.client.post("/api/college-settings/template/save-content/", {"type": "record", "html": "<script>alert(1)</script><p>x</p>"}, format="json").status_code,
                400,
            )
            self.assertEqual(
                self.client.post("/api/college-settings/template/save-content/", {"type": "record", "html": "<p>{{ unclosed </p>"}, format="json").status_code,
                400,
            )

            # Save valid edited HTML via in-browser editor endpoint (keeps single CollegeSettings row)
            edited_html = (
                '<h1 style="text-align: center">Updated Official Record</h1>'
                '<p style="text-align: right"><strong>Name:</strong> <em>{{ student_name }}</em> (<u>{{ register_no }}</u>)</p>'
                '<h2>Experiments</h2>'
                '<ul><li>{% for e in entries %}{{ e.title }}{% endfor %}</li></ul>'
                '<ol><li>Verified Item</li></ol>'
                '<table><tbody><tr><td><b>Code</b></td><td>{{ subject_code }}</td></tr></tbody></table>'
            )
            save_res = self.client.post(
                "/api/college-settings/template/save-content/",
                {"type": "record", "html": edited_html, "name": "Official Record v2"},
                format="json",
            )
            self.assertEqual(save_res.status_code, 200, save_res.content)
            sr = save_res.json()
            self.assertEqual(CollegeSettings.objects.count(), 1)
            self.assertEqual(sr["settings"]["record_template_name"], "Official_Record_v2.docx")
            self.assertIn("Updated Official Record", sr["preview"]["html"])
            self.assertIn("{{ student_name }}", sr["preview"]["html"])
            self.assertIn("{% for e in entries %}{{ e.title }}{% endfor %}", sr["preview"]["html"])

            # Downloaded DOCX contains edited text and intact Jinja2 expressions and renders via docxtpl
            dl = self.client.get("/api/college-settings/template/?type=record&download=1")
            self.assertEqual(dl.status_code, 200)
            dl_bytes = b"".join(dl.streaming_content)
            reloaded = Document(io.BytesIO(dl_bytes))
            joined = "\n".join(p.text for p in reloaded.paragraphs)
            self.assertIn("Updated Official Record", joined)
            self.assertIn("{{ student_name }}", joined)
            self.assertIn("{% for e in entries %}{{ e.title }}{% endfor %}", joined)
            self.assertEqual(reloaded.tables[0].cell(0, 1).text, "{{ subject_code }}")

            # Verify actual Jinja2 rendering engine compatibility using docxtpl
            cs = CollegeSettings.load()
            rendered = render_docxtpl_bytes(
                cs.record_template.path,
                {
                    "student_name": "Ananya Menon",
                    "register_no": "MCA2501",
                    "subject_code": "MCA101",
                    "entries": [{"title": "Binary Search"}],
                },
            )
            rendered_doc = Document(io.BytesIO(rendered))
            rendered_text = "\n".join(p.text for p in rendered_doc.paragraphs)
            self.assertIn("Ananya Menon", rendered_text)
            self.assertIn("Binary Search", rendered_text)
            self.assertEqual(rendered_doc.tables[0].cell(0, 1).text, "MCA101")

            # Replacing via file upload reuses single record without creating duplicates
            r2 = self.client.post(
                "/api/college-settings/template/?type=record",
                {"file": self._docx("replaced.docx"), "name": "Replaced"},
                format="multipart",
            )
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(CollegeSettings.objects.count(), 1)
            self.assertEqual(r2.json()["record_template_name"], "Replaced.docx")

            cs = CollegeSettings.load()
            if cs.record_template:
                cs.record_template.delete(save=True)


class AdminDashboardStatsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Computer Applications")
        self.batch = Batch.objects.create(name="2025-27", department=self.dept, semester=1)
        self.admin = User.objects.create_user(
            "admin", email="admin@labora.edu", password="admin123",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        self.fac = User.objects.create_user(
            "fac", email="fac@labora.edu", password="pw12345",
            role=User.Role.TEACHER, department=self.dept, status=User.AccountStatus.ACTIVE,
        )
        self.stu = User.objects.create_user(
            "stu", email="stu@labora.edu", password="pw12345",
            role=User.Role.STUDENT, department=self.dept, batch=self.batch, roll_no="MCA001",
            status=User.AccountStatus.ACTIVE,
        )
        self.subj = Subject.objects.create(
            code="MCA101", name="C Lab", semester=1, academic_year="2025-27", department=self.dept
        )
        self.subj.add_teacher(self.fac)
        self.subj.add_student(self.stu)

        from django.utils import timezone
        from labs.models import Practical, Submission
        prac = Practical.objects.create(subject=self.subj, experiment_no=1, title="Sum", created_by=self.fac)
        Submission.objects.create(
            practical=prac, student=self.stu, code="print(1)", status=Submission.Status.APPROVED,
            submitted_at=timezone.now(), approved_at=timezone.now(), approved_by=self.fac,
        )
        res = self.client.post("/api/auth/login/", {"username": "admin", "password": "admin123"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])

    def test_admin_overview_and_reports_live_counts(self):
        ov = self.client.get("/api/admin/overview/")
        self.assertEqual(ov.status_code, 200, ov.content)
        k = ov.json()["kpis"]
        self.assertEqual(k["total_departments"], 1)
        self.assertEqual(k["total_batches"], 1)
        self.assertEqual(k["total_students"], 1)
        self.assertEqual(k["total_faculty"], 1)
        self.assertEqual(k["total_subjects"], 1)
        self.assertEqual(k["subjects_without_faculty"], 0)
        self.assertEqual(k["total_practicals"], 1)
        self.assertEqual(k["approved_submissions"], 1)
        self.assertEqual(ov.json()["overview_rows"][0]["approved_count"], 1)

        # Filtered overview
        empty_ov = self.client.get("/api/admin/overview/?semester=4")
        self.assertEqual(empty_ov.status_code, 200)
        self.assertEqual(empty_ov.json()["kpis"]["total_subjects"], 0)

        # Reports
        rep = self.client.get("/api/admin/reports/")
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(rep.json()["departments"][0]["submissions_approved"], 1)
        self.assertEqual(rep.json()["batches"][0]["submissions_approved"], 1)


class AdminActivityLoggingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Computer Applications")
        self.admin = User.objects.create_user(
            "admin", email="admin@labora.edu", password="admin123",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        res = self.client.post("/api/auth/login/", {"username": "admin", "password": "admin123"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])

    def test_admin_actions_logged_and_queryable(self):
        b = self.client.post("/api/batches/", {"department": self.dept.id, "name": "2026-28", "semester": 1}, format="json")
        self.assertEqual(b.status_code, 201)
        bid = b.json()["id"]
        self.client.post(f"/api/batches/{bid}/promote/", {}, format="json")
        self.client.patch("/api/college-settings/", {"college_name": "Updated College"}, format="json")

        act = self.client.get("/api/admin/activity/?category=admin&page=1&page_size=10")
        self.assertEqual(act.status_code, 200, act.content)
        self.assertGreaterEqual(act.json()["count"], 3)
        texts = " | ".join(r["text"] for r in act.json()["results"])
        self.assertIn("Promoted batch", texts)
        self.assertIn("Updated college settings", texts)


class ERDConstraintsAndInvariantsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Computer Applications")
        self.batch = Batch.objects.create(name="2025-27", department=self.dept, semester=1)
        self.subj = Subject.objects.create(code="MCA101", name="C Lab", semester=1, academic_year="2025-27", department=self.dept)
        self.stu = User.objects.create_user("stu1", role=User.Role.STUDENT, batch=self.batch, department=self.dept, status=User.AccountStatus.ACTIVE)

    def test_erd_tables_unique_combinations_and_cross_table_invariants(self):
        from django.core.exceptions import ValidationError
        from django.db import IntegrityError, connection, transaction
        from labs.models import CodeVersion, Execution, Practical, PracticalTestCase, QuestionSection, SectionQuestion, Submission

        with connection.cursor() as cur:
            cur.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                "AND (tablename LIKE 'accounts_%' OR tablename LIKE 'labs_%') "
                "AND tablename NOT IN ('accounts_user_groups', 'accounts_user_user_permissions') "
                "ORDER BY tablename"
            )
            tables = [r[0] for r in cur.fetchall()]
        self.assertEqual(
            tables,
            [
                "accounts_batch",
                "accounts_collegesettings",
                "accounts_department",
                "accounts_subject",
                "accounts_subject_membership",
                "accounts_user",
                "labs_activityevent",
                "labs_codeversion",
                "labs_execution",
                "labs_practical",
                "labs_practicaltestcase",
                "labs_questionsection",
                "labs_sectionquestion",
                "labs_submission",
            ],
        )

        p1 = Practical.objects.create(subject=self.subj, experiment_no=1, title="P1")
        p2 = Practical.objects.create(subject=self.subj, experiment_no=2, title="P2")
        tc1 = PracticalTestCase.objects.create(practical=p1, test_case_no=1, input_data="1", expected_output="1")
        tc2 = PracticalTestCase.objects.create(practical=p2, test_case_no=1, input_data="2", expected_output="2")
        sub1 = Submission.objects.create(practical=p1, student=self.stu, code="a")
        sub2 = Submission.objects.create(practical=p2, student=self.stu, code="b")
        ex2 = Execution.objects.create(submission=sub2, code="b", status="Accepted")

        # ERD Note 4: Submission.record_execution must belong to the same Submission
        sub1.record_execution = ex2
        with self.assertRaises(ValidationError):
            sub1.full_clean()

        # ERD Note 5: Execution.test_case must belong to the same Practical as Submission
        bad_ex = Execution(submission=sub1, test_case=tc2, code="a", status="Accepted")
        with self.assertRaises(ValidationError):
            bad_ex.full_clean()

        # Unique combination: PracticalTestCase (practical, test_case_no)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PracticalTestCase.objects.create(practical=p1, test_case_no=1, input_data="x", expected_output="y")

        # Unique combination: QuestionSection & SectionQuestion
        sec = QuestionSection.objects.create(subject=self.subj, section_number=1, title="Sec 1")
        SectionQuestion.objects.create(section=sec, question_no=1, text="Q1")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SectionQuestion.objects.create(section=sec, question_no=1, text="Q1 dup")

        # Unique combination: CodeVersion (submission, number)
        CodeVersion.objects.create(submission=sub1, number=1, code="a")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CodeVersion.objects.create(submission=sub1, number=1, code="a2")

        # Unique combination: SubjectMembership (subject, user)
        self.subj.add_student(self.stu)
        from accounts.models import SubjectMembership
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SubjectMembership.objects.create(subject=self.subj, user=self.stu)

    def test_admin_portal_renders_with_updated_api_endpoints(self):
        from django.contrib.staticfiles import finders

        self.assertIsNotNone(finders.find("labs/api.js"))
        self.assertIsNotNone(finders.find("labs/logo.png"))

        r = self.client.get("/portal/admin/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("/api/college-settings/", html)
        self.assertIn("/api/college-settings/template/", html)
        self.assertIn("/api/admin/overview/", html)
        self.assertNotIn("total_classrooms", html)
        self.assertNotIn("batch_ref", html)

    def test_on_delete_cascade_and_set_null_rules(self):
        from labs.models import ActivityEvent, CodeVersion, Execution, Practical, PracticalTestCase, QuestionSection, SectionQuestion, Submission

        fac = User.objects.create_user("fac_del", role=User.Role.TEACHER, department=self.dept, status=User.AccountStatus.ACTIVE)
        p = Practical.objects.create(subject=self.subj, experiment_no=1, title="P1", created_by=fac)
        tc = PracticalTestCase.objects.create(practical=p, test_case_no=1, input_data="1", expected_output="1")
        sub = Submission.objects.create(practical=p, student=self.stu, code="x", status=Submission.Status.APPROVED, approved_by=fac)
        ex = Execution.objects.create(submission=sub, test_case=tc, code="x", status="Accepted")
        sub.record_execution = ex
        sub.save(update_fields=["record_execution"])
        CodeVersion.objects.create(submission=sub, number=1, code="x")
        ActivityEvent.objects.create(submission=sub, kind=ActivityEvent.Kind.SESSION_START)
        sec = QuestionSection.objects.create(subject=self.subj, section_number=1, title="S1", created_by=fac)
        SectionQuestion.objects.create(section=sec, question_no=1, text="Q1")

        # SET_NULL on User deletion for Practical.created_by, Submission.approved_by, QuestionSection.created_by
        fac.delete()
        p.refresh_from_db()
        sub.refresh_from_db()
        sec.refresh_from_db()
        self.assertIsNone(p.created_by)
        self.assertIsNone(sub.approved_by)
        self.assertIsNone(sec.created_by)

        # SET_NULL on PracticalTestCase deletion for Execution.test_case
        tc.delete()
        ex.refresh_from_db()
        self.assertIsNone(ex.test_case)

        # SET_NULL on Practical deletion for Submission.practical
        p.delete()
        sub.refresh_from_db()
        self.assertIsNone(sub.practical)

        # CASCADE on Student deletion -> Submission -> Execution, CodeVersion, ActivityEvent
        sub_id = sub.id
        self.stu.delete()
        self.assertFalse(Submission.objects.filter(pk=sub_id).exists())
        self.assertFalse(Execution.objects.filter(submission_id=sub_id).exists())
        self.assertFalse(CodeVersion.objects.filter(submission_id=sub_id).exists())
        self.assertFalse(ActivityEvent.objects.filter(submission_id=sub_id).exists())

        # CASCADE on Department deletion -> Batch, Subject, QuestionSection, SectionQuestion
        dept_id = self.dept.id
        self.dept.delete()
        self.assertFalse(Batch.objects.filter(department_id=dept_id).exists())
        self.assertFalse(Subject.objects.filter(department_id=dept_id).exists())
        self.assertFalse(QuestionSection.objects.filter(pk=sec.id).exists())
        self.assertFalse(SectionQuestion.objects.filter(section_id=sec.id).exists())


class SecurityAndSensitivityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Computer Applications")
        self.batch = Batch.objects.create(name="2025-27", department=self.dept, semester=1)
        self.subj = Subject.objects.create(code="MCA101", name="C Lab", semester=1, academic_year="2025-27", department=self.dept)
        self.admin = User.objects.create_user("admin", email="admin@labora.edu", password="admin123", role=User.Role.ADMIN, is_staff=True, is_superuser=True, status=User.AccountStatus.ACTIVE)
        self.fac = User.objects.create_user("fac", email="fac@labora.edu", password="fac12345", role=User.Role.TEACHER, department=self.dept, status=User.AccountStatus.ACTIVE)
        self.stu = User.objects.create_user("stu", email="stu@labora.edu", password="stu12345", role=User.Role.STUDENT, department=self.dept, batch=self.batch, roll_no="MCA01", status=User.AccountStatus.ACTIVE)
        self.subj.add_teacher(self.fac)
        self.subj.add_student(self.stu)

    def _auth(self, uname, pw):
        r = self.client.post("/api/auth/login/", {"username": uname, "password": pw}, format="json")
        self.assertEqual(r.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + r.json()["access"])
        return r.json()

    def test_passwords_hashed_and_sensitive_tokens_not_exposed(self):
        self.assertTrue(self.admin.password.startswith("pbkdf2_"))
        login_data = self._auth("admin", "admin123")
        self.assertNotIn("password", str(login_data))
        self.assertNotIn("activation_token", str(login_data))
        self.assertNotIn("password_reset_token", str(login_data))

        users_res = self.client.get("/api/users/")
        self.assertEqual(users_res.status_code, 200)
        raw = str(users_res.json())
        self.assertNotIn("pbkdf2_", raw)
        self.assertNotIn("activation_token", raw)
        self.assertNotIn("password_reset_token", raw)

    def test_student_and_faculty_blocked_from_all_restricted_admin_routes(self):
        restricted_routes = [
            ("get", "/api/admin/overview/"),
            ("get", "/api/admin/reports/"),
            ("get", "/api/admin/activity/"),
            ("get", f"/api/admin/users/{self.stu.id}/detail/"),
            ("get", "/api/users/"),
            ("post", "/api/users/"),
            ("post", "/api/users/bulk-status/"),
            ("get", "/api/users/import-template/"),
            ("post", f"/api/users/{self.stu.id}/toggle-active/"),
            ("post", f"/api/users/{self.stu.id}/resend-invitation/"),
            ("post", "/api/auth/invite-faculty/"),
            ("post", f"/api/auth/resend-faculty-invitation/{self.fac.id}/"),
            ("patch", "/api/college-settings/"),
            ("post", "/api/college-settings/template/?type=record"),
            ("delete", "/api/college-settings/template/?type=record"),
            ("post", "/api/college-settings/logo/"),
            ("post", "/api/departments/"),
            ("post", "/api/batches/"),
            ("get", f"/api/batches/{self.batch.id}/students/"),
            ("post", f"/api/batches/{self.batch.id}/promote/"),
            ("post", "/api/subjects/"),
            ("post", f"/api/subjects/{self.subj.id}/enroll/"),
            ("post", f"/api/subjects/{self.subj.id}/enroll-batch/"),
            ("post", f"/api/subjects/{self.subj.id}/faculty/"),
        ]
        for uname, pw in [("stu", "stu12345"), ("fac", "fac12345")]:
            self._auth(uname, pw)
            for method, url in restricted_routes:
                resp = getattr(self.client, method)(url, {}, format="json")
                self.assertEqual(resp.status_code, 403, f"{uname} allowed on {method} {url}: {resp.status_code}")

        # Student cannot view subject members or student ID list on SubjectSerializer
        self._auth("stu", "stu12345")
        self.assertEqual(self.client.get(f"/api/subjects/{self.subj.id}/members/").status_code, 403)
        subj_json = self.client.get(f"/api/subjects/{self.subj.id}/").json()
        self.assertNotIn("students", subj_json)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AdminModuleQASuiteTests(TestCase):
    """Comprehensive QA, Semester 1-10, RBAC, PostgreSQL integrity, and security tests."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Master of Computer Applications")
        self.admin = User.objects.create_user(
            "qa_admin", email="qa_admin@labora.edu", password="AdminPassword1!",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        self.faculty = User.objects.create_user(
            "qa_faculty", email="qa_faculty@labora.edu", password="FacPassword1!",
            role=User.Role.TEACHER, department=self.dept,
            status=User.AccountStatus.ACTIVE,
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _auth(self, username, password):
        self.client.credentials()
        res = self.client.post("/api/auth/login/", {"username": username, "password": password}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])
        return res.json()

    def _valid_docx(self, name="tpl.docx"):
        from docx import Document
        buf = io.BytesIO()
        doc = Document()
        doc.add_paragraph("{{ college_name }} Sem {{ semester }}")
        doc.save(buf)
        return SimpleUploadedFile(
            name, buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    def _valid_png(self, name="logo.png", width=24, height=24):
        buf = io.BytesIO()
        Image.new("RGB", (width, height), color=(15, 50, 95)).save(buf, format="PNG")
        return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")

    def test_semester_1_to_10_valid_and_negative_cases(self):
        self._auth("qa_admin", "AdminPassword1!")

        # 1..10 all valid for Batch & Subject creation + PostgreSQL persistence
        batch_ids = {}
        subj_ids = {}
        for sem in range(1, 11):
            b_res = self.client.post(
                "/api/batches/",
                {"department": self.dept.id, "name": f"2026-S{sem}", "semester": sem},
                format="json",
            )
            self.assertEqual(b_res.status_code, 201, f"Sem {sem} batch failed: {b_res.content}")
            bid = b_res.json()["id"]
            batch_ids[sem] = bid
            b_obj = Batch.objects.get(pk=bid)
            self.assertEqual(b_obj.semester, sem)

            s_res = self.client.post(
                "/api/subjects/",
                {
                    "code": f"MCA{sem:02d}",
                    "name": f"Lab Sem {sem}",
                    "department": self.dept.id,
                    "academic_year": f"2026-S{sem}",
                    "semester": sem,
                },
                format="json",
            )
            self.assertEqual(s_res.status_code, 201, f"Sem {sem} subject failed: {s_res.content}")
            sid = s_res.json()["id"]
            subj_ids[sem] = sid
            self.assertEqual(Subject.objects.get(pk=sid).semester, sem)

            # Filtering works across all 10 semesters
            bf = self.client.get(f"/api/batches/?semester={sem}")
            self.assertEqual(bf.status_code, 200)
            self.assertEqual([x["id"] for x in bf.json()], [bid])
            sf = self.client.get(f"/api/subjects/?semester={sem}")
            self.assertEqual(sf.status_code, 200)
            self.assertEqual([x["id"] for x in sf.json()], [sid])

        # Edit batch -> change Sem 1 to Sem 9 -> reload -> promote Sem 9 -> Sem 10 -> promote 10 rejected (400)
        b1_id = batch_ids[1]
        edit_r = self.client.patch(f"/api/batches/{b1_id}/", {"semester": 9}, format="json")
        self.assertEqual(edit_r.status_code, 200, edit_r.content)
        self.assertEqual(self.client.get(f"/api/batches/{b1_id}/").json()["semester"], 9)
        self.assertEqual(Batch.objects.get(pk=b1_id).semester, 9)

        prom10 = self.client.post(f"/api/batches/{b1_id}/promote/", {}, format="json")
        self.assertEqual(prom10.status_code, 200, prom10.content)
        self.assertEqual(prom10.json()["semester"], 10)
        self.assertEqual(Batch.objects.get(pk=b1_id).semester, 10)

        prom11 = self.client.post(f"/api/batches/{b1_id}/promote/", {}, format="json")
        self.assertEqual(prom11.status_code, 400)

        # Negative values rejected via direct API (0, 11, -1, decimals, strings, booleans, null)
        bad_semesters = [0, 11, 12, -1, 3.5, 3.0, "3.5", "abc", True, None]
        for idx, bad_val in enumerate(bad_semesters):
            rb = self.client.post(
                "/api/batches/",
                {"department": self.dept.id, "name": f"BAD-{idx}", "semester": bad_val},
                format="json",
            )
            self.assertEqual(rb.status_code, 400, f"Batch accepted bad semester {bad_val!r}")
            rs = self.client.post(
                "/api/subjects/",
                {
                    "code": f"BAD{idx}",
                    "name": "Bad Subject",
                    "department": self.dept.id,
                    "academic_year": "2026-28",
                    "semester": bad_val,
                },
                format="json",
            )
            self.assertEqual(rs.status_code, 400, f"Subject accepted bad semester {bad_val!r}")
            rp = self.client.post(f"/api/batches/{b1_id}/promote/", {"semester": bad_val}, format="json")
            if bad_val not in (None,):
                self.assertEqual(rp.status_code, 400, f"Promote accepted bad semester {bad_val!r}")

        # Negative semester filters rejected cleanly (400 instead of 500)
        for bad_q in ("0", "11", "-2", "3.5", "abc"):
            self.assertEqual(self.client.get(f"/api/batches/?semester={bad_q}").status_code, 400)
            self.assertEqual(self.client.get(f"/api/subjects/?semester={bad_q}").status_code, 400)
            self.assertEqual(self.client.get(f"/api/users/?semester={bad_q}").status_code, 400)
            self.assertEqual(self.client.get(f"/api/admin/overview/?semester={bad_q}").status_code, 400)

        # Model full_clean rejects 0 and 11
        for invalid in (0, 11, -3):
            with self.assertRaises(ValidationError):
                Batch(department=self.dept, name="MCheck", semester=invalid).full_clean()
            with self.assertRaises(ValidationError):
                Subject(department=self.dept, code="MCK1", name="Check", academic_year="2026", semester=invalid).full_clean()

        # Bulk import parser rejects semester 0 / 11 / text cleanly
        from accounts.views import _parse_admin_import_rows
        parsed = _parse_admin_import_rows([
            ["Student Name", "Roll Number", "Email", "Batch", "Semester"],
            ["Valid Sem 10", "S1001", "s1001@labora.edu", "2026-S10", "10"],
            ["Bad Sem 11", "S1101", "s1101@labora.edu", "2026-S10", "11"],
            ["Bad Sem 0", "S0001", "s0001@labora.edu", "2026-S10", "0"],
            ["Bad Sem Text", "STXT1", "stxt1@labora.edu", "2026-S10", "ten"],
        ], "student")
        self.assertEqual(parsed["rows"][0]["status"], "ok")
        self.assertEqual(parsed["rows"][0]["semester"], 10)
        self.assertEqual(parsed["rows"][1]["status"], "miss")
        self.assertEqual(parsed["rows"][2]["status"], "miss")
        self.assertEqual(parsed["rows"][3]["status"], "miss")

    def test_admin_dashboard_empty_state_filters_and_live_counts(self):
        self._auth("qa_admin", "AdminPassword1!")
        # Empty academic structure state
        empty_ov = self.client.get("/api/admin/overview/")
        self.assertEqual(empty_ov.status_code, 200)
        ek = empty_ov.json()["kpis"]
        self.assertEqual(ek["total_batches"], 0)
        self.assertEqual(ek["total_students"], 0)
        self.assertEqual(ek["total_subjects"], 0)
        self.assertEqual(ek["total_faculty"], 1)

        # Create batches in Sem 2 & Sem 9, student, subject -> verify overview + filters
        b2 = Batch.objects.create(department=self.dept, name="2025-27", semester=2)
        b9 = Batch.objects.create(department=self.dept, name="2026-28", semester=9)
        stu9 = User.objects.create_user(
            "stu_sem9", email="stu9@labora.edu", password="StuPassword1!",
            role=User.Role.STUDENT, department=self.dept, batch=b9, roll_no="MCA901",
            status=User.AccountStatus.ACTIVE,
        )
        subj9 = Subject.objects.create(
            code="MCA901", name="Distributed Systems Lab", department=self.dept,
            academic_year="2026-28", semester=9,
        )
        subj9.add_teacher(self.faculty)
        subj9.add_student(stu9)

        # Filtered by ?batch=
        ov_b9 = self.client.get(f"/api/admin/overview/?batch={b9.id}")
        self.assertEqual(ov_b9.status_code, 200)
        k9 = ov_b9.json()["kpis"]
        self.assertEqual(k9["total_batches"], 1)
        self.assertEqual(k9["total_students"], 1)
        self.assertEqual(k9["total_subjects"], 1)

        # Filtered by ?semester=9
        ov_s9 = self.client.get("/api/admin/overview/?semester=9")
        self.assertEqual(ov_s9.status_code, 200)
        self.assertEqual(ov_s9.json()["kpis"]["total_subjects"], 1)

        # Deactivating student updates live KPI counts immediately
        self.client.post(f"/api/users/{stu9.id}/toggle-active/", {}, format="json")
        ov_after = self.client.get(f"/api/admin/overview/?batch={b9.id}").json()["kpis"]
        self.assertEqual(ov_after["active_students"], 0)
        self.assertEqual(ov_after["disabled_students"], 1)

        # Filtering by non-existent integer batch -> 0s cleanly; non-integer -> 400
        self.assertEqual(self.client.get("/api/admin/overview/?batch=999999").status_code, 200)
        self.assertEqual(self.client.get("/api/admin/overview/?batch=abc").status_code, 400)
        self.assertEqual(self.client.get("/api/admin/overview/?department=abc").status_code, 400)

    def test_rbac_tokens_self_protection_and_case_insensitive_username(self):
        # Missing / invalid / expired JWT rejected
        self.assertEqual(self.client.get("/api/admin/overview/").status_code, 401)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer invalid.token.value")
        self.assertEqual(self.client.get("/api/admin/overview/").status_code, 401)

        expired = AccessToken.for_user(self.admin)
        expired.set_exp(lifetime=timedelta(seconds=-60))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(expired)}")
        self.assertEqual(self.client.get("/api/admin/overview/").status_code, 401)
        self.client.credentials()

        # Self-role-change & self-deactivation blocked even for authenticated Admin
        self._auth("qa_admin", "AdminPassword1!")
        self_role = self.client.patch(f"/api/users/{self.admin.id}/", {"role": "student"}, format="json")
        self.assertEqual(self_role.status_code, 400)
        self_dis1 = self.client.patch(f"/api/users/{self.admin.id}/", {"is_active": False}, format="json")
        self.assertEqual(self_dis1.status_code, 400)
        self_dis2 = self.client.patch(f"/api/users/{self.admin.id}/", {"status": "disabled"}, format="json")
        self.assertEqual(self_dis2.status_code, 400)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, User.Role.ADMIN)
        self.assertTrue(self.admin.is_active)

        # Mass assignment protection: Faculty cannot elevate self via PATCH or create Admin
        self._auth("qa_faculty", "FacPassword1!")
        self.assertEqual(self.client.patch(f"/api/users/{self.faculty.id}/", {"role": "admin", "is_superuser": True}, format="json").status_code, 403)

        # Case-insensitive duplicate username prevented
        self._auth("qa_admin", "AdminPassword1!")
        dup_u = self.client.post(
            "/api/users/",
            {"username": "QA_ADMIN", "email": "other_admin@labora.edu", "role": "teacher", "full_name": "Dup"},
            format="json",
        )
        self.assertEqual(dup_u.status_code, 400)

    def test_security_sqli_invalid_ids_file_uploads_and_postgres_integrity(self):
        self._auth("qa_admin", "AdminPassword1!")

        # PostgreSQL engine verification
        self.assertEqual(connection.vendor, "postgresql")

        # SQL injection payloads in search do not leak/break
        sqli = self.client.get("/api/users/?q=' OR '1'='1'; DROP TABLE accounts_user;--")
        self.assertEqual(sqli.status_code, 200)
        self.assertEqual(sqli.json(), [])
        self.assertTrue(User.objects.filter(username="qa_admin").exists())

        # Invalid int IDs return 400 instead of 500
        b = Batch.objects.create(department=self.dept, name="2026-28", semester=3)
        subj = Subject.objects.create(code="MCA301", name="DBMS Lab", department=self.dept, academic_year="2026-28", semester=3)
        self.assertEqual(self.client.post(f"/api/batches/{b.id}/assign-students/", {"student_ids": ["bad"]}, format="json").status_code, 400)
        self.assertEqual(self.client.post(f"/api/subjects/{subj.id}/enroll/", {"student_ids": ["bad"]}, format="json").status_code, 400)
        self.assertEqual(self.client.post(f"/api/subjects/{subj.id}/enroll-batch/", {"batch_id": "bad"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(f"/api/subjects/{subj.id}/remove-student/", {"student_id": "bad"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(f"/api/subjects/{subj.id}/faculty/", {"action": "add", "faculty_id": "bad"}, format="json").status_code, 400)
        self.assertEqual(self.client.post("/api/users/bulk-status/", {"user_ids": ["bad"]}, format="json").status_code, 400)
        self.assertEqual(self.client.get("/api/batches/?department=bad").status_code, 400)
        self.assertEqual(self.client.get("/api/subjects/?department=bad").status_code, 400)
        self.assertEqual(self.client.get("/api/users/?department=bad").status_code, 400)

        # File upload validation (empty, oversized, invalid MIME/magic bytes, SVG XSS blocked, valid accepted)
        empty_docx = SimpleUploadedFile("empty.docx", b"", content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.assertEqual(self.client.post("/api/college-settings/template/?type=record", {"file": empty_docx}, format="multipart").status_code, 400)

        huge_docx = SimpleUploadedFile("huge.docx", b"X" * (5 * 1024 * 1024 + 10), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.assertEqual(self.client.post("/api/college-settings/template/?type=record", {"file": huge_docx}, format="multipart").status_code, 400)

        svg_logo = SimpleUploadedFile("xss.svg", b"<svg onload=alert(1)></svg>", content_type="image/svg+xml")
        self.assertEqual(self.client.post("/api/college-settings/logo/", {"file": svg_logo}, format="multipart").status_code, 400)

        fake_png = SimpleUploadedFile("fake.png", b"not-a-real-png-image", content_type="image/png")
        self.assertEqual(self.client.post("/api/college-settings/logo/", {"file": fake_png}, format="multipart").status_code, 400)

        huge_png = SimpleUploadedFile("big.png", b"0" * (2 * 1024 * 1024 + 10), content_type="image/png")
        self.assertEqual(self.client.post("/api/college-settings/logo/", {"file": huge_png}, format="multipart").status_code, 400)

        ok_logo = self.client.post("/api/college-settings/logo/", {"file": self._valid_png()}, format="multipart")
        self.assertEqual(ok_logo.status_code, 200, ok_logo.content)
        self.assertTrue(ok_logo.json()["has_logo"])
        self.assertEqual(self.client.delete("/api/college-settings/logo/").status_code, 200)

        # Atomic rollback check
        try:
            with transaction.atomic():
                Batch.objects.create(department=self.dept, name="ROLLBACK-TEST", semester=5)
                raise RuntimeError("Force rollback")
        except RuntimeError:
            pass
        self.assertFalse(Batch.objects.filter(name="ROLLBACK-TEST").exists())

        # Admin portal template contains Semester 1-10 JS & Dashboard filter controls
        html_resp = self.client.get("/portal/admin/")
        self.assertEqual(html_resp.status_code, 200)
        self.assertIn(b"semOpts()", html_resp.content)
        self.assertIn(b'data-df="', html_resp.content)
        self.assertIn(b"sel('sem'", html_resp.content)


class NormalizationAndConsolidationRegressionTests(TestCase):
    """Verify PostgreSQL Check/Unique constraints, User invariants, permissions, and frontend wiring."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept = Department.objects.create(code="CSE", name="Computer Science")
        self.other_dept = Department.objects.create(code="IT", name="Information Technology")
        self.batch = Batch.objects.create(department=self.dept, name="2026-28", semester=1)

    def test_postgres_check_and_case_insensitive_unique_constraints(self):
        # PostgreSQL CheckConstraint rejects semester 0 and 11 even bypassing DRF serializers
        for bad_sem in (0, 11):
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    Batch.objects.create(department=self.dept, name=f"B-{bad_sem}", semester=bad_sem)
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    Subject.objects.create(
                        department=self.dept, code=f"SUB{bad_sem}", name="Bad",
                        academic_year="2026-28", semester=bad_sem,
                    )

        # Case-insensitive unique constraints enforced directly at PostgreSQL level
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Department.objects.create(code="cse", name="Different Dept")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Batch.objects.create(department=self.dept, name="2026-28".upper(), semester=2)
        Subject.objects.create(department=self.dept, code="CS101", name="DSA", academic_year="2026-28", semester=2)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Subject.objects.create(department=self.dept, code="cs101", name="Dup", academic_year="2026-28", semester=2)

        User.objects.create_user(
            "stu_ci", email="CI_User@labora.edu", password="Password1!",
            role=User.Role.STUDENT, batch=self.batch, roll_no="CS001", status=User.AccountStatus.ACTIVE,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                User.objects.create_user("STU_CI", email="other@labora.edu", password="Password1!", role=User.Role.STUDENT)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                User.objects.create_user("other_ci", email="ci_user@labora.edu", password="Password1!", role=User.Role.STUDENT)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                User.objects.create_user(
                    "other_roll", email="roll2@labora.edu", password="Password1!",
                    role=User.Role.STUDENT, batch=self.batch, roll_no="cs001",
                )

    def test_user_model_invariants_and_disabled_permission_guard(self):
        # Student assigned a batch automatically inherits batch.department on save()
        stu = User.objects.create_user(
            "sync_stu", email="sync@labora.edu", password="Password1!",
            role=User.Role.STUDENT, department=self.other_dept, batch=self.batch,
            roll_no="SYNC1", status=User.AccountStatus.ACTIVE,
        )
        stu.refresh_from_db()
        self.assertEqual(stu.department_id, self.dept.id)

        # Teacher cannot be assigned to a batch on full_clean()
        fac = User.objects.create_user(
            "sync_fac", email="syncfac@labora.edu", password="Password1!",
            role=User.Role.TEACHER, department=self.dept, status=User.AccountStatus.ACTIVE,
        )
        fac.batch = self.batch
        with self.assertRaises(ValidationError):
            fac.full_clean()
        fac.batch = None

        # Disabled status syncs is_active=False and blocks API access even with pre-issued token
        tok = AccessToken.for_user(stu)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(tok)}")
        self.assertEqual(self.client.get("/api/batches/").status_code, 200)

        stu.status = User.AccountStatus.DISABLED
        stu.save()
        stu.refresh_from_db()
        self.assertFalse(stu.is_active)
        self.assertEqual(self.client.get("/api/batches/").status_code, 401)

    def test_portals_share_labora_api_and_question_portal_renders(self):
        qp = self.client.get("/question-portal/")
        self.assertEqual(qp.status_code, 200)
        self.assertIn(b"api.js", qp.content)
        self.assertIn(b"LaboraAPI.download", qp.content)
        for route in ("/portal/admin/", "/portal/faculty/", "/portal/student/"):
            r = self.client.get(route)
            self.assertEqual(r.status_code, 200, route)
            self.assertIn(b"LaboraAPI.toast", r.content)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AdminBatchRosterManagementTests(TestCase):
    """Tests for Admin Batch Cohort & Student Roster Management."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.dept_mca = Department.objects.create(code="MCA", name="Computer Applications")
        self.dept_msc = Department.objects.create(code="MSC", name="Computer Science")
        self.admin = User.objects.create_user(
            "roster_admin", email="roster_admin@labora.edu", password="AdminPassword1!",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            status=User.AccountStatus.ACTIVE,
        )
        self.teacher = User.objects.create_user(
            "roster_teacher", email="roster_teacher@labora.edu", password="FacPassword1!",
            role=User.Role.TEACHER, department=self.dept_mca,
            status=User.AccountStatus.ACTIVE,
        )
        self.batch_a = Batch.objects.create(
            name="MCA 2025-27", department=self.dept_mca, start_year=2025, end_year=2027, semester=1
        )
        self.batch_b = Batch.objects.create(
            name="MSC 2025-27", department=self.dept_msc, start_year=2025, end_year=2027, semester=1
        )
        self.stu_in_b = User.objects.create_user(
            "stu_b", email="stub@labora.edu", password="StuPassword1!",
            first_name="Bina", last_name="Nair",
            role=User.Role.STUDENT, department=self.dept_msc, batch=self.batch_b,
            roll_no="MSC001", status=User.AccountStatus.ACTIVE,
        )
        self.stu_u1 = User.objects.create_user(
            "stu_u1", email="ananya.rao@labora.edu", password="StuPassword1!",
            first_name="Ananya", last_name="Rao",
            role=User.Role.STUDENT, roll_no="MCA2501", status=User.AccountStatus.ACTIVE,
        )
        self.stu_u2 = User.objects.create_user(
            "stu_u2", email="vikram.s@labora.edu", password="StuPassword1!",
            first_name="Vikram", last_name="Sen",
            role=User.Role.STUDENT, roll_no="MCA2502", status=User.AccountStatus.ACTIVE,
        )
        self.stu_u3 = User.objects.create_user(
            "stu_u3", email="diya.k@labora.edu", password="StuPassword1!",
            first_name="Diya", last_name="Kapoor",
            role=User.Role.STUDENT, roll_no="MCA2503", status=User.AccountStatus.ACTIVE,
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _auth(self, username, password):
        self.client.credentials()
        res = self.client.post("/api/auth/login/", {"username": username, "password": password}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + res.json()["access"])
        return res.json()

    def _xlsx(self, rows, filename="students.xlsx"):
        buf = io.BytesIO()
        wb = xlsxwriter.Workbook(buf, {"in_memory": True})
        ws = wb.add_worksheet("Students")
        for r_i, row in enumerate(rows):
            for c_i, v in enumerate(row):
                ws.write(r_i, c_i, v)
        wb.close()
        return SimpleUploadedFile(
            filename, buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def test_permissions_reject_non_admin_and_inactive_admin(self):
        csv_file = SimpleUploadedFile("s.csv", b"Student Name,Roll Number,Email\nA,R1,a@labora.edu\n", content_type="text/csv")
        endpoints = [
            ("get", "/api/admin/batches/"),
            ("post", "/api/admin/batches/"),
            ("get", f"/api/admin/batches/{self.batch_a.id}/students/"),
            ("post", f"/api/admin/batches/{self.batch_a.id}/students/"),
            ("delete", f"/api/admin/batches/{self.batch_a.id}/students/{self.stu_in_b.id}/"),
            ("post", f"/api/admin/batches/{self.batch_a.id}/students/import/"),
            ("get", f"/api/admin/batches/{self.batch_a.id}/students/import-template/"),
            ("get", "/api/admin/students/unassigned/"),
        ]
        for method, url in endpoints:
            self.client.credentials()
            self.assertEqual(getattr(self.client, method)(url, {}, format="json").status_code, 401, f"anon {method} {url}")

        for uname, pw in [("roster_teacher", "FacPassword1!"), ("stu_b", "StuPassword1!")]:
            self._auth(uname, pw)
            for method, url in endpoints:
                if "import/" in url:
                    csv_file.seek(0)
                    r = self.client.post(url, {"file": csv_file}, format="multipart")
                else:
                    r = getattr(self.client, method)(url, {}, format="json")
                self.assertEqual(r.status_code, 403, f"{uname} {method} {url}")

        # Disabled admin cannot access even with existing token
        tok = AccessToken.for_user(self.admin)
        self.admin.is_active = False
        self.admin.save()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(tok)}")
        self.assertEqual(self.client.get("/api/admin/batches/").status_code, 401)

    def test_batch_years_validation_and_list_shape(self):
        self._auth("roster_admin", "AdminPassword1!")

        # Invalid year range rejected
        bad = self.client.post(
            "/api/admin/batches/",
            {"department": self.dept_mca.id, "name": "MCA 2027-25", "start_year": 2027, "end_year": 2025, "semester": 1},
            format="json",
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("end_year", bad.json())

        # Valid batch creation with start/end year
        ok = self.client.post(
            "/api/admin/batches/",
            {"department": self.dept_mca.id, "name": "MCA 2026-28", "start_year": 2026, "end_year": 2028, "semester": 2},
            format="json",
        )
        self.assertEqual(ok.status_code, 201, ok.content)
        self.assertEqual(ok.json()["start_year"], 2026)
        self.assertEqual(ok.json()["end_year"], 2028)

        # GET /api/admin/batches/ exposes student_count, department id/name, semester, years
        lst = self.client.get("/api/admin/batches/")
        self.assertEqual(lst.status_code, 200)
        by_id = {b["id"]: b for b in lst.json()}
        self.assertEqual(by_id[self.batch_a.id]["student_count"], 0)
        self.assertEqual(by_id[self.batch_a.id]["department"], self.dept_mca.id)
        self.assertEqual(by_id[self.batch_a.id]["department_name"], "Computer Applications")
        self.assertEqual(by_id[self.batch_a.id]["semester"], 1)
        self.assertEqual(by_id[self.batch_b.id]["student_count"], 1)

    def test_add_search_paginate_move_and_remove_students(self):
        from django.contrib.admin.models import LogEntry
        self._auth("roster_admin", "AdminPassword1!")

        # Unassigned list includes u1..u3 and excludes stu_in_b and teacher
        un = self.client.get("/api/admin/students/unassigned/")
        self.assertEqual(un.status_code, 200)
        un_ids = {s["id"] for s in un.json()["results"]}
        self.assertEqual(un_ids, {self.stu_u1.id, self.stu_u2.id, self.stu_u3.id})

        # Unassigned list is searchable
        un_q = self.client.get("/api/admin/students/unassigned/?q=Vikram")
        self.assertEqual(un_q.status_code, 200)
        self.assertEqual([s["id"] for s in un_q.json()["results"]], [self.stu_u2.id])

        # Reject non-student role (all-or-nothing)
        bad_role = self.client.post(
            f"/api/admin/batches/{self.batch_a.id}/students/",
            {"student_ids": [self.stu_u1.id, self.teacher.id]},
            format="json",
        )
        self.assertEqual(bad_role.status_code, 400)
        self.assertEqual(bad_role.json()["errors"][0]["code"], "invalid_role")
        self.stu_u1.refresh_from_db()
        self.assertIsNone(self.stu_u1.batch_id)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.role, User.Role.TEACHER)

        # Reject student already in another batch when move is false
        bad_assigned = self.client.post(
            f"/api/admin/batches/{self.batch_a.id}/students/",
            {"student_ids": [self.stu_u1.id, self.stu_in_b.id]},
            format="json",
        )
        self.assertEqual(bad_assigned.status_code, 400)
        self.assertEqual(bad_assigned.json()["errors"][0]["code"], "already_assigned")
        self.stu_u1.refresh_from_db()
        self.assertIsNone(self.stu_u1.batch_id)

        # Bulk add unassigned students
        add_ok = self.client.post(
            f"/api/admin/batches/{self.batch_a.id}/students/",
            {"student_ids": [self.stu_u1.id, self.stu_u2.id, self.stu_u3.id]},
            format="json",
        )
        self.assertEqual(add_ok.status_code, 200, add_ok.content)
        self.assertEqual(add_ok.json()["added"], 3)
        self.assertEqual(add_ok.json()["batch"]["student_count"], 3)

        # Unassigned list now empty
        self.assertEqual(self.client.get("/api/admin/students/unassigned/").json()["count"], 0)

        # Paginated + searchable GET /api/admin/batches/<id>/students/
        pg1 = self.client.get(f"/api/admin/batches/{self.batch_a.id}/students/?page=1&page_size=2")
        self.assertEqual(pg1.status_code, 200)
        self.assertEqual(pg1.json()["count"], 3)
        self.assertEqual(pg1.json()["total_pages"], 2)
        self.assertEqual(len(pg1.json()["results"]), 2)

        q_res = self.client.get(f"/api/admin/batches/{self.batch_a.id}/students/?q=MCA2503")
        self.assertEqual(q_res.status_code, 200, f"Search response: {q_res.content.decode()}")
        self.assertEqual(q_res.json()["count"], 1)
        self.assertEqual(q_res.json()["results"][0]["email"], "diya.k@labora.edu")
        

        q_name = self.client.get(f"/api/admin/batches/{self.batch_a.id}/students/?q=Ananya%20Rao")
        self.assertEqual(q_name.json()["count"], 1)

        # Move flag transfers student from batch_b to batch_a and updates both counts
        move_res = self.client.post(
            f"/api/admin/batches/{self.batch_a.id}/students/",
            {"student_ids": [self.stu_in_b.id], "move": True},
            format="json",
        )
        self.assertEqual(move_res.status_code, 200, move_res.content)
        self.assertEqual(move_res.json()["moved"], 1)
        self.assertEqual(move_res.json()["batch"]["student_count"], 4)
        self.stu_in_b.refresh_from_db()
        self.assertEqual(self.stu_in_b.batch_id, self.batch_a.id)
        self.assertEqual(self.stu_in_b.department_id, self.dept_mca.id)

        # Remove student sets batch to null and restores them to unassigned list
        rm = self.client.delete(f"/api/admin/batches/{self.batch_a.id}/students/{self.stu_u2.id}/")
        self.assertEqual(rm.status_code, 200, rm.content)
        self.assertEqual(rm.json()["batch"]["student_count"], 3)
        self.stu_u2.refresh_from_db()
        self.assertIsNone(self.stu_u2.batch_id)
        un_after = self.client.get("/api/admin/students/unassigned/")
        self.assertEqual([s["id"] for s in un_after.json()["results"]], [self.stu_u2.id])

        # Removing teacher or non-member student rejected
        self.assertEqual(
            self.client.delete(f"/api/admin/batches/{self.batch_a.id}/students/{self.teacher.id}/").status_code,
            400,
        )
        self.assertEqual(
            self.client.delete(f"/api/admin/batches/{self.batch_a.id}/students/{self.stu_u2.id}/").status_code,
            404,
        )

        # LogEntry audit entries recorded
        msgs = " | ".join(LogEntry.objects.values_list("change_message", flat=True))
        self.assertIn("Added 3 student(s)", msgs)
        self.assertIn("Removed student", msgs)

    def test_batch_student_import_preview_confirm_duplicates_and_invalid_files(self):
        from django.contrib.admin.models import LogEntry
        self._auth("roster_admin", "AdminPassword1!")

        # Download template
        tpl = self.client.get(f"/api/admin/batches/{self.batch_a.id}/students/import-template/")
        self.assertEqual(tpl.status_code, 200)
        self.assertTrue(b"".join(tpl.streaming_content).startswith(b"PK"))

        # Reject invalid/empty files
        bad_txt = SimpleUploadedFile("bad.txt", b"hello", content_type="text/plain")
        self.assertEqual(
            self.client.post(f"/api/admin/batches/{self.batch_a.id}/students/import/", {"file": bad_txt}, format="multipart").status_code,
            400,
        )
        empty_xlsx = SimpleUploadedFile("empty.xlsx", b"", content_type="application/octet-stream")
        self.assertEqual(
            self.client.post(f"/api/admin/batches/{self.batch_a.id}/students/import/", {"file": empty_xlsx}, format="multipart").status_code,
            400,
        )
        corrupt_xlsx = SimpleUploadedFile("corrupt.xlsx", b"not-a-zip", content_type="application/octet-stream")
        self.assertEqual(
            self.client.post(f"/api/admin/batches/{self.batch_a.id}/students/import/", {"file": corrupt_xlsx}, format="multipart").status_code,
            400,
        )

        # Preview step detects DB duplicates (case-insensitive email & roll_no), intra-file duplicates, and invalid rows
        xlsx = self._xlsx([
            ["Student Name", "Roll Number", "Email"],
            ["Kiran Das", "MCA2510", "kiran.das@labora.edu"],
            ["Dup Email DB", "MCA2511", "ANANYA.RAO@LABORA.EDU"],
            ["Dup Roll DB", "mca2501", "fresh@labora.edu"],
            ["Dup Email File", "MCA2512", "KIRAN.DAS@LABORA.EDU"],
            ["Missing Email", "MCA2513", ""],
            ["Bad Email", "MCA2514", "not-an-email"],
        ])
        pv = self.client.post(
            f"/api/admin/batches/{self.batch_a.id}/students/import/?preview=1",
            {"file": xlsx},
            format="multipart",
        )
        self.assertEqual(pv.status_code, 200, pv.content)
        self.assertTrue(pv.json()["preview"])
        self.assertEqual(pv.json()["summary"], {"total": 6, "valid": 1, "invalid": 2, "duplicate": 3})
        self.assertFalse(User.objects.filter(email="kiran.das@labora.edu").exists())

        # Confirm step creates valid row, assigns batch & department, sends invitation email, skips invalid/dups
        xlsx.seek(0)
        imp = self.client.post(
            f"/api/admin/batches/{self.batch_a.id}/students/import/",
            {"file": xlsx, "confirm": "1"},
            format="multipart",
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        self.assertEqual(imp.json()["created"], 1)
        self.assertEqual(imp.json()["skipped"], 5)
        self.assertEqual(imp.json()["batch"]["student_count"], 1)

        kiran = User.objects.get(email="kiran.das@labora.edu")
        self.assertEqual(kiran.role, User.Role.STUDENT)
        self.assertEqual(kiran.batch_id, self.batch_a.id)
        self.assertEqual(kiran.department_id, self.dept_mca.id)
        self.assertEqual(kiran.status, User.AccountStatus.PENDING_ACTIVATION)
        self.assertTrue(kiran.activation_token)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(kiran.email, mail.outbox[0].to)

        # CSV import also works
        csv_data = SimpleUploadedFile(
            "more.csv",
            b"Student Name,Roll Number,Email\nNeha Iyer,MCA2515,neha.iyer@labora.edu\n",
            content_type="text/csv",
        )
        imp_csv = self.client.post(
            f"/api/admin/batches/{self.batch_a.id}/students/import/",
            {"file": csv_data},
            format="multipart",
        )
        self.assertEqual(imp_csv.status_code, 200, imp_csv.content)
        self.assertEqual(imp_csv.json()["created"], 1)
        self.assertEqual(imp_csv.json()["batch"]["student_count"], 2)
        self.assertTrue(LogEntry.objects.filter(change_message__icontains="Imported 1 student(s)").exists())

        # Admin portal renders Manage Students & single-source Lab Record Templates UI hooks
        html = self.client.get("/portal/admin/").content.decode()
        self.assertIn("Manage Students", html)
        self.assertIn("LaboraAPI.admin", html)
        self.assertIn("Add Template", html)
        self.assertIn("Sample Record Template", html)
        self.assertIn("Upload Word Template (.docx)", html)
        self.assertIn("No templates uploaded yet", html)
        self.assertIn("previewTemplate", html)
        self.assertIn("saveTemplateContent", html)
        self.assertIn("downloadTemplate", html)
        self.assertIn("Edit Document", html)
        self.assertIn("contenteditable", html)
        self.assertNotIn("TPL_META_KEY", html)
        self.assertNotIn("System default", html)
        self.assertNotIn("Sample Section Template", html)
        self.assertNotIn("Institution Settings", html)
        self.assertNotIn("Editable Template Content", html)
        self.assertNotIn("Description / Notes", html)

    def test_refined_admin_user_details_departments_and_overview_filters(self):
        from labs.models import Practical, Submission
        self._auth("roster_admin", "AdminPassword1!")

        subj = Subject.objects.create(
            code="MCA102", name="Data Structures Lab", semester=1, academic_year="MCA 2025-27", department=self.dept_mca
        )
        subj.add_teacher(self.teacher)
        subj.add_student(self.stu_in_b)
        prac = Practical.objects.create(subject=subj, experiment_no=1, title="Linked List", created_by=self.teacher, is_published=True)
        Submission.objects.create(practical=prac, student=self.stu_in_b, code="print(1)", status=Submission.Status.SUBMITTED)

        # Faculty detail excludes practicals_created, pending_reviews, review_history
        fac_det = self.client.get(f"/api/admin/users/{self.teacher.id}/detail/")
        self.assertEqual(fac_det.status_code, 200)
        fd = fac_det.json()
        self.assertEqual(len(fd["subjects"]), 1)
        self.assertEqual(fd["subjects"][0]["student_count"], 1)
        self.assertNotIn("practicals_created", fd)
        self.assertNotIn("pending_reviews", fd)
        self.assertNotIn("review_history", fd)

        # Student detail excludes source-code submissions dump & per-practical list
        stu_det = self.client.get(f"/api/admin/users/{self.stu_in_b.id}/detail/")
        self.assertEqual(stu_det.status_code, 200)
        sd = stu_det.json()
        self.assertNotIn("submissions", sd)
        self.assertEqual(len(sd["enrolled"]), 1)
        self.assertNotIn("practicals", sd["enrolled"][0])
        self.assertEqual(sd["summary"], {"total": 1, "approved": 0})

        # Department list includes accurate annotated counts
        depts = self.client.get("/api/departments/").json()
        by_code = {d["code"]: d for d in depts}
        self.assertEqual(by_code["MCA"]["batch_count"], 1)
        self.assertEqual(by_code["MCA"]["subject_count"], 1)

        # Overview filtered by department works cleanly
        ov = self.client.get(f"/api/admin/overview/?department={self.dept_mca.id}")
        self.assertEqual(ov.status_code, 200)
        self.assertEqual(ov.json()["kpis"]["total_subjects"], 1)
        self.assertEqual(ov.json()["kpis"]["total_batches"], 1)












