from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.static import serve
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from accounts import views as acc
from labs import views as labs

router = DefaultRouter()
router.register("departments", acc.DepartmentViewSet, basename="department")
router.register("batches", acc.BatchViewSet, basename="batch")
router.register("admin/batches", acc.AdminBatchViewSet, basename="admin-batch")
router.register("subjects", acc.SubjectViewSet, basename="subject")
router.register("users", acc.UserViewSet, basename="user")
router.register("classrooms", labs.ClassroomViewSet, basename="classroom")
router.register("practicals", labs.PracticalViewSet, basename="practical")
router.register("question-sections", labs.QuestionSectionViewSet, basename="question-section")
router.register("questions", labs.SectionQuestionViewSet, basename="section-question")

api = [
    path("auth/login/", acc.login),
    path("auth/refresh/", TokenRefreshView.as_view()),
    path("auth/me/", acc.me),
    path("auth/activate/", acc.activate_account),
    path("auth/resend-activation/", acc.resend_activation),
    path("auth/forgot-password/", acc.forgot_password),
    path("auth/reset-password/", acc.reset_password),
    path("auth/invite-faculty/", acc.invite_faculty),
    path("auth/resend-faculty-invitation/<int:pk>/", acc.resend_faculty_invitation),
    path("auth/resend-student-invitation/<int:pk>/", acc.resend_student_invitation),
    path("client-status/", acc.client_status),
    path("college-settings/", acc.college_settings),
    path("college-settings/template/", acc.college_settings_template),
    path("college-settings/template/save-content/", acc.college_settings_template_save_content),
    path("college-settings/logo/", acc.college_settings_logo),
    path("admin/overview/", labs.admin_overview),
    path("admin/reports/", labs.admin_reports),
    path("admin/activity/", labs.admin_activity),
    path("admin/students/unassigned/", acc.admin_unassigned_students),
    path("admin/users/<int:pk>/detail/", labs.admin_user_detail),
    path("admin/sample-record-template/", labs.sample_record_template),
    path("workspace/<int:practical_id>/", labs.workspace),
    path("workspace/<int:practical_id>/save/", labs.workspace_save),
    path("workspace/<int:practical_id>/run/", labs.workspace_run),
    path("workspace/<int:practical_id>/events/", labs.workspace_events),
    path("workspace/<int:practical_id>/submit/", labs.workspace_submit),
    path("submissions/<int:pk>/", labs.submission_detail),
    path("submissions/<int:pk>/approve/", labs.submission_approve),
    path("submissions/<int:pk>/request-correction/", labs.submission_request_correction),
    path("submissions/<int:pk>/ai-summary/", labs.submission_ai_summary),
    path("records/", labs.record_overview),
    path("records/download/", labs.records_download),
    path("records/classroom/<int:classroom_id>/", labs.record_classroom),
    path("records/classroom/<int:classroom_id>/preview/", labs.record_classroom_preview),
    path("records/subject/<int:subject_id>/", labs.record_subject),
    path("records/submission/<int:pk>/", labs.record_single),
    path("reports/subject/<int:subject_id>/", labs.subject_report),
    path("question-sections/<int:pk>/download/", labs.download_section),
    path("", include(router.urls)),
]

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("api/", include(api)),
    path("activate/", labs.activate_view),
    path("reset-password/", labs.reset_password_view),
    path("forgot-password/", labs.forgot_password_view),
    path("question-portal/", labs.question_portal_view),
    path("", labs.login_portal_view),
    path("portal/admin/", labs.admin_portal_view),
    path("portal/faculty/", labs.faculty_portal_view),
    path("portal/student/", labs.student_portal_view),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

if settings.FRONTEND_DIST and (settings.FRONTEND_DIST / "index.html").exists():
    urlpatterns += [
        re_path(r"^assets/(?P<path>.*)$", serve, {"document_root": settings.FRONTEND_DIST / "assets"}),
    ]
