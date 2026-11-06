import re
from decimal import Decimal

from .schemas import FIELDS
from .types import InvalidData


NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4,
                "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4}


def check_evidence(details, current):
    """Validate quotations and literal values; semantic labels are checked again by the reviewer."""
    text = current["subject"] + "\n" + current["body"]
    for field in FIELDS:
        value, quote = details[field], details["evidence"][field]
        if value is None:
            if quote is not None:
                raise InvalidData("Null fields must have null evidence")
            continue
        if quote is None or quote not in text:
            raise InvalidData("Evidence is not an exact current-email quotation")
        if field in ("reference", "product") and not re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", quote, re.I):
            raise InvalidData("Literal value absent from evidence")
        if field == "dates" and any(v not in quote for v in value):
            raise InvalidData("Date absent from evidence")
        if field == "quantities":
            numbers = {int(n) for n in re.findall(r"(?<![\w.$€£-])\d+(?![\w.-])", quote)}
            numbers.update(NUMBER_WORDS[w] for w in re.findall(r"\w+", quote.casefold()) if w in NUMBER_WORDS)
            if any(n not in numbers for n in value):
                raise InvalidData("Quantity absent from evidence")
        if field == "amounts":
            amounts = {Decimal(n.replace(",", ".")) for n in re.findall(r"(?<![\w.-])\d+(?:[.,]\d{1,2})?(?![\w.-])", quote)}
            for amount in value:
                if Decimal(amount["value"]) not in amounts:
                    raise InvalidData("Amount absent from evidence")
                symbols = {"USD": r"\$|\bUSD\b", "EUR": r"€|\bEUR\b", "GBP": r"£|\bGBP\b"}
                if amount["currency"] and not re.search(symbols[amount["currency"]], quote, re.I):
                    raise InvalidData("Currency absent from evidence")
