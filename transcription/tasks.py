import logging

try:
    from celery import shared_task
except ImportError:  # desktop app: jobs run in a thread (runner.py), Celery is not installed
    def shared_task(*args, **kwargs):
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]
        return lambda func: func
from django.conf import settings
from django.core.mail import send_mail
from django.db.models import Q
from django.utils import timezone

from billing.services import refund_job

from . import gemini, pipeline, runner
from .models import Job

log = logging.getLogger(__name__)


def _update(job, **fields):
    for k, v in fields.items():
        setattr(job, k, v)
    job.save(update_fields=list(fields))


@shared_task(acks_late=True, max_retries=0, time_limit=60 * 60 * 6, soft_time_limit=60 * 60 * 6 - 60)
def process_job(job_id):
    job = Job.objects.select_related("user").filter(pk=job_id).first()
    if not job or job.status not in (Job.Status.QUEUED, Job.Status.PROCESSING, Job.Status.TRANSLATING,
                                     Job.Status.CLEANING):
        return
    if not job.has_audio:
        _update(job, status=Job.Status.FAILED, error="The audio file is no longer available.")
        refund_job(job)
        return

    _update(job, status=Job.Status.PROCESSING, started_at=timezone.now(), error="")

    def progress(pct, note):
        status = Job.Status.TRANSLATING if note.startswith("Translat") else Job.Status.PROCESSING
        _update(job, progress=pct, progress_note=note, status=status)

    try:
        with gemini.use_key(job.gemini_key_id):
            segments = pipeline.run(job, on_progress=progress)
    except gemini.BusyError as exc:
        if _schedule_auto_retry(job, exc):
            return
        _fail(job, exc)
        return
    except Exception as exc:  # any failure → refund and show a readable error
        log.exception("Job %s failed", job.pk)
        _update(job, status=Job.Status.FAILED, error=str(exc)[:2000], finished_at=timezone.now(),
                progress_note="Failed — minutes refunded")
        refund_job(job)
        _desktop_event(job, "failed")
        return

    _update(job, segments=segments, partial={}, live_segments=[], auto_retries=0, status=Job.Status.DONE, progress=100, progress_note="Ready",
            finished_at=timezone.now(),
            model_used=f"{settings.GEMINI_TRANSCRIBE_MODEL} / {settings.GEMINI_TRANSLATE_MODEL}")
    _notify_done(job)
    _desktop_event(job, "done")


AUTO_RETRY_ENABLED = True  # the folder command turns this off and waits in its own loop


def _schedule_auto_retry(job, exc):
    """Google is busy: wait a few minutes and try again by itself (finished parts are kept)."""
    if not AUTO_RETRY_ENABLED or job.auto_retries >= settings.AUTO_RETRY_LIMIT:
        return False
    minutes = settings.AUTO_RETRY_MINUTES
    at = timezone.localtime() + timezone.timedelta(minutes=minutes)
    done = len((job.partial or {}).get("chunks", {}))
    _update(job, status=Job.Status.QUEUED, auto_retries=job.auto_retries + 1,
            progress_note=f"Google is busy — trying again automatically at {at:%H:%M} "
                          f"(attempt {job.auto_retries + 2}; {done} part(s) already done)")
    runner.enqueue(job.pk, delay=minutes * 60)
    log.info("Job %s: Google busy, auto-retry in %s min (%s)", job.pk, minutes, exc)
    return True


def _fail(job, exc):
    _update(job, status=Job.Status.FAILED, error=str(exc)[:2000], finished_at=timezone.now(),
            progress_note="Failed — minutes refunded")
    refund_job(job)
    _desktop_event(job, "failed")


def _desktop_event(job, event):
    """Bell notification in the desktop app (does nothing on a server)."""
    if settings.DESKTOP:
        from desktop.notify import job_event

        job_event(job, event)


