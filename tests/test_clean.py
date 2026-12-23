"""1.0.6: clean verbatim — made from the verbatim text, which is always kept."""
import io
import re

import pytest
from django.urls import reverse
from docx import Document

from tests.test_app import _docx_text, upload_payload, user  # noqa: F401 — fixture
from transcription import gemini, pipeline
from transcription.models import Job
from transcription.templatetags.kothon import clean_diff

pytestmark = pytest.mark.django_db

FILLERS = re.compile(r"(আ…|উম…?|মানে,?|\[হাসি\]|\[কাশি\])\s*")


def fake_clean(batch):
    out = {}
    for s in batch:
        words = FILLERS.sub("", s["bn"]).split()
        out[s["i"]] = " ".join(w for n, w in enumerate(words) if n == 0 or w != words[n - 1])  # "আমি আমি" -> "আমি"
    return out


@pytest.fixture
def cleaner(monkeypatch):
    calls = []

    def clean(batch):
        calls.append(batch)
        return fake_clean(batch)

    monkeypatch.setattr(gemini, "clean_batch", clean)
    return calls


def test_only_removals_are_accepted():
    v = "আ… মানে, বন্যার সময় তো সব ডুইবা গেছিল। [হাসি] আমি আমি তো প্রথমে ভাবছিলাম"
    assert pipeline.accept_clean(v, "বন্যার সময় তো সব ডুইবা গেছিল। আমি তো প্রথমে ভাবছিলাম")
    assert not pipeline.accept_clean(v, "বন্যার সময় তো সব ডুবে গিয়েছিল। আমি তো প্রথমে ভাবছিলাম")  # dialect changed
    assert not pipeline.accept_clean(v, "আমি তো প্রথমে ভাবছিলাম বন্যার সময় তো সব ডুইবা গেছিল")  # reordered
    assert not pipeline.accept_clean(v, "বন্যায় সব গেছিল")  # new word, and too short
    sad = "[দীর্ঘ নীরবতা] মেয়েটার, মেয়েটার স্কুল বন্ধ হইয়া গেল। [কান্না] উম… আর কিছু কইতে পারুম না।"
    assert pipeline.accept_clean(sad, "[দীর্ঘ নীরবতা] মেয়েটার স্কুল বন্ধ হইয়া গেল। [কান্না] আর কিছু কইতে পারুম না।")
    assert not pipeline.accept_clean(sad, "মেয়েটার স্কুল বন্ধ হইয়া গেল। আর কিছু কইতে পারুম না।")  # emotion marks lost
    assert not pipeline.accept_clean("কথা [অস্পষ্ট] বলেন", "কথা বলেন")  # unclear mark must stay
    long = "এক দুই তিন চার পাঁচ ছয় সাত আট নয় দশ"
    assert not pipeline.accept_clean(long, "এক দুই তিন চার")  # more than half removed


def test_clean_segments_keeps_verbatim_and_falls_back(monkeypatch):
    segs = [{"start": 0.0, "speaker": "Respondent", "bn": "আ… আমি আমি গেছিলাম"},
            {"start": 5.0, "speaker": "Respondent", "bn": "[হাসি]"},
            {"start": 9.0, "speaker": "Interviewer", "bn": "আপনি কোথায় থাকেন?"},
            {"start": 12.0, "end": 40.0, "speaker": "Gap", "bn": "", "gap": True},
            {"start": 41.0, "speaker": "Respondent", "bn": "নিজে লিখেছি", "manual": True}]
    answers = {0: "আমি গেছিলাম", 1: "", 2: "আপনি কোথায় বসবাস করেন?"}  # 2 adds a word -> rejected
    monkeypatch.setattr(gemini, "clean_batch", lambda batch: {b["i"]: answers[b["i"]] for b in batch})
    pipeline.clean_segments(segs)
    assert [s.get("bn_clean") for s in segs] == ["আমি গেছিলাম", "", "আপনি কোথায় থাকেন?", None, "নিজে লিখেছি"]
    assert segs[0]["bn"] == "আ… আমি আমি গেছিলাম"  # verbatim untouched


