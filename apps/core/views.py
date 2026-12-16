from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render
from django.views.generic import ListView

from .audit import AuditSource
from .models import AuditLog
from .permissions import Capability, CapabilityRequiredMixin


@login_required
def dashboard(request):
    return render(request, "core/dashboard.html")


def healthz(request):
    """Liveness/readiness probe: checks the database connection."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        return JsonResponse({"status": "error", "database": "down"}, status=503)
    return JsonResponse({"status": "ok", "database": "ok"})


class AuditLogListView(CapabilityRequiredMixin, ListView):
    """Журнал змін: лише для власника (capability ``view_audit_log``)."""

    required_capability = Capability.VIEW_AUDIT_LOG
    template_name = "audit/list.html"
    context_object_name = "entries"
    paginate_by = 50

    def get_queryset(self):
        qs = AuditLog.objects.select_related("content_type", "user")
        params = self.request.GET
        source = params.get("source", "")
        if source in AuditSource.values:
            qs = qs.filter(source=source)
        user_id = params.get("user", "")
        if user_id.isdigit():
            qs = qs.filter(user_id=int(user_id))
        model = params.get("model", "")
        if model.isdigit():
            qs = qs.filter(content_type_id=int(model))
        query = params.get("q", "").strip()
        if query:
            qs = qs.filter(
                Q(object_repr__icontains=query)
                | Q(field__icontains=query)
                | Q(reason__icontains=query)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        used_types = AuditLog.objects.values_list("content_type", flat=True).distinct()
        context.update(
            sources=AuditSource.choices,
            users=get_user_model().objects.order_by("username"),
            models=ContentType.objects.filter(pk__in=used_types).order_by("model"),
            current=self.request.GET,
        )
        return context
