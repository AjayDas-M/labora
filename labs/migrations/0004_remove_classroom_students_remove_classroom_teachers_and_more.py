# Phase 2: Merge classroom_students and classroom_teachers into classroom_assignment
# Data-preserving migration: copy existing rows before dropping old through tables.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def copy_classroom_assignments(apps, schema_editor):
    Classroom = apps.get_model("labs", "Classroom")
    ClassroomAssignment = apps.get_model("labs", "ClassroomAssignment")

    # Copy from teachers through table
    teachers_through = Classroom.teachers.through
    for row in teachers_through.objects.using(schema_editor.connection.alias).all():
        ClassroomAssignment.objects.using(schema_editor.connection.alias).create(
            classroom_id=row.classroom_id,
            user_id=row.user_id,
            role="teacher",
        )

    # Copy from students through table
    students_through = Classroom.students.through
    for row in students_through.objects.using(schema_editor.connection.alias).all():
        ClassroomAssignment.objects.using(schema_editor.connection.alias).create(
            classroom_id=row.classroom_id,
            user_id=row.user_id,
            role="student",
        )


class Migration(migrations.Migration):

    dependencies = [
        ("labs", "0003_practicaltestcase_alter_practical_options_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # Step 1: Create the new ClassroomAssignment table
        migrations.CreateModel(
            name="ClassroomAssignment",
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
                    "classroom",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="assignments",
                        to="labs.classroom",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="classroom_assignments",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["classroom", "role", "user__username"],
                "unique_together": {("classroom", "user", "role")},
            },
        ),
        # Step 2: Copy existing data from old through tables before they are dropped
        migrations.RunPython(copy_classroom_assignments, migrations.RunPython.noop),
        # Step 3: Drop old M2M fields (this drops the auto-created through tables)
        migrations.RemoveField(
            model_name="classroom",
            name="students",
        ),
        migrations.RemoveField(
            model_name="classroom",
            name="teachers",
        ),
    ]
