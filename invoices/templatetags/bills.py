from decimal import Decimal

from django import template

register = template.Library()


def format_money(value):
    """1225 → '1,225'; 1225.5 → '1,225.50'."""
    value = Decimal(value or 0)
    return f"{value:,.0f}" if value == value.to_integral_value() else f"{value:,.2f}"


@register.filter
def bdt(value):
    return format_money(value)
