"""1.1.0: QualResearcher is now Scribeloom. The name and logo change; data, paths and updates do not."""
from pathlib import Path

import pytest
from django.conf import settings as dj
from django.urls import reverse

from desktop import store

pytestmark = pytest.mark.django_db
ROOT = Path(__file__).resolve().parent.parent


def test_new_name_and_logo_in_the_app(client, settings, tmp_path):
    settings.DESKTOP, settings.LOCAL_MODE = True, True
    settings.BILLING_ENABLED = settings.REQUIRE_APPROVAL = False
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    settings.GITHUB_REPO = ""
    store.save(name="Rana")
    store.add_key("main", "AIza" + "x" * 35)
    page = client.get(reverse("dashboard"), follow=True).content.decode()
    assert dj.SITE_NAME == "Scribeloom" and "scribeloom-logo.svg" in page and 'alt="Scribeloom"' in page
    # the old name is left only in the data-folder path of the log file (that folder keeps its name)
    assert "scribeloom-icon.svg" in page and page.count("QualResearcher") == page.count("QualResearcher%5Clogs")


def test_logo_files_are_transparent_and_outlined():
    from PIL import Image

    logo = Image.open(ROOT / "static" / "img" / "logo.png")
    assert logo.mode == "RGBA" and logo.getpixel((0, 0))[3] == 0  # no background
    svg = (ROOT / "static" / "img" / "scribeloom-logo.svg").read_text()
    assert "<text" not in svg and "<path" in svg  # letters are shapes, so no font is needed
    ico = Image.open(ROOT / "packaging" / "icon.ico")
    assert {(16, 16), (32, 32), (256, 256)} <= set(ico.info["sizes"])


def test_update_keeps_data_and_program_file():
    iss = (ROOT / "packaging" / "installer.iss").read_text()
    assert '#define AppName "Scribeloom"' in iss and "6E2B7C1D-4F8A-4B3E-9D51-3A7C2F90B14E" in iss  # same app id = upgrade
    assert '{app}\\QualResearcher.exe"; Flags: nowait; Check: WizardSilent' in iss  # relaunch after a silent update
    assert '{autoprograms}\\QualResearcher.lnk' in iss and '{autodesktop}\\QualResearcher.lnk' in iss
    assert (ROOT / "packaging" / "QualResearcher.spec").exists()  # the build still makes QualResearcher.exe


def test_bill_pdf_has_the_new_name(client):
    import datetime as dt
    import io

    from pypdf import PdfReader

    from invoices.models import Invoice
    from invoices.pdf import build_pdf

    bill = Invoice.objects.create(number="QR-2026-0009", client_name="X", issue_date=dt.date(2026, 12, 23))
    text = PdfReader(io.BytesIO(build_pdf(bill))).pages[0].extract_text()
    assert "Scribeloom" in text and "QualResearcher" not in text
