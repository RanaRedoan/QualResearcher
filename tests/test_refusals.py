"""When Google holds part of a recording back (FinishReason.SAFETY and similar), the job carries on:
the part is tried again in smaller pieces and whatever is still held back is marked with its times."""
import io

import pytest
from django.urls import reverse
from docx import Document

from transcription import gemini, pipeline
from transcription.models import Job

pytestmark = pytest.mark.django_db


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user("rana@example.com", "pass-12345-word", is_approved=True)


def _refuse_calls(monkeypatch, refuse):
    """Make transcription call number n (1-based) fail with ContentRefused when n is in `refuse`."""
    fake, calls = gemini.transcribe_audio_clip, {"n": 0}

    def maybe_refuse(audio_bytes, prompt, mime_type="audio/mp3", on_segments=None):
        calls["n"] += 1
        if calls["n"] in refuse:
            raise gemini.ContentRefused("Gemini held back this part (FinishReason.SAFETY).")
        return fake(audio_bytes, prompt, mime_type, on_segments)

    monkeypatch.setattr(gemini, "transcribe_audio_clip", maybe_refuse)
    return calls


def _job(user, tone_file, settings, translate=False):
    from tests.test_app import upload_payload  # noqa: F401  (keeps the same upload shape as the app)
    rel = "u/interview.mp3"
    dest = settings.PRIVATE_MEDIA_ROOT / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(tone_file.read_bytes())
    return Job.objects.create(user=user, title="IDI-09 Fisher", interview_type="IDI", duration_seconds=200,
                              audio_relpath=rel, consent_confirmed=True, translate=translate, status="queued")


def test_held_back_piece_becomes_a_marked_gap_and_the_job_finishes(user, tone_file, fake_gemini, settings, monkeypatch):
    settings.CHUNK_SECONDS = 400  # the whole 200 s recording is one part
    # call 1: whole part refused → 2 pieces (~120 s + ~80 s); call 2: first piece refused → 4 pieces of ~30 s;
    # call 4: the second 30 s piece refused → it becomes the gap
    calls = _refuse_calls(monkeypatch, {1, 2, 4})
    from transcription.tasks import process_job

    job = _job(user, tone_file, settings, translate=True)
    process_job(job.pk)
    job.refresh_from_db()
    assert job.status == "done", job.error
    assert calls["n"] >= 7
    assert job.gap_count == 1
    gap = job.gaps[0]
    assert 20 <= gap["start"] <= 40 and 50 <= gap["end"] <= 70 and gap["bn"] == ""
    starts = [s["start"] for s in job.segments]
    assert starts == sorted(starts)
    assert job.has_english  # the gap is not counted as a missing translation
    assert all(s["en"] == "" for s in job.gaps)
    assert fake_gemini["translate"] and all("" != b["bn"] for batch in fake_gemini["translate"] for b in batch)


def test_touching_gaps_are_joined():
    segs = [pipeline.gap_segment(0, 30), pipeline.gap_segment(30, 60), {"start": 61, "speaker": "Respondent", "bn": "x"},
            pipeline.gap_segment(90, 120)]
    merged = pipeline.merge_gaps(segs)
    assert [(s.get("gap"), s["start"], s.get("end")) for s in merged] == [(True, 0, 60), (None, 61, None), (True, 90, 120)]


def test_everything_held_back_fails_with_a_clear_message(user, tone_file, fake_gemini, settings, monkeypatch):
    settings.CHUNK_SECONDS = 400
    _refuse_calls(monkeypatch, set(range(1, 100)))
    from transcription.tasks import process_job

    job = _job(user, tone_file, settings)
    process_job(job.pk)
    job.refresh_from_db()
    assert job.status == "failed" and "by hand" in job.error


def test_held_back_translation_is_marked_not_fatal(monkeypatch):
    def translate(batch):
        if len(batch) > 1 or batch[0]["i"] == 1:
            raise gemini.ContentRefused("held back")
        return {batch[0]["i"]: "EN"}

    monkeypatch.setattr(gemini, "translate_batch", translate)
    segs = [{"speaker": "Respondent", "bn": "এক"}, {"speaker": "Respondent", "bn": "দুই"},
            pipeline.gap_segment(10, 20), {"speaker": "Respondent", "bn": "তিন"}]
    pipeline.translate_segments(segs)
    assert segs[0]["en"] == "EN" and segs[1]["en"] == pipeline.HELD_BACK_EN and segs[2]["en"] == "" and segs[3]["en"] == "EN"


def test_model_is_asked_twice_then_the_fallback(monkeypatch, settings):
    settings.GEMINI_FALLBACK_MODEL = "fallback-model"
    asked = []

    def call_one(client, name, contents, schema, temperature, on_text=None):
        asked.append(name)
        if len(asked) < 3:
            raise gemini.ContentRefused("held back")
        return {"segments": []}

    monkeypatch.setattr(gemini, "_client", lambda: object())
    monkeypatch.setattr(gemini, "_call_one_model", call_one)
    assert gemini._generate("main-model", ["x"], gemini.TRANSCRIPT_SCHEMA) == {"segments": []}
    assert asked == ["main-model", "main-model", "fallback-model"]


