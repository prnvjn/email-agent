"""Demo subject matching, shared by Gmail search and local eligibility checks."""
import re


SUBJECT_RULES_VERSION = 2
SEARCH_OVERLAP_MS = 5 * 60 * 1000


def brand_subjects(prefix):
    compact = re.sub(r"[^a-z0-9]", "", prefix.casefold())
    return compact in ("northstar", "nordstar", "northstardemo", "nordstardemo")


def matches_demo_subject(subject, prefix):
    subject = " ".join(subject.split()).casefold()
    if brand_subjects(prefix):
        return re.search(r"\b(?:northstar|nordstar)\b", subject) is not None
    # Keep custom tags scoped while accepting ordinary email reply/forward prefixes.
    subject = re.sub(r"^(?:(?:re|fw|fwd)\s*:\s*)+", "", subject, flags=re.I)
    return subject.startswith(" ".join(prefix.split()).casefold())


def subject_search(prefix):
    if brand_subjects(prefix):
        return '{subject:"nordstar" subject:"northstar"}'
    escaped = prefix.replace("\\", "\\\\").replace('"', '\\"')
    return 'subject:"' + escaped + '"'
