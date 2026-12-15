import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


def preserve_labs_data(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    Department = apps.get_model("accounts", "Department")
    Subject = apps.get_model("accounts", "Subject")
    SubjectMembership = apps.get_model("accounts", "SubjectMembership")
    Classroom = apps.get_model("labs", "Classroom")
    ClassroomAssignment = apps.get_model("labs", "ClassroomAssignment")
    Practical = apps.get_model("labs", "Practical")
    PracticalTestCase = apps.get_model("labs", "PracticalTestCase")
    ActivityEvent = apps.get_model("labs", "ActivityEvent")

    # 1. Migrate Classroom + ClassroomAssignment -> Subject + SubjectMembership
    room_subject_map = {}
    fallback_dept = Department.objects.using(db_alias).first()
    for room in Classroom.objects.using(db_alias).all():
        subj = room.subject
        if subj is None:
            dept = room.programme or fallback_dept
            if dept is None:
                dept = Department.objects.using(db_alias).create(code="GEN", name="General")
            year = (room.batch or "")[:20]
            subj = Subject.objects.using(db_alias).filter(code__iexact=room.course_code, academic_year=year).first()
            if subj is None:
                subj = Subject.objects.using(db_alias).create(
                    code=room.course_code[:30],
                    name=(room.subject_name or room.name)[:150],
                    semester=1,
                    academic_year=year,
                    department_id=dept.id,
                )
        room_subject_map[room.id] = subj.id
        for ca in ClassroomAssignment.objects.using(db_alias).filter(classroom_id=room.id):
            SubjectMembership.objects.using(db_alias).get_or_create(
                subject_id=subj.id,
                user_id=ca.user_id,
            )

    # 2. Ensure every Practical has subject_id, preserve aim -> question, resolve duplicate (subject, experiment_no)
    used_exp_by_subject = {}
    for p in Practical.objects.using(db_alias).order_by("id"):
        if p.subject_id is None and p.classroom_id in room_subject_map:
            p.subject_id = room_subject_map[p.classroom_id]
        if not (p.question or "").strip() and (p.aim or "").strip():
            p.question = p.aim
        used = used_exp_by_subject.setdefault(p.subject_id, set())
        if p.experiment_no in used:
            nxt = max(used) + 1
            p.experiment_no = nxt
        used.add(p.experiment_no)
        p.save(update_fields=["subject_id", "question", "experiment_no"])

    # 3. Ensure unique (practical_id, order) before renaming order -> test_case_no
    used_tc_by_prac = {}
    for tc in PracticalTestCase.objects.using(db_alias).order_by("practical_id", "order", "id"):
        used = used_tc_by_prac.setdefault(tc.practical_id, set())
        if tc.order in used or tc.order < 1:
            tc.order = (max(used) + 1) if used else 1
            tc.save(update_fields=["order"])
        used.add(tc.order)

    # 4. Preserve ActivityEvent blocked/origin/session_id inside detail JSON
    for ev in ActivityEvent.objects.using(db_alias).all():
        detail = dict(ev.detail) if isinstance(ev.detail, dict) else {}
        changed = False
        if ev.blocked is not None and "blocked" not in detail:
            detail["blocked"] = ev.blocked
            changed = True
        if ev.origin and "origin" not in detail:
            detail["origin"] = ev.origin
            changed = True
        if ev.session_id and "session_id" not in detail:
            detail["session_id"] = ev.session_id
            changed = True
        if changed:
            ev.detail = detail
            ev.save(update_fields=["detail"])


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0008_align_erd"),
        ("labs", "0004_remove_classroom_students_remove_classroom_teachers_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="execution",
            name="test_case",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="executions",
                to="labs.practicaltestcase",
            ),
        ),
        migrations.AddField(
            model_name="practicaltestcase",
            name="is_active",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="practicaltestcase",
            name="created_at",
            field=models.DateTimeField(auto_now_add=True, default=django.utils.timezone.now),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="practicaltestcase",
            name="updated_at",
            field=models.DateTimeField(auto_now=True),
        ),
        migrations.RunPython(preserve_labs_data, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="practical",
            name="uniq_practical_classroom_exp",
        ),
        migrations.RemoveConstraint(
            model_name="practical",
            name="uniq_practical_subject_exp",
        ),
        migrations.RemoveField(model_name="practical", name="classroom"),
        migrations.RemoveField(model_name="practical", name="aim"),
        migrations.RemoveField(model_name="practical", name="constraints"),
        migrations.RemoveField(model_name="practical", name="expected_structure"),
        migrations.RemoveField(model_name="practical", name="sample_output"),
        migrations.RemoveField(model_name="practical", name="extra_instructions"),
        migrations.RemoveField(model_name="practical", name="time_limit"),
        migrations.RemoveField(model_name="practical", name="memory_limit"),
        migrations.RemoveField(model_name="practical", name="comparison_mode"),
        migrations.RemoveField(model_name="practical", name="submission_instructions"),
        migrations.RemoveField(model_name="practical", name="submission_type"),
        migrations.RemoveField(model_name="practical", name="max_marks"),
        migrations.RemoveField(model_name="practical", name="evaluation_criteria"),
        migrations.RemoveField(model_name="practical", name="required_details"),
        migrations.AlterField(
            model_name="practical",
            name="subject",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="practicals",
                to="accounts.subject",
            ),
        ),
        migrations.AlterField(
            model_name="practical",
            name="created_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="created_practicals",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterUniqueTogether(
            name="practical",
            unique_together={("subject", "experiment_no")},
        ),
        migrations.RenameField(
            model_name="practicaltestcase",
            old_name="order",
            new_name="test_case_no",
        ),
        migrations.AlterModelOptions(
            name="practicaltestcase",
            options={"ordering": ["test_case_no", "id"]},
        ),
        migrations.AlterUniqueTogether(
            name="practicaltestcase",
            unique_together={("practical", "test_case_no")},
        ),
        migrations.RemoveField(model_name="submission", name="classroom"),
        migrations.RemoveField(model_name="submission", name="practical_title_snapshot"),
        migrations.RemoveField(model_name="submission", name="marks_awarded"),
        migrations.RemoveField(model_name="submission", name="criteria_scores"),
        migrations.RemoveField(model_name="submission", name="test_results"),
        migrations.RemoveField(model_name="codeversion", name="reason"),
        migrations.RemoveField(model_name="activityevent", name="blocked"),
        migrations.RemoveField(model_name="activityevent", name="origin"),
        migrations.RemoveField(model_name="activityevent", name="session_id"),
        migrations.RemoveField(model_name="questionsection", name="status"),
        migrations.RemoveField(model_name="questionsection", name="approved_by"),
        migrations.RemoveField(model_name="questionsection", name="approved_at"),
        migrations.RemoveField(model_name="questionsection", name="rejection_reason"),
        migrations.AlterField(
            model_name="questionsection",
            name="created_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="created_sections",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RemoveField(model_name="sectionquestion", name="marks"),
        migrations.RemoveField(model_name="sectionquestion", name="status"),
        migrations.RemoveField(model_name="sectionquestion", name="approved_by"),
        migrations.RemoveField(model_name="sectionquestion", name="approved_at"),
        migrations.RemoveField(model_name="sectionquestion", name="rejection_reason"),
        migrations.DeleteModel(name="ClassroomAssignment"),
        migrations.DeleteModel(name="Classroom"),
    ]
