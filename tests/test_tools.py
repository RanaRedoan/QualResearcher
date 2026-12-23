"""Version 1.1 additions: new fonts, the three Word designs, Excel / NVivo / subtitle exports,
renaming speakers, fixing a word everywhere, search, the AI summary and the word list."""
import io
import re
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.urls import reverse
from docx import Document

from desktop import store
from tests.test_app import user  # noqa: F401 — fixture
from tests.test_desktop import desktop, with_key  # noqa: F401 — fixtures
from transcription import exports, gemini, pipeline, report
from transcription.models import Job

pytestmark = pytest.mark.django_db
ROOT = Path(dj_settings.BASE_DIR)


def _job(user, **extra):
    segs = [{"start": 0.0, "speaker": "Interviewer", "bn": "আপনি কবে লোন নিয়েছিলেন?", "en": "When did you take the loan?"},
            {"start": 7.0, "speaker": "Respondent", "bn": "তিন বছর আগে। কিস্তি দিতে কষ্ট হয়।",
             "en": "Three years ago. Paying the instalments is hard.", "uncertain": True},
            {"start": 19.0, "speaker": "Interviewer", "bn": "কিস্তি কত টাকা?", "en": "How much is the instalment?"},
            {"start": 25.0, "speaker": "Respondent", "bn": "সপ্তাহে পাঁচশো টাকা। শ্রীমঙ্গাল অফিসে দিই।",
             "en": "Five hundred taka a week. I pay at the Sreemangal office."}]
    fields = dict(user=user, title="IDI-21 Tea garden worker", status="done", progress=100, duration_seconds=40,
                  segments=segs, translate=True, consent_confirmed=True, original_filename="idi21.m4a")
    fields.update(extra)
    return Job.objects.create(**fields)


@pytest.fixture
def app_user(client, with_key):  # noqa: F811
    client.get(reverse("dashboard"))  # signs the local user in
    from desktop.middleware import local_user

    return local_user()


def _download(client, job, kind):
    resp = client.get(reverse("job_download", args=[job.public_id, kind]))
    assert resp.status_code == 200, kind
    return resp, b"".join(resp.streaming_content)


# ---------------------------------------------------------------- fonts
def test_app_and_word_use_inter_and_noto_sans_bengali():
    css = (ROOT / "static" / "css" / "site.css").read_text(encoding="utf-8")
    assert '"Inter"' in css and '"Noto Sans Bengali"' in css and "Hind Siliguri" not in css
    for name in ("Inter-Variable.woff2", "NotoSansBengali-Variable.woff2", "OFL-Inter.txt", "OFL-NotoSansBengali.txt"):
        assert (ROOT / "static" / "fonts" / name).exists(), name
    import desktop_app

    for file_name in desktop_app.WORD_FONTS:
        assert (ROOT / "fonts" / file_name).exists(), file_name
    assert report.LATIN_FONT == "Inter" and report.BANGLA_FONT == "Noto Sans Bengali"


def test_bill_pdf_uses_the_new_fonts():
    from pypdf import PdfReader

    from invoices.pdf import build_pdf
    from tests.test_invoices import _bill

    reader = PdfReader(io.BytesIO(build_pdf(_bill(1))))
    fonts = {str(f["/BaseFont"]) for f in reader.pages[0]["/Resources"]["/Font"].values()
             for f in [f.get_object()]}
    assert any("Inter" in f for f in fonts) and any("NotoSansBengali" in f for f in fonts)


# ---------------------------------------------------------------- Word designs
def test_analysis_layout_numbers_every_turn(client, user):
    client.force_login(user)
    job = _job(user)
    resp, data = _download(client, job, "docx-code")
    assert 'for-analysis.docx' in resp["Content-Disposition"]
    doc = Document(io.BytesIO(data))
    table = doc.tables[-1]
    assert [c.text for c in table.rows[0].cells] == ["#", "Turn", "Text", "Codes / notes"]
    rows = [[c.text for c in r.cells] for r in table.rows[1:]]
    assert [r[0] for r in rows] == ["1", "2", "3", "4"]
    assert rows[0][1].startswith("I-01") and rows[1][1].startswith("R-01") and rows[3][1].startswith("R-02")
    assert "Three years ago" in rows[1][2] and rows[1][3] == ""  # English under the Bangla; codes column empty
    assert "Speakers: I = Interviewer, R = Respondent" in "\n".join(p.text for p in doc.paragraphs)
    assert "for analysis" in doc.sections[0].header.paragraphs[0].text


