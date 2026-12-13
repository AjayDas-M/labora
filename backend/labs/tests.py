import time
import os

from django.core.management import call_command
from django.db import IntegrityError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import CollegeSettings, Department, Subject, SubjectMembership, User
from labs.models import (
    Execution,
    Practical,
    PracticalTestCase,
    Submission,
)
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


class LabsStage2ModelTests(TestCase):
    def setUp(self):
        department = Department.objects.create(name="Computer Applications", code="MCA")
        subject = Subject.objects.create(
            name="Programming",
            code="CS101",
            semester=1,
            department=department,
        )
        student = User.objects.create_user(
            username="stage2_student",
            password="student123",
            role=User.Role.STUDENT,
            department=department,
            roll_no="MCA900",
        )
        teacher = User.objects.create_user(
            username="stage2_teacher",
            password="teacher123",
            role=User.Role.TEACHER,
            department=department,
        )
        SubjectMembership.objects.create(subject=subject, user=student)
        SubjectMembership.objects.create(subject=subject, user=teacher)
        self.practical = Practical.objects.create(
            subject=subject,
            experiment_no=1,
            title="Stage 2 Test",
            aim="Test",
            question="Test",
            language="python",
        )
        self.student = student

    def test_practical_test_case_unique_constraint(self):
        PracticalTestCase.objects.create(
            practical=self.practical,
            test_case_no=1,
            input_data="7",
            expected_output="Prime",
        )
        with self.assertRaises(IntegrityError):
            PracticalTestCase.objects.create(
                practical=self.practical,
                test_case_no=1,
                input_data="11",
                expected_output="Prime",
            )

    def test_execution_can_reference_test_case_and_submission(self):
        test_case = PracticalTestCase.objects.create(
            practical=self.practical,
            test_case_no=1,
            input_data="7",
            expected_output="Prime",
        )
        submission = Submission.objects.create(
            practical=self.practical,
            student=self.student,
        )
        execution = Execution.objects.create(
            submission=submission,
            test_case=test_case,
            code="print('Prime')",
            status="Accepted",
        )
        self.assertEqual(execution.submission, submission)
        self.assertEqual(execution.test_case, test_case)

    def test_submission_record_execution_must_belong_to_submission(self):
        submission = Submission.objects.create(
            practical=self.practical,
            student=self.student,
        )
        other_student = User.objects.create_user(
            username="stage2_other",
            password="student123",
            role=User.Role.STUDENT,
            roll_no="MCA901",
        )
        other_submission = Submission.objects.create(
            practical=self.practical,
            student=other_student,
        )
        execution = Execution.objects.create(
            submission=other_submission,
            code="print('other')",
            status="Accepted",
        )
        submission.record_execution = execution
        try:
            submission.full_clean()
        except Exception:
            pass
        else:
            self.fail("record_execution accepted an execution from another submission")


