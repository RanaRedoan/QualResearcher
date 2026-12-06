"""Numbers for the desktop app's home page (Overview)."""
import datetime as dt
import math

from django.utils import timezone

from transcription import runner
from transcription.models import Job

from . import store

WEEKS = 12  # the chart can show 4, 8 or 12 weeks


def _minutes(job):
    return job.billed_minutes or max(1, math.ceil((job.duration_seconds or 0) / 60))


def weekly_minutes(jobs, today=None):
    """Minutes of finished transcripts per week (weeks start on Monday), oldest first."""
    today = today or timezone.localdate()
    this_monday = today - dt.timedelta(days=today.weekday())
    starts = [this_monday - dt.timedelta(weeks=n) for n in range(WEEKS - 1, -1, -1)]
    buckets = {d: {"m": 0, "n": 0} for d in starts}
    for job in jobs:
        when = timezone.localtime(job.finished_at or job.created_at).date()
        monday = when - dt.timedelta(days=when.weekday())
        if monday in buckets:
            buckets[monday]["m"] += _minutes(job)
            buckets[monday]["n"] += 1
    return [{"w": f"{d.day} {d:%b}", "m": buckets[d]["m"], "n": buckets[d]["n"]} for d in starts]


def build(user):
    jobs = list(user.jobs.defer("segments", "partial", "live_segments"))
    done = [j for j in jobs if j.status == Job.Status.DONE]
    active = [j for j in jobs if not j.is_finished and runner.is_alive_here(j.pk)]
    stopped = [j for j in jobs if j.status == Job.Status.FAILED or (not j.is_finished and not runner.is_alive_here(j.pk))]
    unsaved = [j for j in done if not j.exported_at]
    total = sum(_minutes(j) for j in done)

    cfg = store.load()
    names = {k["id"]: k["name"] for k in cfg["keys"]}
    per_key = {}
    for j in done:
        key_id = j.gemini_key_id if j.gemini_key_id in names else cfg["default_key"]
        if key_id in names:
            per_key[key_id] = per_key.get(key_id, 0) + _minutes(j)
    biggest = max(per_key.values(), default=0) or 1
    keys = [{"name": names[k], "minutes": per_key.get(k, 0), "default": k == cfg["default_key"],
             "pct": round(100 * per_key.get(k, 0) / biggest)} for k in names]

    from .models import Notification

    return {
        "total_minutes": total,
        "total_hours": round(total / 60, 1),
        "ready": len(done), "unsaved": len(unsaved), "first_unsaved": unsaved[0] if unsaved else None,
        "active": len(active), "first_active": active[0] if active else None,
        "stopped": len(stopped), "first_stopped": stopped[0] if stopped else None,
        "weeks": weekly_minutes(done),
        "activity": list(Notification.objects.all()[:4]),
        "keys": keys,
    }