def test_side_by_side_has_a_green_repeating_header(user):
    doc = Document(report.build_docx(_job(user), "table"))
    table = doc.tables[-1]
    head = table.rows[0]
    assert [c.text for c in head.cells] == ["Speaker", "বাংলা", "English"]
    assert "tblHeader" in head._tr.xml and "1D6B43" in head.cells[0]._tc.xml
    assert doc.sections[0].page_width > doc.sections[0].page_height  # landscape


def test_speaker_codes_for_groups_and_names():
    segs = [{"speaker": "Moderator"}, {"speaker": "Participant 1"}, {"speaker": "Participant 12"},
            {"speaker": "Rahima Begum"}, {"speaker": "Rafiq Bhuiyan"}, {"speaker": "R1 (Shefali)", "role": "Respondent"}]
    assert report.speaker_codes(segs) == {"Moderator": "M", "Participant 1": "P1", "Participant 12": "P12",
                                          "Rahima Begum": "RB", "Rafiq Bhuiyan": "RB2", "R1 (Shefali)": "R"}


# ---------------------------------------------------------------- other formats
def test_excel_export(client, user):
    from openpyxl import load_workbook

    client.force_login(user)
    job = _job(user, summary={"state": "done", "points": ["লোন নিয়েছেন"], "themes": ["কিস্তি"],
                              "quotes": [{"i": 1, "text": "কিস্তি দিতে কষ্ট হয়।", "speaker": "Respondent", "start": 7.0}]})
    resp, data = _download(client, job, "xlsx")
    assert resp["Content-Type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml")
    wb = load_workbook(io.BytesIO(data))
    ws = wb["Transcript"]
    assert [c.value for c in ws[1]] == ["#", "Start", "End", "Speaker", "Turn", "Bangla", "English", "Hard to hear"]
    assert ws["D3"].value == "Respondent" and ws["E3"].value == "R-01" and ws["H3"].value == "yes"
    assert ws["B3"].value == "00:00:07" and ws["C3"].value == "00:00:19"
    assert ws.max_row == 5 and ws.freeze_panes == "A2"
    details = [r[0].value for r in wb["Details"].iter_rows()]
    assert "Speaker" in details and "Words" in details
    assert "কিস্তি দিতে কষ্ট হয়।" in [r[0].value for r in wb["Summary"].iter_rows()]


def test_nvivo_text_and_subtitles(client, user):
    client.force_login(user)
    job = _job(user)
    resp, data = _download(client, job, "txt")
    assert "-nvivo.txt" in resp["Content-Disposition"] and data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8-sig")
    assert "\r\nRespondent: তিন বছর আগে। কিস্তি দিতে কষ্ট হয়।\r\n" in text and "English translation" in text

    _, srt = _download(client, job, "srt")
    blocks = srt.decode().strip().split("\r\n\r\n")
    assert blocks[0].startswith("1\r\n00:00:00,000 --> ") and "আপনি কবে লোন" in blocks[0]
    times = [re.search(r"(\d\d:\d\d:\d\d,\d\d\d) --> (\d\d:\d\d:\d\d,\d\d\d)", b).groups() for b in blocks]
    assert all(a < b for a, b in times) and [a for a, _ in times] == sorted(a for a, _ in times)
    _, srt_en = _download(client, job, "srt-en")
    assert b"When did you take the loan?" in srt_en

    bangla_only = _job(user, title="No English", translate=False,
                       segments=[dict(s, en="") for s in job.segments])
    assert client.get(reverse("job_download", args=[bangla_only.public_id, "srt-en"])).status_code == 302


def test_long_segments_become_several_subtitles():
    pieces = exports._pieces("এক দুই তিন চার পাঁচ ছয় সাত আট নয় দশ। " * 6)
    assert len(pieces) > 3 and all(len(p) <= 84 for p in pieces)


def test_job_page_offers_the_formats_and_save_box_kinds(client, app_user):
    job = _job(app_user)
    page = client.get(job.get_absolute_url()).content.decode()
    assert "More formats" in page and "For analysis (Word)" in page and "NVivo / ATLAS.ti" in page
    assert 'data-save-name="idi-21-tea-garden-worker.xlsx" data-save-kind="xlsx"' in page
    assert 'data-save-name="idi-21-tea-garden-worker-english.srt" data-save-kind="srt"' in page


