import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


def preserve_accounts_data(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    Department = apps.get_model("accounts", "Department")
    CollegeSettings = apps.get_model("accounts", "CollegeSettings")
    SubjectAssignment = apps.get_model("accounts", "SubjectAssignment")
    User = apps.get_model("accounts", "User")
    Batch = apps.get_model("accounts", "Batch")

    # Preserve first uploaded programme template into CollegeSettings if empty
    cs = CollegeSettings.objects.using(db_alias).filter(pk=1).first()
    if cs and not cs.record_template:
        dept_with_tpl = (
            Department.objects.using(db_alias)
            .exclude(record_template="")
            .exclude(record_template__isnull=True)
            .first()
        )
        if dept_with_tpl:
            cs.record_template = dept_with_tpl.record_template
            cs.save(update_fields=["record_template"])

    # Deduplicate (subject_id, user_id) before dropping role & tightening unique_together
    seen = set()
    to_delete = []
    for row in SubjectAssignment.objects.using(db_alias).order_by("id"):
        key = (row.subject_id, row.user_id)
        if key in seen:
            to_delete.append(row.id)
        else:
            seen.add(key)
    if to_delete:
        SubjectAssignment.objects.using(db_alias).filter(id__in=to_delete).delete()

    # Link students with semester & department to matching Batch if batch is unset
    for u in User.objects.using(db_alias).filter(batch__isnull=True, department__isnull=False, semester__isnull=False):
        b = Batch.objects.using(db_alias).filter(department_id=u.department_id, semester=u.semester).first()
        if b:
            u.batch_id = b.id
            u.save(update_fields=["batch"])


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0007_alter_user_batch"),
    ]

    operations = [
        migrations.AddField(
            model_name="department",
            name="created_at",
            field=models.DateTimeField(auto_now_add=True, default=django.utils.timezone.now),
            preserve_default=False,
        ),
        migrations.RunPython(preserve_accounts_data, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="department",
            name="record_template",
        ),
        migrations.RemoveField(
            model_name="department",
            name="template_uploaded_at",
        ),
        migrations.RenameField(
            model_name="collegesettings",
            old_name="students_secure_browser_only",
            new_name="secure_browser_enabled",
        ),
        migrations.RenameModel(
            old_name="SubjectAssignment",
            new_name="SubjectMembership",
        ),
        migrations.AlterModelTable(
            name="subjectmembership",
            table="accounts_subject_membership",
        ),
        migrations.AlterModelOptions(
            name="subjectmembership",
            options={"ordering": ["subject", "user__username"]},
        ),
        migrations.AlterUniqueTogether(
            name="subjectmembership",
            unique_together={("subject", "user")},
        ),
        migrations.RemoveField(
            model_name="subjectmembership",
            name="role",
        ),
        migrations.AlterField(
            model_name="subjectmembership",
            name="subject",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="memberships",
                to="accounts.subject",
            ),
        ),
        migrations.AlterField(
            model_name="subjectmembership",
            name="user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="subject_memberships",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RemoveField(
            model_name="subject",
            name="batch_ref",
        ),
        migrations.RemoveField(
            model_name="user",
            name="semester",
        ),
    ]
