"""Billing tab: clients with their own rates, bills made from finished transcripts, PDF vouchers."""
import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest
from django.urls import reverse

from desktop import store
from desktop import views as dviews
from desktop.middleware import local_user
from invoices.models import Client, Invoice, InvoiceItem, billed_minutes
from invoices.views import next_number
from invoices.words import number_in_words, taka_in_words
from transcription.models import Job

pytestmark = pytest.mark.django_db
KEY = "AIza" + "x" * 35


@pytest.fixture
def app(settings, tmp_path, monkeypatch, client):
    settings.DESKTOP, settings.LOCAL_MODE = True, True
    settings.BILLING_ENABLED = settings.REQUIRE_APPROVAL = False
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    settings.DEFAULT_EXPORT_DIR = tmp_path / "Documents" / "QualResearcher"
    settings.GITHUB_REPO = ""
    opened = []
    monkeypatch.setattr(dviews, "_open", lambda p: opened.append(Path(p)))
    store.save(name="Rana", provider_email="rana@example.com", provider_phone="01700000000",
               payment_details="bKash: 01700000000")
    store.add_key("main", KEY)
    client.get(reverse("dashboard"))  # signs the local user in
    return opened


def _job(title, seconds, english=False, status="done"):
    segs = [{"start": 0.0, "speaker": "Respondent", "bn": "উত্তর", "en": "Answer" if english else ""}]
    return Job.objects.create(user=local_user(), title=title, status=status, duration_seconds=seconds,
                              segments=segs, translate=english, consent_confirmed=True,
                              original_filename=f"{title}.mp3")


def test_amounts_in_words():
    assert taka_in_words(6000) == "Six thousand Taka only"
    assert number_in_words(125000) == "one lakh twenty-five thousand"
    assert number_in_words(23_456_789) == "two crore thirty-four lakh fifty-six thousand seven hundred eighty-nine"
    assert taka_in_words(Decimal("1250.50")) == "One thousand two hundred fifty Taka and fifty paisa only"


def test_minutes_round_up_and_numbers_count_per_year():
    assert billed_minutes(1) == 1 and billed_minutes(60) == 1 and billed_minutes(61) == 2 and billed_minutes(0) == 1
    assert next_number("QR", 2026) == "QR-2026-0001"
    Invoice.objects.create(number="QR-2026-0007", client_name="X", issue_date=dt.date(2026, 3, 1))
    assert next_number("QR", 2026) == "QR-2026-0008"
    assert next_number("QR", 2027) == "QR-2027-0001"


def test_billing_is_not_on_the_website(client, settings):
    settings.DESKTOP = False
    assert client.get("/bills/").status_code == 404


def test_add_client_and_make_a_bill(client, app):
    resp = client.post(reverse("client_new"), {"name": "BRAC JPGSPH", "organisation": "BRAC University",
                                               "email": "a@b.org", "rate_bn": "40", "rate_bn_en": "60"})
    assert resp.status_code == 302
    c = Client.objects.get()
    a = _job("IDI-01 Farmer", 1230)  # 20.5 min → 21
    b = _job("FGD-02 Mothers", 600, english=True)  # 10 min, Bangla + English
    _job("Still running", 300, status="processing")

    page = client.get(reverse("bill_new")).content.decode()
    running = Job.objects.get(title="Still running")
    assert f'value="{a.pk}"' in page and f'value="{running.pk}"' not in page  # only finished transcripts

    resp = client.post(reverse("bill_new"), {"client": c.pk, "jobs": [a.pk, b.pk], "issue_date": "2026-12-01",
                                             "due_date": "2026-12-15", "rate_bn": "40", "rate_bn_en": "60",
                                             "discount": "40"})
    bill = Invoice.objects.get()
    assert resp.status_code == 302 and resp.url == reverse("bill_detail", args=[bill.pk])
    assert bill.number == "QR-2026-0001" and bill.client_name == "BRAC JPGSPH"
    items = list(bill.items.order_by("position"))
    assert [(i.minutes, i.service, i.amount) for i in items] == [(21, "bn", Decimal("840.00")),
                                                                  (10, "bn_en", Decimal("600.00"))]
    assert bill.subtotal == Decimal("1440.00") and bill.total == Decimal("1400.00")
    assert bill.provider_email == "rana@example.com" and "bKash" in bill.payment_details

    detail = client.get(reverse("bill_detail", args=[bill.pk])).content.decode()
    assert "One thousand four hundred Taka only" in detail and "IDI-01 Farmer" in detail

    # the transcript now shows which bill it is on, so it is not billed twice by mistake
    assert "QR-2026-0001" in client.get(reverse("bill_new")).content.decode()