def test_desktop_save_checks_the_file_ending(client, app_user, desktop, tmp_path):  # noqa: F811
    job = _job(app_user)
    target = tmp_path / "out" / "study.xlsx"
    target.parent.mkdir()
    client.post(reverse("desktop_save", args=[job.public_id, "xlsx"]), {"target_path": str(target)})
    assert target.exists() and target.read_bytes()[:2] == b"PK" and desktop[-1] == target  # opened in Excel
    client.post(reverse("desktop_save", args=[job.public_id, "srt"]), {"target_path": str(tmp_path / "out" / "a.srt")})
    assert desktop[-1] == ("reveal", tmp_path / "out" / "a.srt")  # shown in its folder, not opened
    resp = client.post(reverse("desktop_save", args=[job.public_id, "xlsx"]), {"target_path": str(tmp_path / "out" / "x.docx")},
                       follow=True)
    assert "a name ending in .xlsx" in resp.content.decode() and not (tmp_path / "out" / "x.docx").exists()


# ---------------------------------------------------------------- speakers and words
def test_rename_speakers_everywhere(client, user):
    client.force_login(user)
    job = _job(user)
    client.post(reverse("job_rename_speakers", args=[job.public_id]),
                {"old_0": "Interviewer", "name_0": "Moderator Lima", "old_1": "Respondent", "name_1": "R1 (Rahima)"})
    job.refresh_from_db()
    assert job.segments[0]["speaker"] == "Moderator Lima" and job.segments[0]["role"] == "Interviewer"
    assert job.segments[1]["speaker"] == "R1 (Rahima)" and job.segments[1]["role"] == "Respondent"
    page = client.get(job.get_absolute_url()).content.decode()
    assert re.search(r'class="turn q[^"]*" id="seg-0"', page)  # still shown as the question
    assert "R1 (Rahima)" in page
    doc = Document(report.build_docx(job, "code"))
    assert doc.tables[-1].rows[2].cells[1].text.startswith("R-01")  # codes follow the original role
    # renaming again keeps the first role
    client.post(reverse("job_rename_speakers", args=[job.public_id]),
                {"old_0": "Moderator Lima", "name_0": "Lima", "old_1": "R1 (Rahima)", "name_1": ""})
    job.refresh_from_db()
    assert job.segments[0]["speaker"] == "Lima" and job.segments[0]["role"] == "Interviewer"
    assert job.segments[1]["speaker"] == "R1 (Rahima)"


def test_fix_a_word_everywhere(client, user):
    client.force_login(user)
    job = _job(user)
    job.segments[3]["bn_clean"] = "সপ্তাহে পাঁচশো টাকা। শ্রীমঙ্গাল অফিসে দিই।"
    job.save()
    resp = client.post(reverse("job_replace_text", args=[job.public_id]), {"find": "শ্রীমঙ্গাল", "replace": "শ্রীমঙ্গল"},
                       follow=True)
    job.refresh_from_db()
    assert "শ্রীমঙ্গাল" not in str(job.segments) and job.segments[3]["bn_clean"].count("শ্রীমঙ্গল") == 1
    assert "in 1 place." in resp.content.decode()
    resp = client.post(reverse("job_replace_text", args=[job.public_id]), {"find": "নেই", "replace": "x"}, follow=True)
    assert "is not in this transcript" in resp.content.decode()


def test_speaker_share_of_words(client, user):
    stats = exports.speaker_stats(_job(user).segments)
    assert stats[0][0] == "Respondent" and stats[0][2] + stats[1][2] == 100
    client.force_login(user)
    page = client.get(_job(user, title="B").get_absolute_url()).content.decode()
    assert "Who spoke how much" in page and "Rename speakers" in page and "Fix a word everywhere" in page


# ---------------------------------------------------------------- search
def test_search_inside_transcripts(client, user, django_user_model):
    client.force_login(user)
    job = _job(user)
    _job(user, title="Other", segments=[{"start": 0.0, "speaker": "Respondent", "bn": "<b>কিস্তি</b> নিয়ে কথা"}])
    other = django_user_model.objects.create_user("x@example.com", "pass-12345-word", is_approved=True)
    _job(other, title="Not mine")
    page = client.get(reverse("search"), {"q": "কিস্তি"}).content.decode()
    assert "3 matches in 2 transcripts" in page and "Not mine" not in page
    assert "<mark>কিস্তি</mark> দিতে" in page and f'{job.get_absolute_url()}#seg-1' in page
    assert "&lt;b&gt;" in page and "<b><mark>" not in page  # transcript text is escaped
    assert "Sreemangal" in client.get(reverse("search"), {"q": "sreemangal"}).content.decode()  # English, any case
    assert "No transcript has" in client.get(reverse("search"), {"q": "zzzz"}).content.decode()


