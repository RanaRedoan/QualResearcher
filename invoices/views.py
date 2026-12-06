"""Billing: clients with their own rates, bills made from finished transcripts, PDF vouchers."""
import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from transcription.models import Job

from .models import Client, Invoice, InvoiceItem, billed_minutes, money


class ClientForm(forms.ModelForm):
    class Meta:
        model = Client
        fields = ["name", "organisation", "address", "email", "rate_bn", "rate_bn_en"]
        labels = {"name": "Client name", "organisation": "Organisation", "email": "Email",
                  "rate_bn": "Rate: Bangla transcript (BDT per minute)",
                  "rate_bn_en": "Rate: Bangla + English (BDT per minute)"}
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}


def _provider():
    if settings.DESKTOP:
        from desktop import store

        return store.provider()
    user_name = ""
    return {"name": user_name, "tagline": "Transcription and translation of research interviews", "email": "",
            "phone": "", "payment_details": "", "prefix": "QR"}


def next_number(prefix, year):
    base = f"{prefix}-{year}-"
    used = [int(m.group(1)) for n in Invoice.objects.filter(number__startswith=base).values_list("number", flat=True)
            if (m := re.match(re.escape(base) + r"(\d+)$", n))]
    return f"{base}{(max(used) if used else 0) + 1:04d}"


def _decimal(value, default="0"):
    try:
        d = Decimal(str(value or default).replace(",", "").strip())
        return d if d >= 0 else Decimal(default)
    except (InvalidOperation, ValueError):
        return Decimal(default)


# ---------------------------------------------------------------- overview
@login_required
def home(request):
    return render(request, "invoices/home.html", {
        "invoices": Invoice.objects.prefetch_related("items")[:200],
        "clients": Client.objects.all(),
        "unpaid_total": sum((i.total for i in Invoice.objects.filter(paid=False)), Decimal(0)),
    })


# ---------------------------------------------------------------- clients
@login_required
def client_edit(request, pk=None):
    client = get_object_or_404(Client, pk=pk) if pk else None
    form = ClientForm(request.POST or None, instance=client)
    if request.method == "POST" and form.is_valid():
        client = form.save()
        messages.success(request, f"Saved {client.name}.")
        nxt = request.POST.get("next", "")
        return redirect(f"{nxt}?client={client.pk}" if nxt == "/bills/new/" else "bills")
    return render(request, "invoices/client_form.html", {"form": form, "client": client,
                                                          "next": request.GET.get("next", "")})


@login_required
@require_POST
def client_delete(request, pk):
    client = get_object_or_404(Client, pk=pk)
    name = client.name
    client.delete()  # bills keep their own copy of the client's details
    messages.success(request, f"Removed {name}. Bills already made for them are kept.")
    return redirect("bills")


