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
def ago(value):
    """'just now', '5 minutes ago', '3 days ago'."""
    from django.utils import timezone
    from django.utils.timesince import timesince

    if not value:
        return ""
    if (timezone.now() - value).total_seconds() < 60:
        return "just now"
    return f"{timesince(value).split(',')[0]} ago"
