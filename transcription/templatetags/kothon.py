from django import template

from transcription.pipeline import format_timestamp

register = template.Library()


@register.filter
def hms(seconds):
    try:
        return format_timestamp(float(seconds))
    except (TypeError, ValueError):
        return ""


@register.filter
def bn_label(label):
    from transcription.report import bangla_label

    return bangla_label(label or "")


@register.filter
def is_lead(seg):
    """True for the interviewer / moderator turn, also after the speakers were renamed."""
    from transcription.report import is_lead as lead

    return lead(seg or {})


@register.filter
def ago(value):
    """'just now', '5 minutes ago', '3 days ago'."""
    from django.utils import timezone
    from django.utils.timesince import timesince

    if not value:
        return ""
    if (timezone.now() - value).total_seconds() < 60:
        return "just now"
    return f"{timesince(value).split(',')[0]} ago"


@register.filter
def list_when(value):
    """When a recording was added, as short as the list needs: 14:05 today, Mon this week, 26 Nov, 26 Nov 2025."""
    import datetime as dt

    from django.utils import timezone

    if not value:
        return ""
    local = timezone.localtime(value)
    today = timezone.localdate()
    if local.date() == today:
        return local.strftime("%H:%M")
    if today - local.date() < dt.timedelta(days=7):
        return local.strftime("%a")
    if local.year == today.year:
        return f"{local.day} {local:%b}"
    return f"{local.day} {local:%b %Y}"


@register.filter
def clean_diff(seg):
    """The verbatim text with the words left out of the clean version struck through (<del>)."""
    import difflib

    from django.utils.html import escape
    from django.utils.safestring import mark_safe

    from transcription.pipeline import _PUNCT

    verbatim = (seg.get("bn") or "").split()
    clean = (seg.get("bn_clean") or "").split()
    key = lambda w: w.strip(_PUNCT)  # noqa: E731 — "নিলে," and "নিলে" count as the same word
    out = []
    matcher = difflib.SequenceMatcher(a=[key(w) for w in verbatim], b=[key(w) for w in clean], autojunk=False)
    for op, a1, a2, b1, b2 in matcher.get_opcodes():
        if op == "equal":
            out.append(escape(" ".join(clean[b1:b2])))
        if op in ("delete", "replace"):
            out.append(f"<del>{escape(' '.join(verbatim[a1:a2]))}</del>")
        if op in ("insert", "replace"):
            out.append(f"<ins>{escape(' '.join(clean[b1:b2]))}</ins>")
    return mark_safe(" ".join(x for x in out if x))