@override_settings(CODE_EXECUTOR="local", SECURE_BROWSER_KEY=KEY)
class LaboraFlowTests(TestCase):
    def setUp(self):
        call_command("seed_demo", stdout=open(os.devnull, "w"))
        Submission.objects.filter(student__username="student1").delete()
        self.c = APIClient()
        self.py = Practical.objects.get(language="python", experiment_no=1)
        self.cprog = Practical.objects.get(language="c", experiment_no=1)
        self.java = Practical.objects.get(language="java", experiment_no=1)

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
        # wrong signature / stale timestamp rejected
        bad = self.signed("GET", path)
        bad["HTTP_X_LABORA_SIGNATURE"] = "0" * 64
        self.assertEqual(self.c.get(path, **bad).status_code, 403)

    def test_student_login_gate(self):
        cs = CollegeSettings.load()
        cs.students_secure_browser_only = True
        cs.save()
        r = self.c.post("/api/auth/login/", {"username": "student1", "password": "student123"}, format="json")
        self.assertEqual(r.status_code, 403)
        r = self.c.post("/api/auth/login/", {"username": "student1", "password": "student123"}, format="json",
                        **self.signed("POST", "/api/auth/login/"))
        self.assertEqual(r.status_code, 200)
        # teachers are not gated
        r = self.c.post("/api/auth/login/", {"username": "teacher", "password": "teacher123"}, format="json")
        self.assertEqual(r.status_code, 200)

    def test_record_overview_uses_subject_memberships(self):
        self.login("student1", "student123")
        r = self.c.get("/api/records/")
        self.assertEqual(r.status_code, 200, r.content)
        subjects = r.json()
        self.assertEqual(len(subjects), 3)
        self.assertEqual(
            {item["subject"]["code"] for item in subjects},
            {"MCA101", "MCA102", "MCA103"},
        )

    def test_run_all_languages(self):
        self.login("student1", "student123")
        for p, code, stdin, expect in [(self.py, PY_PRIME, "7\n", "Prime"),
                                       (self.cprog, C_SUM, "3\n1 2 3\n", "Sum = 6"),
                                       (self.java, JAVA_FACT, "5\n", "120")]:
            r = self.c.post(f"/api/workspace/{p.id}/run/", {"code": code, "stdin": stdin}, format="json")
            self.assertEqual(r.status_code, 200, r.content)
            self.assertEqual(r.json()["status"], "Accepted", r.json())
            self.assertIn(expect, r.json()["stdout"])

    def test_compile_error_reported(self):
        self.login("student1", "student123")
        r = self.c.post(f"/api/workspace/{self.cprog.id}/run/", {"code": "int main( {", "stdin": ""}, format="json")
        self.assertEqual(r.json()["status"], "Compilation Error")

    def test_full_flow_submit_approve_record(self):
        self.login("student1", "student123")
        base = f"/api/workspace/{self.py.id}/"
        self.c.get(base)
        # must run before submit
        r = self.c.post(base + "submit/", {"code": PY_PRIME}, format="json")
        self.assertEqual(r.status_code, 400)
        self.c.post(base + "run/", {"code": PY_PRIME, "stdin": "7\n"}, format="json")
        self.c.post(base + "events/", {"events": [
            {"kind": "insert", "chars": 300, "t": int(time.time() * 1000)},
            {"kind": "paste_blocked", "chars": 50},
            {"kind": "run"},  # not allowed from the client - ignored
        ]}, format="json")
        r = self.c.post(base + "submit/", {"code": PY_PRIME}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        # locked after submit
        self.assertEqual(self.c.post(base + "save/", {"code": "x"}, format="json").status_code, 403)

        sub = Submission.objects.get(practical=self.py, student__username="student1")
        # another student cannot see it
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
        r = self.c.post("/api/practicals/", {"subject": self.py.subject_id, "experiment_no": 9, "title": "x",
                                             "aim": "x", "question": "x", "language": "c"}, format="json")
        self.assertEqual(r.status_code, 403)
        r = self.c.get(f"/api/practicals/{self.py.id}/")
        self.assertNotIn("question", r.json())

    def test_unenrolled_student_blocked(self):
        User.objects.create_user("outsider", password="pw12345", role="student")
        self.login("outsider", "pw12345")
        self.assertEqual(self.c.get(f"/api/workspace/{self.py.id}/").status_code, 403)

    def test_question_portal_renders_without_approval_controls(self):
        response = self.c.get("/question-portal/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Create New Section")
        self.assertContains(response, "Download section questions")
        for obsolete_reference in (
            "approveSection",
            "approveQuestion",
            "rejectSection",
            "rejectQuestion",
            "rejection_reason",
            "status_label",
            "/approve/",
            "/reject/",
            "/reset/",
        ):
            self.assertNotContains(response, obsolete_reference)

    def test_teacher_can_manage_question_sections_and_questions(self):
        self.login("teacher", "teacher123")
        section_url = "/api/question-sections/"
        question_url = "/api/questions/"

        response = self.c.post(section_url, {
            "subject": self.py.subject_id,
            "section_number": 99,
            "title": "CRUD Verification",
            "description": "Portal CRUD test",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        section_id = response.json()["id"]

        response = self.c.get(f"{section_url}?subject={self.py.subject_id}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(any(section["id"] == section_id for section in response.json()))

        response = self.c.patch(f"{section_url}{section_id}/", {
            "title": "Updated CRUD Verification",
        }, format="json")
        self.assertEqual(response.status_code, 200, response.content)

        response = self.c.post(question_url, {
            "section": section_id,
            "question_no": 1,
            "text": "Question CRUD verification",
            "marks": 5,
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        question_id = response.json()["id"]

        response = self.c.get(f"{question_url}?section={section_id}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(any(question["id"] == question_id for question in response.json()))

        response = self.c.patch(f"{question_url}{question_id}/", {
            "text": "Updated question CRUD verification",
        }, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["text"], "Updated question CRUD verification")

        self.assertEqual(self.c.delete(f"{question_url}{question_id}/").status_code, 204)
        self.assertEqual(self.c.delete(f"{section_url}{section_id}/").status_code, 204)
