import re
from decimal import Decimal


def explicit_refund_usd(text):
    """Fail-closed recognition of explicitly named refund amounts, not item prices.

    Unknown phrasing is reviewed by a human. No amount is inferred from a fee,
    original price, order total, or an unrelated monetary mention.
    """
    number = r"(\d+(?:[.,]\d{1,2})?)(?!\d|[.,]\d)"
    before = r"\b(?:refund|reimburse|reembolso|remboursement)\b\s*(?:(?:me|us|of|for|amount|is|de)\s+|[:=]\s*){0,3}"
    after = r"\s*(?:USD\s*)?(?:refund|reembolso|remboursement)\b"
    patterns = [before + r"\$\s*" + number,
                before + r"USD\s*" + number,
                before + number + r"\s*USD\b",
                r"\$\s*" + number + after,
                number + r"\s*USD\s*(?:refund|reembolso|remboursement)\b"]
    return {Decimal(value.replace(",", ".")) for pattern in patterns for value in re.findall(pattern, text, re.I)}