# ---------------------------------------------------------------- summary
@pytest.fixture
def fake_summary(monkeypatch, settings):
    settings.RUN_ASIDE_INLINE = True
    seen = {}

    def summarise(segs, kind, language):
        seen.update(segs=segs, kind=kind, language=language)
        return {"points": ["তিন বছর আগে লোন নিয়েছেন।", " "], "themes": ["ঋণ", "কিস্তির চাপ"],
                "quotes": [{"i": 1, "quote": "কিস্তি দিতে কষ্ট হয়।"},
                           {"i": 3, "quote": "এই কথা কেউ বলেনি"},      # not in the transcript: dropped
                           {"i": 99, "quote": "x"}]}

    monkeypatch.setattr(gemini, "summarise", summarise)
    return seen


def test_summary_and_key_quotes(client, user, fake_summary):
    client.force_login(user)
    job = _job(user)
    page = client.get(job.get_absolute_url()).content.decode()
    assert "Make summary" in page
    client.post(reverse("job_summary", args=[job.public_id]), {"lang": "en"})
    job.refresh_from_db()
    assert fake_summary["language"] == "en" and len(fake_summary["segs"]) == 4
    s = job.summary
    assert s["state"] == "done" and s["points"] == ["তিন বছর আগে লোন নিয়েছেন।"] and s["themes"] == ["ঋণ", "কিস্তির চাপ"]
    assert [q["text"] for q in s["quotes"]] == ["কিস্তি দিতে কষ্ট হয়।"] and s["quotes"][0]["start"] == 7.0
    page = client.get(job.get_absolute_url()).content.decode()
    assert "কিস্তির চাপ" in page and 'href="#seg-1"' in page and "Make again" in page


def test_summary_failure_and_a_stuck_run(client, user, monkeypatch, settings):
    settings.RUN_ASIDE_INLINE = True
    client.force_login(user)

    def boom(*a, **k):
        raise gemini.BusyError("Google's AI servers are busy right now")

    monkeypatch.setattr(gemini, "summarise", boom)
    job = _job(user)
    client.post(reverse("job_summary", args=[job.public_id]))
    job.refresh_from_db()
    assert job.summary["state"] == "failed" and "busy" in job.summary["error"]
    job.summary = {"state": "running", "started": "2026-01-01T00:00:00+00:00"}
    job.save()
    page = client.get(job.get_absolute_url()).content.decode()
    assert "could not be made" in page  # the app was closed while it ran: offer to try again


# ---------------------------------------------------------------- word list
def test_word_list_goes_into_the_prompt(client, with_key):  # noqa: F811
    client.get(reverse("dashboard"))
    client.post(reverse("desktop_settings"), {"name": "Rana", "english_words": "bangla",
                                              "glossary": "শ্রীমঙ্গল, BRAC\nকিস্তি\nBRAC"})
    assert store.load()["glossary"].startswith("শ্রীমঙ্গল")
    assert gemini.glossary_words() == ["শ্রীমঙ্গল", "BRAC", "কিস্তি"]
    prompt = gemini.transcription_prompt(interview_type="IDI", context_notes="", expected_speakers=None, chunk_no=1,
                                         chunk_total=1, previous_tail="", known_speakers=set())
    assert "word list" in prompt and "শ্রীমঙ্গল, BRAC, কিস্তি" in prompt
    assert "Words to spell this way" in client.get(reverse("desktop_settings")).content.decode()


def test_gap_rows_still_highlighted_in_every_layout(user):
    from docx.enum.text import WD_COLOR_INDEX

    job = _job(user)
    job.segments.insert(2, pipeline.gap_segment(12, 18))
    for layout in report.LAYOUTS:
        doc = Document(report.build_docx(job, layout))
        runs = [r for t in doc.tables for row in t.rows for c in row.cells for p in c.paragraphs for r in p.runs]
        yellow = " ".join(r.text for r in runs if r.font.highlight_color == WD_COLOR_INDEX.YELLOW)
        assert "এই অংশ AI লিখতে পারেনি" in yellow and "কিস্তি দিতে কষ্ট হয়।" in yellow, layout