# ---------------------------------------------------------------- new bill
@login_required
def bill_new(request):
    clients = list(Client.objects.all())
    jobs = list(request.user.jobs.filter(status=Job.Status.DONE).order_by("-created_at")
                .prefetch_related("invoice_items__invoice"))
    for job in jobs:
        job.bill_service = "bn_en" if job.has_english else "bn"
        job.bill_minutes = billed_minutes(job.duration_seconds)
        job.billed_in = sorted({i.invoice.number for i in job.invoice_items.all()})
    today = timezone.localdate()
    error = None
    if request.method == "POST":
        client = Client.objects.filter(pk=request.POST.get("client") or 0).first()
        picked = [j for j in jobs if str(j.pk) in request.POST.getlist("jobs")]
        if not client:
            error = "Choose the client first (or add one)."
        elif not picked:
            error = "Tick at least one transcript to put on the bill."
        else:
            try:
                issue = dt.date.fromisoformat(request.POST.get("issue_date") or str(today))
            except ValueError:
                issue = today
            try:
                due = dt.date.fromisoformat(request.POST["due_date"]) if request.POST.get("due_date") else None
            except ValueError:
                due = None
            rate_bn = _decimal(request.POST.get("rate_bn"), client.rate_bn)
            rate_bn_en = _decimal(request.POST.get("rate_bn_en"), client.rate_bn_en)
            p = _provider()
            with transaction.atomic():
                invoice = Invoice.objects.create(
                    number=next_number(p["prefix"], issue.year), client=client,
                    client_name=client.name, client_organisation=client.organisation,
                    client_address=client.address, client_email=client.email,
                    issue_date=issue, due_date=due, rate_bn=rate_bn, rate_bn_en=rate_bn_en,
                    discount=money(_decimal(request.POST.get("discount"))),
                    provider_name=p["name"], provider_tagline=p["tagline"], provider_email=p["email"],
                    provider_phone=p["phone"], payment_details=p["payment_details"],
                )
                for pos, job in enumerate(sorted(picked, key=lambda j: j.created_at)):
                    rate = rate_bn_en if job.bill_service == "bn_en" else rate_bn
                    InvoiceItem.objects.create(
                        invoice=invoice, job=job, position=pos, title=job.title[:200],
                        filename=job.original_filename[:255], service=job.bill_service,
                        duration_seconds=job.duration_seconds, minutes=job.bill_minutes, rate=rate,
                        amount=money(rate * job.bill_minutes))
                invoice.recalculate()
                invoice.save(update_fields=["subtotal", "total"])
            messages.success(request, f"Bill {invoice.number} is ready. Save it as PDF to send it.")
            return redirect("bill_detail", pk=invoice.pk)
    selected_client = request.POST.get("client") or request.GET.get("client") or (clients[0].pk if len(clients) == 1 else "")
    return render(request, "invoices/new.html", {
        "clients": clients, "jobs": jobs, "error": error, "today": today,
        "due_default": today + dt.timedelta(days=14), "selected_client": str(selected_client),
        "picked": request.POST.getlist("jobs"), "provider": _provider(),
    })


# ---------------------------------------------------------------- one bill
@login_required
def bill_detail(request, pk):
    invoice = get_object_or_404(Invoice.objects.prefetch_related("items"), pk=pk)
    from .words import taka_in_words

    return render(request, "invoices/detail.html", {"invoice": invoice, "in_words": taka_in_words(invoice.total),
                                                    "pdf_name": _pdf_name(invoice)})


def _pdf_name(invoice):
    client = re.sub(r"[^\w\- ]+", "", invoice.client_name, flags=re.UNICODE).strip().replace(" ", "-")[:40]
    return f"{invoice.number}{'-' + client if client else ''}.pdf"


@login_required
def bill_pdf(request, pk):
    """GET: download the PDF. POST (desktop app): save it where the user chose, then open it."""
    from .pdf import build_pdf

    invoice = get_object_or_404(Invoice.objects.prefetch_related("items"), pk=pk)
    data = build_pdf(invoice)
    if request.method != "POST" or not settings.DESKTOP:
        response = HttpResponse(data, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{_pdf_name(invoice)}"'
        return response
    from desktop import store
    from desktop.views import _open, _unique

    chosen = request.POST.get("target_path", "").strip()
    try:
        if chosen:
            target = Path(chosen)
            if not target.is_absolute() or target.suffix.lower() != ".pdf" or not target.parent.is_dir():
                messages.error(request, "That place can't be used. Choose a folder that exists and a name ending in .pdf.")
                return redirect("bill_detail", pk=pk)
            if target.parent != store.export_dir():
                store.save(export_dir=str(target.parent))
        else:
            folder = store.export_dir()
            folder.mkdir(parents=True, exist_ok=True)
            target = _unique(folder / _pdf_name(invoice))
        target.write_bytes(data)
    except OSError as exc:
        messages.error(request, f"Could not save the PDF: {exc}. Is it open in another program?")
        return redirect("bill_detail", pk=pk)
    request.session["last_bill_pdf"] = {"pk": invoice.pk, "path": str(target), "name": target.name,
                                        "folder": str(target.parent)}
    _open(target)
    return redirect("bill_detail", pk=pk)


@login_required
@require_POST
def bill_paid(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    invoice.paid = request.POST.get("paid") == "1"
    invoice.paid_at = timezone.now() if invoice.paid else None
    invoice.save(update_fields=["paid", "paid_at"])
    messages.success(request, f"{invoice.number} marked as {'paid' if invoice.paid else 'not paid'}.")
    return redirect("bill_detail", pk=pk)


@login_required
@require_POST
def bill_delete(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    number = invoice.number
    invoice.delete()
    messages.success(request, f"Deleted bill {number}. Its transcripts can be billed again.")
    return redirect("bills")
