"""Validate scalar transport fields at the command boundary."""
import unicodedata
from runtime.errors import BusinessError

_MISSING = object()


def equivalent_revision(conn, table, reference, pinned_revision, current_revision, columns):
    """Return the newest row when a re-sign keeps every business column identical.

    A downstream record pins the revision it was published against. Re-signing the
    upstream reference with the same payload (a new revision, no field change) must
    not hide the downstream record. A real content change or withdrawal still does.
    """
    if pinned_revision == current_revision:
        return True
    if pinned_revision > current_revision:
        return False
    placeholders = ", ".join(["revision", *columns])
    rows = conn.execute(
        f"SELECT {placeholders} FROM {table} WHERE ref=? AND revision IN (?, ?)",
        (reference, pinned_revision, current_revision),
    ).fetchall()
    if len(rows) != 2:
        return False
    older, newest = sorted(rows, key=lambda row: row["revision"])
    return all(older[column] == newest[column] for column in columns)


def require_text(body, name, *, limit=400, default=_MISSING, allow_empty=False):
    value = body.get(name, default)
    if isinstance(value, str):
        normalized = unicodedata.normalize("NFC", value).strip()
        if (allow_empty or normalized) and len(normalized) <= limit and not any(
            unicodedata.category(ch) in {"Cc", "Cs"} for ch in normalized
        ):
            return normalized
    raise BusinessError(f"{name} expects text of at most {limit} characters", 400, code="invalid_field")


def require_int(body, name, lower, upper, *, default=_MISSING):
    value = body.get(name, default)
    if type(value) is int and lower <= value <= upper:
        return value
    raise BusinessError(f"{name} expects an integer from {lower} to {upper}", 400, code="invalid_field")


def require_bool(body, name):
    value = body.get(name, _MISSING)
    if type(value) is bool:
        return int(value)
    raise BusinessError(f"{name} expects a boolean", 400, code="invalid_field")