def test_bill_needs_client_and_a_transcript(client, app):
    c = Client.objects.create(name="X", rate_bn=10, rate_bn_en=12)
    assert "Tick at least one" in client.post(reverse("bill_new"), {"client": c.pk}).content.decode()
    assert "Choose the client" in client.post(reverse("bill_new"), {"jobs": [1]}).content.decode()
    assert not Invoice.objects.exists()


def _bill(n_items=2, number="QR-2026-0001"):
    bill = Invoice.objects.create(number=number, client_name="BRAC JPGSPH", client_organisation="BRAC University",
                                  issue_date=dt.date(2026, 12, 1), due_date=dt.date(2026, 12, 15),
                                  rate_bn=40, rate_bn_en=60, provider_name="Rana", provider_email="rana@example.com")
    for i in range(n_items):
        InvoiceItem.objects.create(invoice=bill, position=i, title=f"সাক্ষাৎকার {i + 1} — ঢাকা", filename=f"idi-{i}.mp3",
                                   service="bn", duration_seconds=1230, minutes=21, rate=40, amount=840)
    bill.recalculate()
    bill.save()
    return bill


def test_pdf_download_and_long_bills_continue_on_a_new_page(client, app):
    from pypdf import PdfReader
    import io

    bill = _bill(2)
    resp = client.get(reverse("bill_pdf", args=[bill.pk]))
    assert resp.status_code == 200 and resp.content[:4] == b"%PDF"
    assert 'filename="QR-2026-0001-BRAC-JPGSPH.pdf"' in resp["Content-Disposition"]
    text = PdfReader(io.BytesIO(resp.content)).pages[0].extract_text()
    assert "QR-2026-0001" in text and "BDT" in text and "rana@example.com" in text

    long = _bill(0, number="QR-2026-0002")
    for i in range(45):
        InvoiceItem.objects.create(invoice=long, position=i, title=f"IDI-{i:02d}", service="bn",
                                   duration_seconds=600, minutes=10, rate=40, amount=400)
    reader = PdfReader(io.BytesIO(client.get(reverse("bill_pdf", args=[long.pk])).content))
    assert len(reader.pages) >= 2
    assert "Page 2 of" in reader.pages[1].extract_text()
    assert "system-generated" in reader.pages[-1].extract_text() and "Prepared by" not in reader.pages[-1].extract_text()

    # nine recordings: the table, totals and note all fit on one page
    nine = _bill(9, number="QR-2026-0003")
    nine.payment_details = "bKash: 01700000000"
    nine.save()
    reader = PdfReader(io.BytesIO(client.get(reverse("bill_pdf", args=[nine.pk])).content))
    assert len(reader.pages) == 1 and "system-generated" in reader.pages[0].extract_text()


def test_save_pdf_where_the_user_chose(client, app, tmp_path):
    bill = _bill()
    target = tmp_path / "Bills" / "december.pdf"
    target.parent.mkdir()
    resp = client.post(reverse("bill_pdf", args=[bill.pk]), {"target_path": str(target)})
    assert resp.status_code == 302
    assert target.read_bytes()[:4] == b"%PDF" and app[-1] == target
    assert store.export_dir() == target.parent  # remembered for next time
    bad = client.post(reverse("bill_pdf", args=[bill.pk]), {"target_path": str(tmp_path / "nope" / "x.pdf")},
                      follow=True)
    assert "be used. Choose a folder" in bad.content.decode()


def test_mark_paid_and_delete(client, app):
    bill = _bill()
    client.post(reverse("bill_paid", args=[bill.pk]), {"paid": "1"})
    bill.refresh_from_db()
    assert bill.paid and bill.paid_at
    home = client.get(reverse("bills")).content.decode()
    assert "QR-2026-0001" in home
    client.post(reverse("bill_delete", args=[bill.pk]))
    assert not Invoice.objects.exists()


def test_bill_details_from_settings(client, app):
    client.post(reverse("desktop_settings"), {"name": "Rana", "english_words": "bangla", "export_dir": "",
                                              "provider_name": "Redoan Hossain", "provider_phone": "01811111111",
                                              "payment_details": "Bank: City Bank\nAccount: 123", "invoice_prefix": "RH"})
    p = store.provider()
    assert p["name"] == "Redoan Hossain" and p["phone"] == "01811111111" and p["prefix"] == "RH"
    assert "City Bank" in p["payment_details"] and "\n" in p["payment_details"]