def test_refused_segment_keeps_its_verbatim(monkeypatch):
    def clean(batch):
        if len(batch) > 1:
            raise gemini.ContentRefused("SAFETY")
        if batch[0]["i"] == 1:
            raise gemini.ContentRefused("SAFETY")
        return fake_clean(batch)

    monkeypatch.setattr(gemini, "clean_batch", clean)
    segs = [{"start": 0.0, "speaker": "R", "bn": "আ… ভালো"}, {"start": 3.0, "speaker": "R", "bn": "উম… খারাপ কথা"}]
    pipeline.clean_segments(segs)
    assert [s["bn_clean"] for s in segs] == ["ভালো", "উম… খারাপ কথা"]


def test_upload_clean_style_then_view_and_word(client, user, tone_file, fake_gemini, cleaner, sync_runner,  # noqa: F811
                                               settings, django_capture_on_commit_callbacks):
    settings.BILLING_ENABLED, settings.CHUNK_SECONDS = False, 60
    client.force_login(user)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("upload"), upload_payload(tone_file, transcript_style="clean", translate="on"))
    job = Job.objects.get()
    assert job.style == "clean" and job.status == "done" and job.has_clean, job.error
    assert job.segments[0]["bn"] == "প্রশ্ন 1" and cleaner
    # English is made from the clean text
    assert all(not s["bn"].startswith("EN") for s in fake_gemini["translate"][0])
    page = client.get(job.get_absolute_url()).content.decode()
    assert "Show what was removed" in page and 'data-version="clean" class="on"' in page
    assert "Save as Word (Clean)" in page
    _, verbatim = _docx_text(client.get(reverse("job_download", args=[job.public_id, "docx"])))
    resp = client.get(reverse("job_download", args=[job.public_id, "docx-clean"]))
    assert "-clean.docx" in resp["Content-Disposition"]
    doc, clean = _docx_text(resp)
    table = "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
    assert "Clean verbatim: fillers" in table and "·  clean verbatim" in clean
    assert "[অস্পষ্ট]" in clean  # unclear marks kept


def test_make_clean_version_later(client, user, cleaner, sync_runner):  # noqa: F811
    client.force_login(user)
    job = Job.objects.create(user=user, title="Old", status="done", consent_confirmed=True,
                             segments=[{"start": 0.0, "speaker": "Respondent", "bn": "আ… আমি আমি গেছিলাম [হাসি]"}])
    assert "Make clean version" in client.get(job.get_absolute_url()).content.decode()
    client.post(reverse("job_clean", args=[job.public_id]))
    job.refresh_from_db()
    assert job.status == "done" and job.style == "clean" and job.segments[0]["bn_clean"] == "আমি গেছিলাম"
    assert job.segments[0]["bn"] == "আ… আমি আমি গেছিলাম [হাসি]"
    # a verbatim Word file says a clean version exists too
    doc = Document(io.BytesIO(b"".join(client.get(reverse("job_download", args=[job.public_id, "docx"])).streaming_content)))
    assert any("Verbatim: every word" in c.text for t in doc.tables for r in t.rows for c in r.cells)


def test_removed_words_are_shown_struck_through():
    html = clean_diff({"bn": "আ… আমি আমি তো, মানে, গেছিলাম [হাসি]", "bn_clean": "আমি তো গেছিলাম"})
    assert html.count("<del>") >= 2 and "আমি তো" in html and "<ins>" not in html
    assert "[হাসি]</del>" in html


def test_stopped_cleaning_continues_only_that_step(client, user, cleaner, sync_runner, settings):  # noqa: F811
    settings.TASK_RUNNER = "thread"
    client.force_login(user)
    job = Job.objects.create(user=user, title="Cut off", status="cleaning", progress=85, consent_confirmed=True,
                             segments=[{"start": 0.0, "speaker": "Respondent", "bn": "উম… হ্যাঁ"}])
    client.post(reverse("job_resume", args=[job.public_id]))
    job.refresh_from_db()
    assert job.status == "done" and job.segments[0]["bn_clean"] == "হ্যাঁ"
