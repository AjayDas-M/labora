from rest_framework.permissions import SAFE_METHODS, BasePermission


def _is_active_user(user) -> bool:
    return bool(user and user.is_authenticated and user.is_active and getattr(user, "status", "") != "disabled")


class IsAdminRole(BasePermission):
    def has_permission(self, request, view):
        return _is_active_user(request.user) and request.user.is_admin_role


class IsTeacher(BasePermission):
    def has_permission(self, request, view):
        return _is_active_user(request.user) and request.user.is_teacher


class IsTeacherOrAdmin(BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return _is_active_user(u) and (u.is_teacher or u.is_admin_role)


class IsStudent(BasePermission):
    def has_permission(self, request, view):
        return _is_active_user(request.user) and request.user.is_student


class ReadOnlyOrAdmin(BasePermission):
    def has_permission(self, request, view):
        u = request.user
        if not _is_active_user(u):
            return False
        return request.method in SAFE_METHODS or u.is_admin_role