@shared_task(acks_late=True, max_retries=0, time_limit=60 * 60 * 2)
def translate_job(job_id):
    """Add an English translation to a job that was transcribed in Bangla only."""
    job = Job.objects.filter(pk=job_id).first()
    if not job or not job.segments:
        return
    _update(job, status=Job.Status.TRANSLATING, progress=80, progress_note="Translating to English", error="")
    try:
        with gemini.use_key(job.gemini_key_id):
            segments = pipeline.translate_segments(
                job.segments,
                on_progress=lambda d, t: _update(job, progress=80 + int(19 * d / t), progress_note=f"Translating ({d}/{t})"),
            )
    except Exception as exc:
        log.exception("Translation for job %s failed", job.pk)
        for s in job.segments:
            s["en"] = ""
        _update(job, segments=job.segments, status=Job.Status.DONE, progress=100, translate=False,
                progress_note="Ready", error=f"English translation failed: {str(exc)[:500]}")
        return
    _update(job, segments=segments, translate=True, status=Job.Status.DONE, progress=100, progress_note="Ready")
    _desktop_event(job, "translated")


@shared_task(acks_late=True, max_retries=0, time_limit=60 * 60 * 2)
def clean_job(job_id):
    """Make the clean verbatim version of a finished transcript (the verbatim text is kept)."""
    job = Job.objects.filter(pk=job_id).first()
    if not job or not job.segments:
        return
    _update(job, status=Job.Status.CLEANING, progress=80, progress_note="Making the clean version", error="")
    try:
        with gemini.use_key(job.gemini_key_id):
            segments = pipeline.clean_segments(
                job.segments,
                on_progress=lambda d, t: _update(job, progress=80 + int(19 * d / t),
                                                 progress_note=f"Making the clean version ({d}/{t})"),
            )
    except Exception as exc:
        log.exception("Clean version for job %s failed", job.pk)
        job.refresh_from_db()
        for s in job.segments:
            s.pop("bn_clean", None)
        _update(job, segments=job.segments, status=Job.Status.DONE, progress=100, progress_note="Ready",
                error=f"The clean version could not be made: {str(exc)[:500]}")
        return
    _update(job, segments=segments, style=Job.Style.CLEAN, status=Job.Status.DONE, progress=100, progress_note="Ready")
    _desktop_event(job, "cleaned")


@shared_task(acks_late=True, max_retries=0, time_limit=60 * 30)
def summarize_job(job_id):
    """Make the AI summary, themes and key quotes of a finished transcript (job.summary)."""
    job = Job.objects.filter(pk=job_id).first()
    if not job or not job.segments:
        return
    lang = (job.summary or {}).get("lang", "bn")
    segs = [{"i": i, "speaker": s["speaker"], "bn": s.get("bn", "")}
            for i, s in enumerate(job.segments) if not s.get("gap") and s.get("bn")]
    try:
        with gemini.use_key(job.gemini_key_id):
            data = gemini.summarise(segs, job.get_interview_type_display(), lang)
    except Exception as exc:
        log.exception("Summary for job %s failed", job.pk)
        job.refresh_from_db()
        job.summary = dict(job.summary or {}, state="failed", error=str(exc)[:400])
        job.save(update_fields=["summary"])
        return
    job.refresh_from_db()
    quotes = []
    for q in data.get("quotes", [])[:8]:
        i, text = q.get("i"), (q.get("quote") or "").strip().strip('"“”')
        if not isinstance(i, int) or not 0 <= i < len(job.segments) or job.segments[i].get("gap"):
            continue
        seg = job.segments[i]
        if not text or text not in seg.get("bn", ""):
            continue  # only quotes that really are in the transcript
        quotes.append({"i": i, "text": text, "speaker": seg["speaker"], "start": seg["start"],
                       "en": seg.get("en", "") if len(text) > 0.7 * len(seg.get("bn", "")) else ""})
    job.summary = {"state": "done", "lang": lang, "made": timezone.now().isoformat(timespec="seconds"),
                   "points": [p.strip() for p in data.get("points", []) if p.strip()][:10],
                   "themes": [t.strip() for t in data.get("themes", []) if t.strip()][:10],
                   "quotes": quotes}
    job.save(update_fields=["summary"])


