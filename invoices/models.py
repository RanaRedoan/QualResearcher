"""Bills (vouchers) a transcriber gives to a client for finished transcripts.

Everything printed on a bill is copied onto it when it is made (client details, rates, the
transcriber's own details), so an old bill never changes if a client or a rate is edited later."""
import math
from decimal import ROUND_HALF_UP, Decimal

from django.db import models


def billed_minutes(duration_seconds):
    """Each recording is rounded up to the next full minute (at least one)."""
    return max(1, math.ceil((duration_seconds or 0) / 60))


def money(value):
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Client(models.Model):
    name = models.CharField(max_length=200)
    organisation = models.CharField(max_length=200, blank=True)
    address = models.TextField(blank=True)
    email = models.CharField(max_length=200, blank=True)
    rate_bn = models.DecimalField("Rate, Bangla transcript (BDT per minute)", max_digits=10, decimal_places=2, default=0)
    rate_bn_en = models.DecimalField("Rate, Bangla + English (BDT per minute)", max_digits=10, decimal_places=2, default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class Invoice(models.Model):
    number = models.CharField(max_length=40, unique=True)
    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.SET_NULL, related_name="invoices")
    client_name = models.CharField(max_length=200)
    client_organisation = models.CharField(max_length=200, blank=True)
    client_address = models.TextField(blank=True)
    client_email = models.CharField(max_length=200, blank=True)
    issue_date = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    rate_bn = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    rate_bn_en = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    provider_name = models.CharField(max_length=200, blank=True)
    provider_tagline = models.CharField(max_length=200, blank=True)
    provider_email = models.CharField(max_length=200, blank=True)
    provider_phone = models.CharField(max_length=60, blank=True)
    payment_details = models.TextField(blank=True)
    paid = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-issue_date", "-id")

    def __str__(self):
        return self.number

    @property
    def total_minutes(self):
        return sum(i.minutes for i in self.items.all())

    def recalculate(self):
        self.subtotal = money(sum((i.amount for i in self.items.all()), Decimal(0)))
        self.total = money(max(Decimal(0), self.subtotal - (self.discount or 0)))


class InvoiceItem(models.Model):
    class Service(models.TextChoices):
        BANGLA = "bn", "Bangla"
        BANGLA_ENGLISH = "bn_en", "Bangla + English"

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    job = models.ForeignKey("transcription.Job", null=True, blank=True, on_delete=models.SET_NULL, related_name="invoice_items")
    position = models.PositiveIntegerField(default=0)
    title = models.CharField(max_length=200)
    filename = models.CharField(max_length=255, blank=True)
    service = models.CharField(max_length=6, choices=Service.choices, default=Service.BANGLA)
    duration_seconds = models.FloatField(default=0)
    minutes = models.PositiveIntegerField(default=1)
    rate = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        ordering = ("position", "id")

    @property
    def duration_display(self):
        s = int(round(self.duration_seconds))
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"
