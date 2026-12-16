"""Customers: list with search and a simple create/edit form.

Everyone logged in may look (the accountant read-only); creating and editing needs
``manage_customers``. Phones are never logged.
"""

import re
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from apps.core.permissions import Capability, capability_required, has_capability

from .forms import CustomerForm
from .models import Customer

PAGE_SIZE = 50


@require_GET
@login_required
def customer_list(request):
    query = request.GET.get("q", "").strip()[:100]
    qs = Customer.objects.all()
    if query:
        cond = Q(full_name__icontains=query) | Q(email__icontains=query)
        digits = re.sub(r"\D", "", query)
        if len(digits) >= 3:
            cond |= Q(phone__contains=digits)
        qs = qs.filter(cond)
    page = Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(
        request,
        "orders/customer_list.html",
        {
            "page": page,
            "q": query,
            "qs_without_page": urlencode({"q": query}) if query else "",
            "can_edit": has_capability(request.user, Capability.MANAGE_CUSTOMERS),
        },
    )


@require_http_methods(["GET", "POST"])
@capability_required(Capability.MANAGE_CUSTOMERS)
def customer_edit(request, pk=None):
    customer = get_object_or_404(Customer, pk=pk) if pk is not None else None
    form = CustomerForm(request.POST or None, instance=customer)
    if request.method == "POST" and form.is_valid():
        customer = form.save()
        messages.success(request, "Клієнта збережено.")
        return redirect("orders:customer_edit", pk=customer.pk)
    return render(request, "orders/customer_form.html", {"form": form, "customer": customer})
