import io
import os
import shutil
import tempfile
import time
import zipfile

import xlsxwriter
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from docx import Document
from pypdf import PdfReader
from rest_framework.test import APIClient

from accounts.models import Batch, CollegeSettings, Department, Subject, User
from labs.models import Practical, Submission
from labs.secure_browser import compute_signature

KEY = "test-key"

PY_PRIME = (
    "n = int(input('Enter a number: '))\n"
    "print('Prime' if n > 1 and all(n % i for i in range(2, int(n**0.5) + 1)) else 'Not prime')\n"
)
C_SUM = (
    "#include <stdio.h>\nint main(){int n,x,s=0;scanf(\"%d\",&n);"
    "for(int i=0;i<n;i++){scanf(\"%d\",&x);s+=x;}printf(\"Sum = %d\\n\",s);return 0;}\n"
)
JAVA_FACT = (
    "import java.util.Scanner;\npublic class Main{static long f(int n){return n<=1?1:n*f(n-1);}"
    "public static void main(String[] a){int n=new Scanner(System.in).nextInt();System.out.println(f(n));}}\n"
)


@override_settings(CODE_EXECUTOR="local", SECURE_BROWSER_KEY=KEY)
class LaboraFlowTests(TestCase):
    def setUp(self):
        with open(os.devnull, "w") as devnull:
            call_command("seed_demo", stdout=devnull)
        self.c = APIClient()
        self.py = Practical.objects.filter(language="python", experiment_no=2).first()
        self.cprog = Practical.objects.filter(language="c", experiment_no=2).first()
        self.java = Practical.objects.filter(language="java", experiment_no=2).first()

    def login(self, username, pw):
        r = self.c.post("/api/auth/login/", {"username": username, "password": pw}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.c.credentials(HTTP_AUTHORIZATION="Bearer " + r.json()["access"])

    def signed(self, method, path):
        ts = str(int(time.time()))
        return {"HTTP_X_LABORA_TS": ts, "HTTP_X_LABORA_SIGNATURE": compute_signature(KEY, ts, method, path)}

    def test_secure_browser_required(self):
        self.py.require_secure_browser = True
        self.py.save()
        self.login("student1", "student123")
        path = f"/api/workspace/{self.py.id}/"
        r = self.c.get(path)
        self.assertEqual(r.status_code, 403)
        self.assertIn("Secure Browser", str(r.content))
        r = self.c.get(path, **self.signed("GET", path))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["secure_browser"])
        bad = self.signed("GET", path)
        bad["HTTP_X_LABORA_SIGNATURE"] = "0" * 64
        self.assertEqual(self.c.get(path, **bad).status_code, 403)

    def test_student_login_gate(self):
        cs = CollegeSettings.load()
        cs.secure_browser_enabled = True
        cs.save()
        r = self.c.post("/api/auth/login/", {"username": "student1", "password": "student123"}, format="json")
        self.assertEqual(r.status_code, 403)
        r = self.c.post(
            "/api/auth/login/",
            {"username": "student1", "password": "student123"},
            format="json",
            **self.signed("POST", "/api/auth/login/"),
        )
        self.assertEqual(r.status_code, 200)
        r = self.c.post("/api/auth/login/", {"username": "teacher", "password": "teacher123"}, format="json")
        self.assertEqual(r.status_code, 200)

    def test_run_all_languages(self):
        self.login("student1", "student123")
        r = self.c.post(f"/api/workspace/{self.py.id}/run/", {"code": PY_PRIME, "stdin": "7\n"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "Accepted", r.json())
        self.assertIn("Prime", r.json()["stdout"])

        # Also test JavaScript execution via Node in a subject practical
        subj = Subject.objects.filter(memberships__user__username="student1").first()
        js_prac = Practical.objects.create(
            subject=subj, experiment_no=99, title="JS Sum", question="Sum", language="javascript", is_published=True
        )
        rj = self.c.post(f"/api/workspace/{js_prac.id}/run/", {"code": "console.log(2 + 3);", "stdin": ""}, format="json")
        self.assertEqual(rj.status_code, 200, rj.content)
        self.assertEqual(rj.json()["status"], "Accepted")
        self.assertIn("5", rj.json()["stdout"])

    def test_compile_error_reported(self):
        self.login("student1", "student123")
        r = self.c.post(f"/api/workspace/{self.py.id}/run/", {"code": "def broken(:\n  pass", "stdin": ""}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "Runtime Error (NZEC)")
        self.assertIn("SyntaxError", r.json()["stderr"])

    def test_full_flow_submit_approve_record(self):
        self.login("student1", "student123")
        base = f"/api/workspace/{self.py.id}/"
        self.c.get(base)
        r = self.c.post(base + "submit/", {"code": PY_PRIME}, format="json")
        self.assertEqual(r.status_code, 400)
        self.c.post(base + "run/", {"code": PY_PRIME, "stdin": "7\n"}, format="json")
        self.c.post(
            base + "events/",
            {
                "events": [
                    {"kind": "insert", "chars": 300, "t": int(time.time() * 1000)},
                    {"kind": "paste_blocked", "chars": 50},
                    {"kind": "run"},  # not allowed from client - ignored
                ]
            },
            format="json",
        )
        r = self.c.post(base + "submit/", {"code": PY_PRIME}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.c.post(base + "save/", {"code": "x"}, format="json").status_code, 403)

        sub = Submission.objects.get(practical=self.py, student__username="student1")
        self.login("student2", "student123")
        self.assertEqual(self.c.get(f"/api/submissions/{sub.id}/").status_code, 403)
        self.assertEqual(self.c.get(f"/api/records/submission/{sub.id}/").status_code, 404)

        self.login("teacher", "teacher123")
        rows = self.c.get(f"/api/practicals/{self.py.id}/submissions/").json()["rows"]
        row = [x for x in rows if x["submission_id"] == sub.id][0]
        codes = {i["code"] for i in row["indicators"]}
        self.assertTrue({"large_insertion", "blocked_paste"} <= codes, codes)
        self.assertEqual(len(rows), 4)
        detail = self.c.get(f"/api/submissions/{sub.id}/").json()
        self.assertGreaterEqual(len(detail["versions"]), 1)
        self.assertNotIn("run", [e["kind"] for e in detail["events"] if e["chars"] == 0 and e["detail"] == {}])
        r = self.c.post(f"/api/submissions/{sub.id}/approve/", {"result": "Verified."}, format="json")
        self.assertEqual(r.json()["status"], "approved")

        self.login("student1", "student123")
        r = self.c.get(f"/api/records/subject/{self.py.subject_id}/?type=docx")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"PK"))
        r = self.c.get(f"/api/records/submission/{sub.id}/?type=pdf")
        self.assertIn(r.status_code, (200, 501))
        if r.status_code == 200:
            self.assertTrue(r.content.startswith(b"%PDF"))

    def test_correction_unlocks(self):
        self.login("student1", "student123")
        base = f"/api/workspace/{self.py.id}/"
        self.c.post(base + "run/", {"code": PY_PRIME, "stdin": "7\n"}, format="json")
        self.c.post(base + "submit/", {"code": PY_PRIME}, format="json")
        sub = Submission.objects.get(practical=self.py, student__username="student1")
        self.login("teacher", "teacher123")
        self.c.post(f"/api/submissions/{sub.id}/request-correction/", {"note": "Add comments"}, format="json")
        self.login("student1", "student123")
        self.assertEqual(self.c.post(base + "save/", {"code": PY_PRIME + "# fixed\n"}, format="json").status_code, 200)

    def test_student_cannot_create_practical_or_see_question_directly(self):
        self.login("student1", "student123")
        r = self.c.post(
            "/api/practicals/",
            {"subject": self.py.subject_id, "experiment_no": 9, "title": "x", "aim": "x", "question": "x", "language": "c"},
            format="json",
        )
        self.assertEqual(r.status_code, 403)
        r = self.c.get(f"/api/practicals/{self.py.id}/")
        self.assertNotIn("question", r.json())

    def test_unenrolled_student_blocked(self):
        User.objects.create_user("outsider", password="pw12345", role="student")
        self.login("outsider", "pw12345")
        self.assertEqual(self.c.get(f"/api/workspace/{self.py.id}/").status_code, 403)