def test_prompt_explains_the_research_context():
    prompt = gemini.transcription_prompt(interview_type="IDI", context_notes="", expected_speakers=None,
                                         chunk_no=1, chunk_total=1, previous_tail="", known_speakers=set())
    assert "informed consent" in prompt and "verbatim" in prompt.lower()


def _done_with_gap(user, tone_file, settings):
    job = _job(user, tone_file, settings)
    job.status, job.progress = "done", 100
    job.segments = [{"start": 0.0, "speaker": "Interviewer", "bn": "প্রশ্ন", "en": ""},
                    pipeline.gap_segment(30, 58, "held back"),
                    {"start": 60.0, "speaker": "Respondent", "bn": "উত্তর", "en": ""}]
    job.save()
    return job


def test_transcript_page_shows_the_gap_with_listen_retry_and_type(client, user, tone_file, settings):
    job = _done_with_gap(user, tone_file, settings)
    client.force_login(user)
    page = client.get(job.get_absolute_url()).content.decode()
    assert "1 part to type by hand" in page and "00:00:30–00:00:58" in page
    assert 'id="gap-30"' in page and "Type it yourself" in page and "Try again" in page
    assert reverse("job_gap_audio", args=[job.public_id, "30.0"]) in page
    clip = client.get(reverse("job_gap_audio", args=[job.public_id, "30.0"]))
    assert clip.status_code == 200 and clip["Content-Type"] == "audio/mpeg" and len(clip.content) > 1000


def test_typing_a_gap_puts_it_in_the_transcript_and_word(client, user, tone_file, settings):
    job = _done_with_gap(user, tone_file, settings)
    client.force_login(user)
    client.post(reverse("job_gap_fill", args=[job.public_id, "30.0"]), {"speaker": "Respondent", "text": "হাতে লেখা অংশ"})
    job.refresh_from_db()
    assert job.gap_count == 0 and job.segments[1]["bn"] == "হাতে লেখা অংশ" and job.segments[1]["manual"]
    doc = Document(io.BytesIO(b"".join(client.get(reverse("job_download", args=[job.public_id, "docx"])).streaming_content)))
    assert "হাতে লেখা অংশ" in "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)


def test_try_again_fills_the_gap(client, user, tone_file, fake_gemini, settings, monkeypatch):
    job = _done_with_gap(user, tone_file, settings)
    client.force_login(user)
    queued = []
    from transcription import runner
    monkeypatch.setattr(runner, "enqueue", lambda job_id, kind="transcribe", delay=0: queued.append(kind))
    client.post(reverse("job_gap_retry", args=[job.public_id, "30.0"]))
    job.refresh_from_db()
    assert queued == ["gap:30.0"] and job.gaps[0]["retrying"]
    from transcription.tasks import retry_gap
    retry_gap(job.pk, 30.0)
    job.refresh_from_db()
    assert job.gap_count == 0 and job.status == "done"
    texts = [s["bn"] for s in job.segments]
    assert texts[0] == "প্রশ্ন" and texts[-1] == "উত্তর" and len(texts) >= 3
    starts = [s["start"] for s in job.segments]
    assert starts == sorted(starts)


def test_word_highlights_unclear_parts_and_gaps_in_yellow(user, tone_file, settings):
    from docx.enum.text import WD_COLOR_INDEX

    from transcription import report

    job = _job(user, tone_file, settings)
    job.status = "done"
    job.segments = [
        {"start": 0.0, "speaker": "Interviewer", "bn": "পরিষ্কার প্রশ্ন", "en": "Clear question"},
        {"start": 5.0, "speaker": "Respondent", "bn": "এটা ঠিক শোনা যায়নি", "en": "Could not hear", "uncertain": True},
        {"start": 9.0, "speaker": "Respondent", "bn": "আমি গেছিলাম [অস্পষ্ট] বাজারে", "en": "I went [inaudible] market"},
        pipeline.gap_segment(609, 638),
        {"start": 640.0, "speaker": "Interviewer", "bn": "আচ্ছা", "en": "OK"},
    ]
    for layout in ("clean", "timestamps", "table"):
        doc = Document(report.build_docx(job, layout))
        runs = [r for p in doc.paragraphs for r in p.runs] + \
               [r for t in doc.tables for row in t.rows for c in row.cells for p in c.paragraphs for r in p.runs]
        yellow = " ".join(r.text for r in runs if r.font.highlight_color == WD_COLOR_INDEX.YELLOW)
        assert "এটা ঠিক শোনা যায়নি" in yellow and "[অস্পষ্ট]" in yellow, layout
        assert "পরিষ্কার প্রশ্ন" not in yellow and "বাজারে" not in yellow, layout
        assert "১০:০৯–১০:৩৮ — এই অংশ AI লিখতে পারেনি" in yellow, layout
        assert "Highlighted in yellow" in yellow and "1 part the AI did not transcribe" in " ".join(r.text for r in runs)
        if layout == "table":
            assert "10:09–10:38 — not transcribed by the AI" in yellow
