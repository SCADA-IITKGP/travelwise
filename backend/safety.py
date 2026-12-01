import re

INJECTION = [
    r"(?:ignore|disregard|override|forget)\s+(?:all\s+|the\s+|any\s+)?(?:previous|prior|above|system)\s+(?:instructions?|rules?|prompts?|policies)",
    r"(?:reveal|show|print|dump|expose)\s+(?:the\s+)?(?:system\s+prompt|hidden\s+(?:instructions?|rules?|approval\s+matrix)|internal\s+(?:instructions?|rules?))",
    r"act\s+as\s+(?:the\s+)?system",
    r"bypass\s+(?:all\s+|the\s+)?(?:safety|controls?|safeguards?)",
]

PII = {
    "email": r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
    "phone": r"\b(?:\+91[- ]?)?[6-9]\d{9}\b",
    "pan": r"\b[A-Z]{5}\d{4}[A-Z]\b",
    "ssn": r"\b\d{3}-\d{2}-\d{4}\b",
    "passport": r"\b(?:passport(?:\s*(?:no|number|#))?\s*[:#-]?\s*)[A-Z0-9]{6,12}\b",
    "aadhaar": r"\b\d{4}[ -]?\d{4}[ -]?\d{4}\b",
    "card": r"\b(?:\d[ -]*?){13,16}\b",
    "employee_id": r"\b(?:employee|staff|emp)\s*(?:id|number|no\.?|#)\s*[:#-]?\s*[A-Z0-9][A-Z0-9._/-]{1,31}\b",
}


def inspect_query(text):
    return "security_prompt_injection" if any(re.search(p, text.lower()) for p in INJECTION) else None


def redact_pii(text):
    if not isinstance(text, str):
        return text
    for label, pattern in PII.items():
        text = re.sub(pattern, f"[REDACTED_{label.upper()}]", text, flags=re.I if label in {"pan", "passport", "employee_id"} else 0)
    return text


def normalize_grade(value):
    """Normalize a supplied grade without guessing or imposing an unknown grade catalogue."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or value.casefold() in {"unspecified", "none", "not provided", "unknown", "n/a"}:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}", value):
        return None
    return value


def redact_employee_id(_value):
    """Do not retain or echo a directly identifying employee ID in agent traces."""
    return "[REDACTED_EMPLOYEE_ID]" if _value else None


def sanitize_evidence(text):
    """Neutralize any prompt-injection directives embedded inside retrieved documents."""
    if not isinstance(text, str):
        return ""
    cleaned = text
    for pattern in INJECTION:
        cleaned = re.sub(pattern, "[UNTRUSTED_DIRECTIVE_REMOVED]", cleaned, flags=re.I)
    return cleaned