@override_settings(CODE_EXECUTOR="local", SECURE_BROWSER_KEY=KEY)
class ClassroomAndDemoWorkflowTests(TestCase):
    def setUp(self):
        self.c = APIClient()
        self.dept = Department.objects.create(code="MCA", name="Master of Computer Applications")
        self.batch = Batch.objects.create(name="2025-27", department=self.dept, semester=1)
        self.admin = User.objects.create_user("admin", email="admin@labora.edu", password="admin123", role="admin", is_staff=True, is_superuser=True, status=User.AccountStatus.ACTIVE)
        self.faculty = User.objects.create_user("faculty", email="faculty@labora.edu", password="faculty123", role="teacher", first_name="Dr. Meera", last_name="Krishnan", designation="Associate Professor", department=self.dept, status=User.AccountStatus.ACTIVE)
        self.stu1 = User.objects.create_user("devika", email="devika@labora.edu", password="student123", role="student", first_name="Devika", last_name="Nair", roll_no="MCA24017", batch=self.batch, department=self.dept, status=User.AccountStatus.ACTIVE)
        self.stu2 = User.objects.create_user("rohan", email="rohan@labora.edu", password="student123", role="student", first_name="Rohan", last_name="Pillai", roll_no="MCA24018", batch=self.batch, department=self.dept, status=User.AccountStatus.ACTIVE)

    def login(self, ident, pw):
        r = self.c.post("/api/auth/login/", {"username": ident, "password": pw}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.c.credentials(HTTP_AUTHORIZATION="Bearer " + r.json()["access"])
        return r.json()

    def _make_xlsx(self, rows):
        buf = io.BytesIO()
        wb = xlsxwriter.Workbook(buf, {"in_memory": True})
        ws = wb.add_worksheet("Students")
        for r_idx, row in enumerate(rows):
            for c_idx, val in enumerate(row):
                ws.write(r_idx, c_idx, val)
        wb.close()
        return SimpleUploadedFile(
            "students.xlsx",
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def _make_docx_template(self):
        doc = Document()
        doc.add_paragraph("{{ college_name }} - {{ subject_code }}")
        doc.add_paragraph("Student: {{ student_name }} ({{ roll_no }})")
        doc.add_paragraph("{% for entry in entries %}Exp {{ entry.experiment_no }}: {{ entry.title }} | {{ entry.output }}{% endfor %}")
        buf = io.BytesIO()
        doc.save(buf)
        return SimpleUploadedFile(
            "mca_tpl.docx",
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    def test_end_to_end_classroom_practical_execution_and_record(self):
        # 1. Login via email works
        me = self.login("faculty@labora.edu", "faculty123")
        self.assertEqual(me["user"]["role"], "teacher")

        # 2. Faculty creates a classroom & duplicate is blocked
        r = self.c.post("/api/classrooms/", {
            "name": "MCA Batch A – Python Lab",
            "course_code": "MCA303",
            "subject_name": "Python Programming Lab",
            "programme_code": "MCA",
            "batch": "Batch A",
        }, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        room_id = r.json()["id"]
        self.assertEqual(len(r.json()["join_code"]), 6)

        dup = self.c.post("/api/classrooms/", {
            "name": "Duplicate",
            "course_code": "MCA303",
            "subject_name": "Python Programming Lab",
            "programme_code": "MCA",
            "batch": "Batch A",
        }, format="json")
        self.assertEqual(dup.status_code, 400)

        # 3. Faculty adds existing student devika (NOT rohan yet)
        r = self.c.post(f"/api/classrooms/{room_id}/add-student/", {"identifier": "MCA24017"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["student"]["roll_no"], "MCA24017")

        # 4. Excel template download + preview + bulk import (with duplicate & existing student check)
        tpl_resp = self.c.get(f"/api/classrooms/{room_id}/excel-template/")
        self.assertEqual(tpl_resp.status_code, 200)
        self.assertTrue(tpl_resp.content.startswith(b"PK"))

        xlsx_file = self._make_xlsx([
            ["Student Name", "Student Email", "Username", "Register Number"],
            ["Anjana Das", "anjana@labora.edu", "anjana", "MCA24019"],
            ["Duplicate Email", "anjana@labora.edu", "anjana2", "MCA24020"],
            ["Missing Roll", "noroll@labora.edu", "noroll", ""],
        ])
        pv = self.c.post(f"/api/classrooms/{room_id}/import-students/preview/", {"file": xlsx_file}, format="multipart")
        self.assertEqual(pv.status_code, 200, pv.content)
        rows = pv.json()["rows"]
        self.assertTrue(rows[0]["ok"])
        self.assertFalse(rows[1]["ok"])
        self.assertFalse(rows[2]["ok"])

        xlsx_file.seek(0)
        imp = self.c.post(f"/api/classrooms/{room_id}/import-students/", {"file": xlsx_file}, format="multipart")
        self.assertEqual(imp.status_code, 200, imp.content)
        self.assertEqual(imp.json()["added"], 1)
        self.assertEqual(imp.json()["failed"], 2)

        # 5. Student visibility: devika sees classroom; rohan does NOT
        self.login("devika", "student123")
        self.assertEqual(len(self.c.get("/api/classrooms/").json()), 1)

        self.login("rohan", "student123")
        self.assertEqual(len(self.c.get("/api/classrooms/").json()), 0)

        # 6. Faculty adds rohan later -> classroom automatically appears on rohan's dashboard!
        self.login("faculty", "faculty123")
        self.c.post(f"/api/classrooms/{room_id}/add-student/", {"student_id": self.stu2.id}, format="json")
        self.login("rohan", "student123")
        self.assertEqual(len(self.c.get("/api/classrooms/").json()), 1)

        # 7. Faculty creates draft practical -> hidden from students -> publishes -> visible to students
        self.login("faculty", "faculty123")
        p_draft = self.c.post("/api/practicals/", {
            "classroom": room_id,
            "experiment_no": 1,
            "title": "Reverse String",
            "aim": "Read a string and print it reversed.",
            "question": "Read a string and print its reverse.",
            "language": "Python",
            "status": "draft",
            "max_marks": 10,
            "evaluation_criteria": [{"name": "Logic", "marks": 6}, {"name": "Output", "marks": 4}],
            "test_cases": [
                {"input_data": "hello\n", "expected_output": "olleh", "is_hidden": False},
                {"input_data": "labora\n", "expected_output": "arobal", "is_hidden": True},
            ],
        }, format="json")
        self.assertEqual(p_draft.status_code, 201, p_draft.content)
        prac_id = p_draft.json()["id"]

        self.login("devika", "student123")
        self.assertEqual(len(self.c.get(f"/api/practicals/?classroom={room_id}").json()), 0)

        self.login("faculty", "faculty123")
        pub = self.c.patch(f"/api/practicals/{prac_id}/", {"status": "published"}, format="json")
        self.assertEqual(pub.status_code, 200)
        self.assertTrue(pub.json()["is_published"])

        # 8. Student opens workspace -> hidden test cases are NOT exposed -> runs & submits
        self.login("devika", "student123")
        ws = self.c.get(f"/api/workspace/{prac_id}/").json()
        self.assertEqual(len(ws["practical"]["visible_tests"]), 1)
        self.assertEqual(ws["practical"]["hidden_test_count"], 1)
        self.assertNotIn("arobal", str(ws))

        code = "print(input()[::-1])\n"
        run_res = self.c.post(f"/api/workspace/{prac_id}/run/", {"code": code, "run_tests": True}, format="json")
        self.assertEqual(run_res.status_code, 200)
        self.assertTrue(run_res.json()["test_summary"]["all_passed"])

        # Record activity events
        ev_res = self.c.post(f"/api/workspace/{prac_id}/events/", {
            "events": [
                {"kind": "paste", "blocked": True, "origin": "external_or_unknown"},
                {"kind": "copy", "blocked": False},
                {"kind": "focus_lost"},
            ]
        }, format="json")
        self.assertEqual(ev_res.json()["stored"], 3)

        sub_res = self.c.post(f"/api/workspace/{prac_id}/submit/", {"code": code}, format="json")
        self.assertEqual(sub_res.status_code, 200, sub_res.content)
        self.assertEqual(sub_res.json()["test_summary"]["passed"], 2)
        self.assertEqual(sub_res.json()["test_summary"]["total"], 2)

        # Unapproved practical CANNOT be downloaded
        self.assertEqual(self.c.get(f"/api/records/classroom/{room_id}/").status_code, 404)

        # 9. Faculty requests changes -> student resubmits -> faculty approves
        self.login("faculty", "faculty123")
        sub_id = sub_res.json()["submission"]["id"]
        self.c.post(f"/api/submissions/{sub_id}/request-correction/", {"note": "Strip whitespace"}, format="json")

        self.login("devika", "student123")
        code2 = "print(input().strip()[::-1])\n"
        self.c.post(f"/api/workspace/{prac_id}/submit/", {"code": code2}, format="json")

        self.login("faculty", "faculty123")
        app_res = self.c.post(f"/api/submissions/{sub_id}/approve/", {
            "marks_awarded": 10,
            "result": "Reversed string verified.",
            "note": "Clean solution.",
        }, format="json")
        self.assertEqual(app_res.status_code, 200)
        self.assertEqual(app_res.json()["status"], "approved")

        # 10. Admin uploads lab record DOCX template & checks overview + user detail
        self.login("admin", "admin123")
        ov = self.c.get("/api/admin/overview/")
        self.assertEqual(ov.status_code, 200)
        self.assertGreaterEqual(ov.json()["kpis"]["total_subjects"], 1)
        udet = self.c.get(f"/api/admin/users/{self.stu1.id}/detail/")
        self.assertEqual(udet.status_code, 200)
        self.assertEqual(udet.json()["summary"]["approved"], 1)

        tpl_up = self.c.post(f"/api/departments/{self.dept.id}/template/", {"file": self._make_docx_template()}, format="multipart")
        self.assertEqual(tpl_up.status_code, 200)
        self.assertTrue(tpl_up.json()["has_record_template"])

        # 11. Student downloads approved Lab Record in PDF (with page slicing) and DOCX
        self.login("devika", "student123")
        pv_rec = self.c.get(f"/api/records/classroom/{room_id}/preview/")
        self.assertEqual(pv_rec.status_code, 200)
        self.assertEqual(len(pv_rec.json()["approved"]), 1)

        # Requesting unapproved Exp 2 must fail
        bad_exp = self.c.get(f"/api/records/classroom/{room_id}/?format=pdf&experiments=2")
        self.assertEqual(bad_exp.status_code, 400)

        pdf_all = self.c.get(f"/api/records/classroom/{room_id}/?format=pdf&experiments=1")
        self.assertEqual(pdf_all.status_code, 200)
        self.assertTrue(pdf_all.content.startswith(b"%PDF"))
        total_pages = len(PdfReader(io.BytesIO(pdf_all.content)).pages)
        self.assertGreaterEqual(total_pages, 2)

        pdf_p2 = self.c.get(f"/api/records/classroom/{room_id}/?format=pdf&experiments=1&pages=2")
        self.assertEqual(pdf_p2.status_code, 200)
        self.assertEqual(len(PdfReader(io.BytesIO(pdf_p2.content)).pages), 1)

        docx_rec = self.c.get(f"/api/records/classroom/{room_id}/?format=docx&experiments=1")
        self.assertEqual(docx_rec.status_code, 200)
        self.assertTrue(docx_rec.content.startswith(b"PK"))

        # 12. Removing student revokes classroom visibility
        self.login("faculty", "faculty123")
        self.c.post(f"/api/classrooms/{room_id}/remove-student/", {"student_id": self.stu2.id}, format="json")
        self.login("rohan", "student123")
        self.assertEqual(len(self.c.get("/api/classrooms/").json()), 0)
        self.assertEqual(self.c.get(f"/api/workspace/{prac_id}/").status_code, 403)

    def test_role_permissions_and_admin_import(self):
        # Another teacher cannot edit or view faculty's subject/classroom
        other_fac = User.objects.create_user("fac2", password="pw12345", role="teacher", status=User.AccountStatus.ACTIVE)
        subj_room = Subject.objects.create(
            name="OS Lab", code="MCA401", academic_year="Batch A", department=self.dept, semester=1
        )
        subj_room.add_teacher(self.faculty)

        self.login("fac2", "pw12345")
        self.assertEqual(len(self.c.get("/api/classrooms/").json()), 0)
        self.assertEqual(self.c.patch(f"/api/classrooms/{subj_room.id}/", {"name": "Hacked"}, format="json").status_code, 404)
        self.assertEqual(self.c.get("/api/admin/overview/").status_code, 403)

        # Student cannot access admin or classroom management endpoints
        self.login("devika", "student123")
        self.assertEqual(self.c.get("/api/admin/overview/").status_code, 403)
        self.assertEqual(self.c.post("/api/classrooms/", {"name": "S", "course_code": "S1", "subject_name": "S"}, format="json").status_code, 403)
        self.assertEqual(self.c.post(f"/api/departments/{self.dept.id}/template/", {}, format="multipart").status_code, 403)

        # Admin can create batch, subject, assign faculty, and bulk import students via XLSX
        self.login("admin", "admin123")
        b = self.c.post("/api/batches/", {"department": self.dept.id, "name": "2026-28", "semester": 1}, format="json")
        self.assertEqual(b.status_code, 201)
        bid = b.json()["id"]
        sub = self.c.post("/api/subjects/", {"code": "MCA201", "name": "DS Lab", "department": self.dept.id, "academic_year": "2026-28", "semester": 1}, format="json")
        self.assertEqual(sub.status_code, 201)
        sid = sub.json()["id"]
        asg = self.c.post(f"/api/subjects/{sid}/faculty/", {"action": "add", "faculty_id": other_fac.id}, format="json")
        self.assertEqual(asg.status_code, 200)
        self.assertIn(other_fac.id, asg.json()["teachers"])

        xlsx = self._make_xlsx([
            ["Student Name", "Roll Number", "Email"],
            ["Kiran Rao", "MCA26001", "kiran@labora.edu"],
            ["Dup Roll", "MCA26001", "kiran2@labora.edu"],
        ])
        imp = self.c.post("/api/users/import/", {"file": xlsx, "kind": "student", "batch_id": bid}, format="multipart")
        self.assertEqual(imp.status_code, 200, imp.content)
        self.assertEqual(imp.json()["created"], 1)
        self.assertEqual(imp.json()["skipped"], 1)

        # Integrated frontend portal pages render HTTP 200
        for route in ["/", "/portal/admin/", "/portal/faculty/", "/portal/student/"]:
            resp = self.c.get(route)
            self.assertEqual(resp.status_code, 200, route)
            self.assertIn(b"LABORA", resp.content)

    def test_question_sections_and_subject_report(self):
        self.login("faculty", "faculty123")
        subj = Subject.objects.create(code="MCA205", name="OS Lab", semester=1, academic_year="2025-27", department=self.dept)
        subj.add_teacher(self.faculty)
        subj.add_student(self.stu1)

        sec = self.c.post("/api/question-sections/", {"subject": subj.id, "section_number": 1, "title": "Basics", "description": "Intro"}, format="json")
        self.assertEqual(sec.status_code, 201, sec.content)
        sec_id = sec.json()["id"]

        q = self.c.post("/api/questions/", {"section": sec_id, "question_no": 1, "text": "Explain processes."}, format="json")
        self.assertEqual(q.status_code, 201, q.content)

        # Student can view and download PDF/DOCX section questions
        self.login("devika", "student123")
        self.assertEqual(len(self.c.get(f"/api/question-sections/?subject={subj.id}").json()), 1)
        pdf = self.c.get(f"/api/question-sections/{sec_id}/download/?type=pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        docx = self.c.get(f"/api/question-sections/{sec_id}/download/?type=docx")
        self.assertEqual(docx.status_code, 200)
        self.assertTrue(docx.content.startswith(b"PK"))

        # Faculty & Admin can read subject report
        self.login("faculty", "faculty123")
        rep = self.c.get(f"/api/reports/subject/{subj.id}/")
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(rep.json()["subject"]["code"], "MCA205")


@override_settings(
    CODE_EXECUTOR="local",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class AdminFacultyStudentSemesterIntegrationTests(TestCase):
    """Full 15-step Admin -> Faculty -> Student E2E integration tests across Semesters 1, 8, 9, and 10."""

    def setUp(self):
        cache.clear()
        self._media_dir = tempfile.mkdtemp(prefix="labora_qa_media_")
        self._override = override_settings(MEDIA_ROOT=self._media_dir)
        self._override.enable()
        self.c = APIClient()
        self.dept = Department.objects.create(code="INTMCA", name="Integrated MCA")
        self.admin = User.objects.create_user(
            "int_admin", email="int_admin@labora.edu", password="AdminPassword1!",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True, status=User.AccountStatus.ACTIVE,
        )

    def tearDown(self):
        cache.clear()
        self._override.disable()
        shutil.rmtree(self._media_dir, ignore_errors=True)

    def _login(self, username, password):
        cache.clear()
        self.c.credentials()
        r = self.c.post("/api/auth/login/", {"username": username, "password": password}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.c.credentials(HTTP_AUTHORIZATION="Bearer " + r.json()["access"])
        return r.json()

    def _make_semester_docx_template(self):
        doc = Document()
        doc.add_paragraph("{{ college_name }} | {{ subject_code }} | Sem {{ semester }}")
        doc.add_paragraph("Student: {{ student_name }} ({{ roll_no }}) Batch: {{ batch }}")
        doc.add_paragraph("{% for entry in entries %}{{ entry.title }}={{ entry.output }}{% endfor %}")
        buf = io.BytesIO()
        doc.save(buf)
        return SimpleUploadedFile(
            "int_record_tpl.docx", buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    def test_complete_workflow_semesters_1_8_9_10(self):
        # Step 0: Admin uploads official record template to CollegeSettings
        self._login("int_admin", "AdminPassword1!")
        tpl_res = self.c.post(
            "/api/college-settings/template/?type=record",
            {"file": self._make_semester_docx_template()},
            format="multipart",
        )
        self.assertEqual(tpl_res.status_code, 200, tpl_res.content)
        self.assertTrue(tpl_res.json()["has_record_template"])

        # Create a second faculty member owning an unrelated subject for isolation checks
        other_fac = User.objects.create_user(
            "other_fac", email="other_fac@labora.edu", password="FacPassword1!",
            role=User.Role.TEACHER, department=self.dept, status=User.AccountStatus.ACTIVE,
        )
        other_subj = Subject.objects.create(
            code="UNREL1", name="Unrelated Lab", department=self.dept, academic_year="2020-25", semester=2
        )
        other_subj.add_teacher(other_fac)

        for sem in (1, 8, 9, 10):
            self._login("int_admin", "AdminPassword1!")
            ay = f"2026-S{sem}"

            # 1-2. Admin creates academic batch with selected semester
            b_res = self.c.post(
                "/api/batches/",
                {"department": self.dept.id, "name": ay, "semester": sem},
                format="json",
            )
            self.assertEqual(b_res.status_code, 201, b_res.content)
            batch_id = b_res.json()["id"]
            self.assertEqual(b_res.json()["semester"], sem)

            # 3. Admin creates subject in matching semester
            s_res = self.c.post(
                "/api/subjects/",
                {
                    "code": f"IMCA{sem}01",
                    "name": f"Lab Semester {sem}",
                    "department": self.dept.id,
                    "academic_year": ay,
                    "semester": sem,
                },
                format="json",
            )
            self.assertEqual(s_res.status_code, 201, s_res.content)
            subj_id = s_res.json()["id"]
            self.assertEqual(s_res.json()["semester"], sem)

            # 4. Admin creates faculty account and assigns to subject
            f_res = self.c.post(
                "/api/users/",
                {
                    "full_name": f"Prof Sem{sem}",
                    "email": f"fac_sem{sem}@labora.edu",
                    "username": f"fac_sem{sem}",
                    "role": "teacher",
                    "department": self.dept.id,
                    "password": "FacPassword1!",
                },
                format="json",
            )
            self.assertEqual(f_res.status_code, 201, f_res.content)
            fac_id = f_res.json()["id"]
            asg_res = self.c.post(
                f"/api/subjects/{subj_id}/faculty/",
                {"action": "add", "faculty_id": fac_id},
                format="json",
            )
            self.assertEqual(asg_res.status_code, 200, asg_res.content)

            # 5-6. Admin creates student account in batch and enrolls batch into subject
            st_res = self.c.post(
                "/api/users/",
                {
                    "full_name": f"Student Sem{sem}",
                    "roll_no": f"R{sem}01",
                    "email": f"stu_sem{sem}@labora.edu",
                    "username": f"stu_sem{sem}",
                    "role": "student",
                    "batch_id": batch_id,
                    "password": "StuPassword1!",
                },
                format="json",
            )
            self.assertEqual(st_res.status_code, 201, st_res.content)
            self.assertEqual(st_res.json()["batch_semester"], sem)

            eb_res = self.c.post(f"/api/subjects/{subj_id}/enroll-batch/", {"batch_id": batch_id}, format="json")
            self.assertEqual(eb_res.status_code, 200, eb_res.content)
            self.assertEqual(eb_res.json()["enrolled"], 1)

            # 7-8. Faculty logs in and sees ONLY their assigned subject with exact semester
            self._login(f"fac_sem{sem}", "FacPassword1!")
            rooms = self.c.get("/api/classrooms/").json()
            self.assertEqual(len(rooms), 1)
            self.assertEqual(rooms[0]["id"], subj_id)
            self.assertEqual(rooms[0]["semester"], sem)

            # 9. Faculty creates practical
            p_res = self.c.post(
                "/api/practicals/",
                {
                    "subject": subj_id,
                    "experiment_no": 1,
                    "title": f"Sem {sem} Echo Lab",
                    "aim": "Read and echo number",
                    "language": "python",
                    "is_published": True,
                },
                format="json",
            )
            self.assertEqual(p_res.status_code, 201, p_res.content)
            prac_id = p_res.json()["id"]

            # 10-12. Student logs in, sees only assigned subject & practical, runs & submits code
            self._login(f"stu_sem{sem}", "StuPassword1!")
            stu_rooms = self.c.get("/api/classrooms/").json()
            self.assertEqual([r["id"] for r in stu_rooms], [subj_id])
            self.assertEqual(stu_rooms[0]["semester"], sem)

            pracs = self.c.get(f"/api/practicals/?subject={subj_id}").json()
            self.assertEqual([p["id"] for p in pracs], [prac_id])

            run_res = self.c.post(
                f"/api/workspace/{prac_id}/run/",
                {"code": "x = input()\nprint('OUT-' + x)", "stdin": f"{sem}99"},
                format="json",
            )
            self.assertEqual(run_res.status_code, 200, run_res.content)
            exec_id = run_res.json()["id"]
            self.assertIn(f"OUT-{sem}99", run_res.json()["stdout"])

            sub_res = self.c.post(
                f"/api/workspace/{prac_id}/submit/",
                {"code": "x = input()\nprint('OUT-' + x)", "execution_id": exec_id},
                format="json",
            )
            self.assertEqual(sub_res.status_code, 200, sub_res.content)
            sub_id = sub_res.json()["submission"]["id"]

            # 13-14. Faculty reviews submission -> requests correction -> student resubmits -> approves
            self._login(f"fac_sem{sem}", "FacPassword1!")
            cor_res = self.c.post(
                f"/api/submissions/{sub_id}/request-correction/",
                {"note": "Add docstring"},
                format="json",
            )
            self.assertEqual(cor_res.status_code, 200, cor_res.content)
            self.assertEqual(cor_res.json()["status"], "correction")

            self._login(f"stu_sem{sem}", "StuPassword1!")
            revised_code = "# verified\nx = input()\nprint('OUT-' + x)"
            run2_res = self.c.post(
                f"/api/workspace/{prac_id}/run/",
                {"code": revised_code, "stdin": f"{sem}99"},
                format="json",
            )
            self.assertEqual(run2_res.status_code, 200, run2_res.content)
            sub2_res = self.c.post(
                f"/api/workspace/{prac_id}/submit/",
                {"code": revised_code, "execution_id": run2_res.json()["id"]},
                format="json",
            )
            self.assertEqual(sub2_res.status_code, 200, sub2_res.content)

            self._login(f"fac_sem{sem}", "FacPassword1!")
            app_res = self.c.post(
                f"/api/submissions/{sub_id}/approve/",
                {"marks_awarded": 10, "result": f"Verified Sem {sem}", "note": f"Approved Sem {sem}"},
                format="json",
            )
            self.assertEqual(app_res.status_code, 200, app_res.content)
            self.assertEqual(app_res.json()["status"], "approved")

            # 15. Student downloads approved PDF and DOCX record generated from Admin template
            self._login(f"stu_sem{sem}", "StuPassword1!")
            pdf_rec = self.c.get(f"/api/records/classroom/{subj_id}/?format=pdf&experiments=1")
            self.assertEqual(pdf_rec.status_code, 200, pdf_rec.content)
            self.assertTrue(pdf_rec.content.startswith(b"%PDF"))

            docx_rec = self.c.get(f"/api/records/classroom/{subj_id}/?format=docx&experiments=1")
            self.assertEqual(docx_rec.status_code, 200, docx_rec.content)
            self.assertTrue(docx_rec.content.startswith(b"PK"))
            with zipfile.ZipFile(io.BytesIO(docx_rec.content)) as zf:
                doc_xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
                self.assertIn(f"Sem {sem}", doc_xml)
                self.assertIn(f"IMCA{sem}01", doc_xml)
                self.assertIn(f"R{sem}01", doc_xml)

    def test_invalid_integer_query_params_return_400(self):
        self._login("int_admin", "AdminPassword1!")
        subj = Subject.objects.create(code="BADQ1", name="Query Test", department=self.dept, semester=5)
        self.assertEqual(self.c.get("/api/practicals/?subject=abc").status_code, 400)
        self.assertEqual(self.c.get("/api/question-sections/?subject=abc").status_code, 400)
        self.assertEqual(self.c.get("/api/questions/?section=abc").status_code, 400)
        self.assertEqual(self.c.get(f"/api/records/subject/{subj.id}/?student=abc").status_code, 400)
        self.assertEqual(self.c.post(f"/api/classrooms/{subj.id}/add-student/", {"student_id": "abc"}, format="json").status_code, 400)
        self.assertEqual(self.c.post(f"/api/classrooms/{subj.id}/remove-student/", {"student_id": "abc"}, format="json").status_code, 400)



