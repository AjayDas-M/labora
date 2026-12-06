import io
import os
import shutil
import time

import xlsxwriter
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from docx import Document
from pypdf import PdfReader
from rest_framework.test import APIClient

from accounts.models import CollegeSettings, Department, User
from labs.models import Classroom, Practical, Submission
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
        cs.students_secure_browser_only = True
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

        # Also test JavaScript execution via Node in a classroom practical
        room = Classroom.objects.filter(students__username="student1").first()
        js_prac = Practical.objects.create(
            classroom=room, experiment_no=99, title="JS Sum", aim="Sum", question="Sum", language="javascript", is_published=True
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
        self.admin = User.objects.create_user("admin", email="admin@labora.edu", password="admin123", role="admin", is_staff=True, is_superuser=True)
        self.faculty = User.objects.create_user("faculty", email="faculty@labora.edu", password="faculty123", role="teacher", first_name="Dr. Meera", last_name="Krishnan", designation="Associate Professor", department=self.dept)
        self.stu1 = User.objects.create_user("devika", email="devika@labora.edu", password="student123", role="student", first_name="Devika", last_name="Nair", roll_no="MCA24017", batch="2025-27", department=self.dept)
        self.stu2 = User.objects.create_user("rohan", email="rohan@labora.edu", password="student123", role="student", first_name="Rohan", last_name="Pillai", roll_no="MCA24018", batch="2025-27", department=self.dept)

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

        # 10. Admin uploads programme DOCX template & checks overview + user detail
        self.login("admin", "admin123")
        ov = self.c.get("/api/admin/overview/")
        self.assertEqual(ov.status_code, 200)
        self.assertGreaterEqual(ov.json()["kpis"]["total_classrooms"], 1)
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
        # Another teacher cannot edit or view faculty's classroom
        other_fac = User.objects.create_user("fac2", password="pw12345", role="teacher")
        room = Classroom.objects.create(
            name="Faculty 1 Room", course_code="MCA401", subject_name="OS Lab",
            programme=self.dept, programme_code="MCA", batch="Batch A",
            join_code="XYZ123", created_by=self.faculty,
        )
        room.teachers.add(self.faculty)

        self.login("fac2", "pw12345")
        self.assertEqual(len(self.c.get("/api/classrooms/").json()), 0)
        self.assertEqual(self.c.patch(f"/api/classrooms/{room.id}/", {"name": "Hacked"}, format="json").status_code, 404)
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
        sub = self.c.post("/api/subjects/", {"code": "MCA201", "name": "DS Lab", "batch_ref": bid, "semester": 1}, format="json")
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