def _find_gap(job, start):
    for i, seg in enumerate(job.segments or []):
        if seg.get("gap") and abs(seg["start"] - start) < 0.05:
            return i, seg
    return None, None


@shared_task(acks_late=True, max_retries=0, time_limit=60 * 60)
def retry_gap(job_id, start):
    """Send one held-back stretch (plus a second on each side) to Gemini again and put what comes
    back in its place. Anything still held back stays marked."""
    import shutil
    import tempfile
    from pathlib import Path

    from . import audio

    job = Job.objects.filter(pk=job_id).first()
    if not job:
        return
    idx, gap = _find_gap(job, start)
    if gap is None:
        return
    if not job.has_audio:
        gap.pop("retrying", None)
        _update(job, segments=job.segments)
        return
    workdir = Path(tempfile.mkdtemp(prefix=f"gap{job.pk}_"))
    try:
        begin = max(0.0, gap["start"] - 1)
        end = min(job.duration_seconds, gap["end"] + 1)
        clip = workdir / "gap.mp3"
        result = audio._run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{begin:.2f}",
                             "-i", str(job.audio_path), "-t", f"{end - begin:.2f}", "-vn", "-ac", "1",
                             "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k", str(clip)], timeout=600)
        if result.returncode != 0 or not clip.exists():
            raise RuntimeError("ffmpeg could not cut this part of the audio")
        piece = audio.Chunk(path=clip, offset=begin, duration=end - begin)
        with gemini.use_key(job.gemini_key_id):
            new = pipeline.transcribe_chunk(job, piece, 1, 1, job.segments[:idx])
            if job.has_clean and any(not s.get("gap") for s in new):
                pipeline.clean_segments(new)
            if job.has_english and any(not s.get("gap") for s in new):
                pipeline.translate_segments(new)
        job.refresh_from_db()
        idx, gap = _find_gap(job, start)
        if gap is None:
            return
        job.segments[idx:idx + 1] = new
        job.segments = pipeline.merge_gaps(job.segments)
        _update(job, segments=job.segments, progress_note="Ready")
        if settings.DESKTOP:
            from desktop.notify import notify

            left = [s for s in new if s.get("gap")]
            notify("done" if not left else "failed",
                   f"“{job.title}”: missing part {'filled' if not left else 'still held back'}",
                   "The part was transcribed. Please check it against the audio." if not left else
                   "Gemini still would not write this part. Listen to it and type it on the transcript page.",
                   job.get_absolute_url(), key=f"gap:{job.pk}:{start}:{timezone.now().timestamp():.0f}")
    except Exception:
        log.exception("Retrying the gap at %s in job %s failed", start, job_id)
        job.refresh_from_db()
        idx, gap = _find_gap(job, start)
        if gap is not None:
            gap.pop("retrying", None)
            _update(job, segments=job.segments)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _notify_done(job):
    if settings.EMAIL_BACKEND.endswith("console.EmailBackend"):
        return
    send_mail(
        f"[{settings.SITE_NAME}] Your transcript is ready: {job.title}",
        f"Hello,\n\nThe transcript for '{job.title}' is ready to download from your dashboard.\n",
        settings.DEFAULT_FROM_EMAIL,
        [job.user.email],
        fail_silently=True,
    )


@shared_task
def purge_expired_audio():
    """Delete audio whose retention period has passed (transcripts are kept)."""
    now = timezone.now()
    due = Job.objects.filter(audio_deleted_at__isnull=True, audio_delete_after__lte=now).exclude(audio_relpath="")
    # don't pull audio out from under a running job unless it is badly overdue
    due = due.filter(Q(status__in=[Job.Status.DONE, Job.Status.FAILED]) |
                     Q(audio_delete_after__lte=now - timezone.timedelta(days=1)))
    count = 0
    for job in due:
        job.delete_audio()
        count += 1
    log.info("Purged audio for %s job(s)", count)
    return count
