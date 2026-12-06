"""Amounts in words for bills, in the South Asian way (thousand, lakh, crore):
6000 → "Six thousand Taka only", 125050.5 → "One lakh twenty-five thousand fifty Taka and fifty paisa only"."""
from decimal import ROUND_HALF_UP, Decimal

ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
        "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _below_100(n):
    if n < 20:
        return ONES[n]
    return TENS[n // 10] + (f"-{ONES[n % 10]}" if n % 10 else "")


def _below_1000(n):
    hundreds, rest = divmod(n, 100)
    parts = []
    if hundreds:
        parts.append(f"{ONES[hundreds]} hundred")
    if rest:
        parts.append(_below_100(rest))
    return " ".join(parts)


def number_in_words(n):
    n = int(n)
    if n == 0:
        return "zero"
    parts = []
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, n = divmod(n, 1000)
    if crore:
        parts.append(f"{number_in_words(crore)} crore")
    if lakh:
        parts.append(f"{_below_100(lakh)} lakh")
    if thousand:
        parts.append(f"{_below_100(thousand)} thousand")
    if n:
        parts.append(_below_1000(n))
    return " ".join(parts)


def taka_in_words(amount):
    amount = Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    taka = int(amount)
    paisa = int((amount - taka) * 100)
    text = f"{number_in_words(taka)} Taka"
    if paisa:
        text += f" and {number_in_words(paisa)} paisa"
    text += " only"
    return text[0].upper() + text[1:]
