"""1.0.5: meeting, class and other recording types; the transcript list (design B)."""
import datetime as dt
import io

import pytest
from django.urls import reverse
from django.utils import timezone
from docx import Document

from desktop import store
from desktop.middleware import local_user
from transcription import recording_types as rt
from transcription.gemini import transcription_prompt
from transcription.models import Job
from transcription.report import bangla_label, build_docx
from transcription.templatetags.kothon import list_when

pytestmark = pytest.mark.django_db
KEY = "AIza" + "x" * 35


def prompt(code):
    return transcription_prompt(interview_type=code, context_notes="", expected_speakers=8, chunk_no=1,
                                chunk_total=1, previous_tail="", known_speakers=[])


def test_every_type_has_its_own_speaker_rule():
    assert '"Chair"' in prompt("MEETING") and '"Participant 1"' in prompt("MEETING")
    assert '"Teacher"' in prompt("CLASS") and '"Student 1"' in prompt("CLASS")
    assert '"Trainer"' in prompt("WORKSHOP") and '"Host"' in prompt("PANEL") and '"Guest 1"' in prompt("PANEL")
    assert '"Speaker 1"' in prompt("OTHER") and '"Interviewer"' in prompt("IDI") and '"Moderator"' in prompt("FGD")
    assert set(rt.TYPES) == {c for c, _ in Job.InterviewType.choices}


def test_bangla_speaker_names():
    assert bangla_label("Chair") == "সভাপতি"
    assert bangla_label("Participant 12") == "অংশগ্রহণকারী ১২"
    assert bangla_label("Teacher") == "শিক্ষক" and bangla_label("Student 3") == "শিক্ষার্থী ৩"
    assert bangla_label("Trainer") == "প্রশিক্ষক" and bangla_label("Guest 2") == "অতিথি ২"
    assert bangla_label("Audience 1") == "শ্রোতা ১" and bangla_label("Speaker 4") == "বক্তা ৪"
    assert bangla_label("Note-taker") == "নোট গ্রহণকারী" and bangla_label("Rahim") == "Rahim"


def test_meeting_word_file_says_recording_type_and_date():
    job = Job(title="Board meeting", interview_type="MEETING", duration_seconds=600, status="done",
              original_filename="m.mp3", demographics={"interview_date": "10 Dec 2026", "location": "Zoom",
                                                       "agenda": "Field plan"},
              segments=[{"start": 0.0, "speaker": "Chair", "bn": "শুরু করি"},
                        {"start": 5.0, "speaker": "Participant 1", "bn": "জি"}])
    text = "\n".join(c.text for t in Document(io.BytesIO(build_docx(job).getvalue())).tables
                     for r in t.rows for c in r.cells)
    assert "Recording type" in text and "Meeting" in text and "Place" in text and "Zoom" in text
    assert "Agenda / topic" in text and "Field plan" in text and "Interview type" not in text


@pytest.fixture
def app(settings, tmp_path, client):
    settings.DESKTOP, settings.LOCAL_MODE = True, True
    settings.BILLING_ENABLED = settings.REQUIRE_APPROVAL = False
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    settings.GITHUB_REPO = ""
    store.save(name="Rana")
    store.add_key("main", KEY)
    client.get(reverse("dashboard"))
    return client


def test_upload_form_shows_type_tiles_and_speaker_preview(app):
    page = app.get(reverse("upload")).content.decode()
    assert 'value="MEETING"' in page and 'value="CLASS"' in page and "Research interviews" in page
    import json
    import re

    info = json.loads(re.search(r'<script id="type-info" type="application/json">(.*?)</script>', page, re.S).group(1))
    assert info["MEETING"] == {"lead": "সভাপতি", "numbered": "অংশগ্রহণকারী", "one": "", "group": "session",
                               "details": "Meeting details"}
    assert info["CLASS"]["numbered"] == "শিক্ষার্থী" and info["IDI"]["details"] == "Respondent profile"


def test_open_gaps_follow_the_segments():
    job = Job.objects.create(user=local_user(), title="x", status="done", consent_confirmed=True,
                             segments=[{"start": 0.0, "end": 30.0, "speaker": "Gap", "bn": "", "gap": True},
                                       {"start": 40.0, "speaker": "Chair", "bn": "এক"}])
    assert job.open_gaps == 1 and job.list_state() == ("bad", "1 part to type")
    job.segments = job.segments[1:]
    job.save(update_fields=["segments"])
    job.refresh_from_db()
    assert job.open_gaps == 0 and job.list_state() == ("ok", "Ready")
    job.status, job.progress = "processing", 41
    assert job.list_state() == ("run", "Transcribing 41%") and job.list_state(stalled=True) == ("bad", "Stopped")


def test_list_shows_badges_and_states(app):
    u = local_user()
    Job.objects.create(user=u, title="Board meeting", interview_type="MEETING", status="processing", progress=41,
                       duration_seconds=4360, consent_confirmed=True)
    Job.objects.create(user=u, title="Lecture 4", interview_type="CLASS", status="done", duration_seconds=2890,
                       consent_confirmed=True, segments=[{"start": 0.0, "speaker": "Teacher", "bn": "আজ"}])
    page = app.get(reverse("dashboard")).content.decode()
    assert '<span class="li-badge ok" title="Class / lecture">CLS</span>' in page
    assert 'title="Meeting">MTG</span>' in page and "Stopped" in page  # not running in this test process
    data = app.get(reverse("desktop_jobs")).json()["jobs"]
    assert {j["text"] for j in data} == {"Ready", "Stopped"}


def test_list_dates_are_short():
    now = timezone.now()
    assert list_when(now) == timezone.localtime(now).strftime("%H:%M")
    assert list_when(now - dt.timedelta(days=3)) == timezone.localtime(now - dt.timedelta(days=3)).strftime("%a")
    old = timezone.make_aware(dt.datetime(2025, 3, 5, 10, 0))
    assert list_when(old) == "5 Mar 2025"
