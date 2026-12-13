from django.db import connection, IntegrityError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from .models import Batch, Department, Subject, SubjectMembership, User


class AccountsStage1ModelTests(TestCase):
    def test_student_batch_is_foreign_key(self):
        department = Department.objects.create(name="Computer Applications", code="MCA")
        batch = Batch.objects.create(name="2025-27", department=department, semester=1)
        user = User.objects.create_user(
            username="student1",
            password="student123",
            role=User.Role.STUDENT,
            department=department,
            batch=batch,
            roll_no="MCA001",
        )

        self.assertEqual(user.batch, batch)
        self.assertFalse(hasattr(User, "semester"))

    def test_subject_membership_is_unique(self):
        department = Department.objects.create(name="Computer Applications", code="MCA")
        subject = Subject.objects.create(
            name="Programming",
            code="CS101",
            semester=1,
            department=department,
        )
        student = User.objects.create_user(
            username="student2",
            password="student123",
            role=User.Role.STUDENT,
            department=department,
            roll_no="MCA002",
        )

        SubjectMembership.objects.create(subject=subject, user=student)
        with self.assertRaises(IntegrityError):
            SubjectMembership.objects.create(subject=subject, user=student)


class AccountsStage1MigrationTests(TransactionTestCase):
    migrate_from = ("accounts", "0003_batch")
    migrate_to = ("accounts", "0004_stage1_subject_membership")

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps

        Department = old_apps.get_model("accounts", "Department")
        Batch = old_apps.get_model("accounts", "Batch")
        User = old_apps.get_model("accounts", "User")
        Subject = old_apps.get_model("accounts", "Subject")

        department = Department.objects.create(name="Computer Applications", code="MCA")
        Batch.objects.create(name="2025-27", department=department, semester=1)
        teacher = User.objects.create(
            username="teacher",
            role="teacher",
            department=department,
        )
        student = User.objects.create(
            username="student",
            role="student",
            department=department,
            roll_no="MCA001",
            batch="2025-27",
            semester=1,
        )
        subject = Subject.objects.create(
            name="Programming",
            code="CS101",
            semester=1,
            department=department,
        )
        subject.teachers.add(teacher)
        subject.students.add(student)

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])
        self.apps = executor.loader.project_state([self.migrate_to]).apps

    def test_existing_batch_and_memberships_are_migrated(self):
        User = self.apps.get_model("accounts", "User")
        Batch = self.apps.get_model("accounts", "Batch")
        SubjectMembership = self.apps.get_model("accounts", "SubjectMembership")

        student = User.objects.get(username="student")
        batch = Batch.objects.get(name="2025-27")
        self.assertEqual(student.batch_id, batch.pk)

        memberships = SubjectMembership.objects.count()
        self.assertEqual(memberships, 2)
        self.assertEqual(
            SubjectMembership.objects.values("subject_id", "user_id").distinct().count(),
            2,
        )
