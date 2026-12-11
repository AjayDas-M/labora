# Phase 1: Merge subject_students and subject_teachers into subject_assignment
# Data-preserving migration: copy existing rows before dropping old through tables.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def copy_subject_assignments(apps, schema_editor):
    Subject = apps.get_model("accounts", "Subject")
    SubjectAssignment = apps.get_model("accounts", "SubjectAssignment")

    # Copy from teachers through table
    teachers_through = Subject.teachers.through
    for row in teachers_through.objects.using(schema_editor.connection.alias).all():
        SubjectAssignment.objects.using(schema_editor.connection.alias).create(
            subject_id=row.subject_id,
            user_id=row.user_id,
            role="teacher",
        )

    # Copy from students through table
    students_through = Subject.students.through
    for row in students_through.objects.using(schema_editor.connection.alias).all():
        SubjectAssignment.objects.using(schema_editor.connection.alias).create(
            subject_id=row.subject_id,
            user_id=row.user_id,
            role="student",
        )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0005_user_activation_token_user_activation_token_expires_and_more"),
    ]

    operations = [
        # Step 1: Create the new SubjectAssignment table
        migrations.CreateModel(
            name="SubjectAssignment",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "role",
                    models.CharField(
                        choices=[("student", "Student"), ("teacher", "Teacher")],
                        max_length=10,
                    ),
                ),
                (
                    "subject",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="assignments",
                        to="accounts.subject",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="subject_assignments",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["subject", "role", "user__username"],
                "unique_together": {("subject", "user", "role")},
            },
        ),
        # Step 2: Copy existing data from old through tables before they are dropped
        migrations.RunPython(copy_subject_assignments, migrations.RunPython.noop),
        # Step 3: Drop old M2M fields (this drops the auto-created through tables)
        migrations.RemoveField(
            model_name="subject",
            name="students",
        ),
        migrations.RemoveField(
            model_name="subject",
            name="teachers",
        ),
    ]
