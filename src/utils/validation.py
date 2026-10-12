"""
Request-validation helpers.

These exist to keep unvalidated request data from reaching SQLAlchemy, where a
bad value surfaces as a database error and a 500 rather than a 400. Every helper
returns the parsed value or raises ValidationError, which the API layer converts
into a clean JSON error response.
"""

import codecs
import re
from datetime import datetime, timezone

# Allowed values, mirroring the columns they guard (see models/task.py and
# models/project.py). Kept here so the API layer is the single place that
# rejects an unknown value — the DB columns are plain strings and would
# happily store anything.
TASK_STATUSES = ("todo", "in_progress", "in_review", "done")
# G4 status workflow: which transitions PUT /tasks/{id} accepts. Forward one step, back one
# step for a correction, or reopen from done -- not an arbitrary jump (todo -> done, or
# done -> todo). Only checked on update; creation may start a task at any status (e.g.
# importing already-finished work), which is a deliberate, documented scope line.
TASK_STATUS_TRANSITIONS = {
    "todo": {"in_progress"},
    "in_progress": {"todo", "in_review"},
    "in_review": {"in_progress", "done"},
    "done": {"in_progress"},
}
TASK_PRIORITIES = ("low", "medium", "high", "critical")
PROJECT_STATUSES = ("active", "archived", "on_hold")
TEAM_STATUSES = ("active", "archived")
USER_ROLES = ("admin", "manager", "developer")

# Event types a Notification row or an outbound email can be about.
NOTIFICATION_EVENT_TYPES = ("task_assigned", "comment_added", "task_due_soon", "task_overdue", "mention")

# An attachment is quarantined at "pending" until the scan task sets it to "clean"
# or "infected"; "error" means the scan itself failed (transient backend issue),
# distinct from "infected" (the file itself is the problem). Only "clean" is
# downloadable.
SCAN_STATUSES = ("pending", "clean", "infected", "error")

# Task labels (G4). Free-form, not a fixed vocabulary (unlike status/priority): a project's
# labels vary by team, so there is nothing to validate against except shape and size.
LABEL_MAX_LENGTH = 50
LABELS_MAX_COUNT = 20
ATTACHMENT_MAX_BYTES = 25 * 1024 * 1024
# A conservative allow-list: common office documents and images. Executables,
# scripts and archives are deliberately excluded even before the scan runs.
# Leading bytes that every file of a binary type starts with. Text types have no signature: they must be
# valid UTF-8 without NUL bytes, which rejects a binary or HTML-as-script upload declared as plain text.
_ATTACHMENT_SIGNATURES = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    # RIFF is shared with WAV and AVI; a WebP has WEBP at bytes 8 to 12 (checked in content_matches_type).
    "image/webp": (b"RIFF",),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (b"PK\x03\x04",),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": (b"PK\x03\x04",),
    "application/msword": (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",),
    "application/vnd.ms-excel": (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",),
}
_ATTACHMENT_TEXT_TYPES = ("text/plain", "text/csv")


def content_matches_type(declared_type, head):
    """True when the first bytes of an upload fit its declared type. ``head`` is the start of the file."""
    if not head:
        return False
    if declared_type in _ATTACHMENT_TEXT_TYPES:
        if b"\x00" in head:
            return False
        try:
            # An incremental decoder tolerates a character cut off at the end of the sample (it is the first 8192
            # bytes of a file) and still raises on an invalid byte anywhere, the last three bytes included.
            codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
        except UnicodeDecodeError:
            return False
        return True
    signatures = _ATTACHMENT_SIGNATURES.get(declared_type)
    if signatures is None:
        return False
    if not any(head.startswith(sig) for sig in signatures):
        return False
    if declared_type == "image/webp":
        return head[8:12] == b"WEBP"
    return True


ATTACHMENT_ALLOWED_MIME_TYPES = (
    "application/pdf",
    "text/plain",
    "text/csv",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
)


class ValidationError(Exception):
    """
    Raised when request data fails validation. Carries the client-facing message and, when
    a schema produced it, a map of field name to message.
    """

    def __init__(self, message, errors=None):
        super().__init__(message)
        self.message = message
        self.errors = errors


def read_json(request):
    """
    The parsed JSON body, or None when there is none or it cannot be parsed.

    get_json(silent=True) turns a ValueError into None, but the JSON decoder raises RecursionError for a body
    nested past the interpreter's limit (a few hundred kilobytes of "[" is enough), and that is a 500 on a route
    anyone can reach. Such a body is treated as malformed, like any other.
    """
    try:
        return request.get_json(silent=True)
    except RecursionError:
        return None


def get_json_body(request, required=False):
    """
    Return the parsed JSON body as a dict.

    A body of `null`, a bare list, or malformed JSON all parse to something that
    is not a dict — and `"key" in data` then raises TypeError, producing a 500.
    silent=True keeps a malformed body from raising before we can check it.
    """
    data = read_json(request)

    if data is None:
        if required:
            raise ValidationError("Request body must be a JSON object")
        return {}

    if not isinstance(data, dict):
        raise ValidationError("Request body must be a JSON object")

    return data


# Length limits. They equal the String columns they guard (models/*.py); on PostgreSQL
# a longer value is a DataError and a 500, and SQLite would store it silently.
TITLE_MAX = 200  # tasks.title
PROJECT_NAME_MAX = 200  # projects.name
TEAM_NAME_MAX = 100  # teams.name
FULL_NAME_MAX = 200  # users.full_name
# Text columns have no database limit; these keep one field from being a megabyte.
DESCRIPTION_MAX = 10000
COMMENT_MAX = 10000
TIME_ENTRY_NOTE_MAX = 500  # time_entries.note

# G4 time tracking: a single entry is capped at 24h -- a sanity bound against a fat-fingered
# value (24000 instead of 240), not a claim about how long a task may legitimately take;
# several entries accumulate for that. See services/analytics.py's cycle-time neighbour for
# the same "one metric per slice" scoping.
TIME_ENTRY_MINUTES_MAX = 1440


_CONTROL_CHARACTERS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# A label is a short tag, not prose: tab, newline and carriage return are refused too.
_LABEL_CONTROL_CHARACTERS = re.compile("[\x00-\x1f\x7f]")


def has_control_characters(text):
    """True when `text` holds a C0 control character other than tab, newline and carriage return, or DEL."""
    return bool(_CONTROL_CHARACTERS.search(text))


def validate_text(value, field, max_length, required=True, allow_null=False, strip=True):
    """
    Validate a free-text field and return the value to store.

    Rejects anything that is not a string (a list or dict otherwise reaches the
    database as a driver error and a 500; a number or boolean would be stored as
    text), empty or whitespace-only text when `required`, and text longer than
    `max_length`. `strip` also trims the stored value.
    """
    if value is None and allow_null:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    if has_control_characters(value):
        # NUL makes PostgreSQL refuse the whole statement (a 500); the other control characters are
        # never typed text. Tab, newline and carriage return stay, so multi-line text is fine.
        raise ValidationError(f"{field} must not contain control characters")
    if required and not value.strip():
        raise ValidationError(f"{field} must not be empty")
    text = value.strip() if strip else value
    if len(text) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters")
    return text


EMAIL_MAX = 120  # users.email
USERNAME_MIN = 3
USERNAME_MAX = 50  # the column is 80; registration is stricter
LOGIN_NAME_MAX = 80  # the column: a longer name cannot belong to an account
LOGIN_PASSWORD_MAX = 1024  # far past bcrypt's 72 bytes; stops a megabyte string being encoded for nothing
# ASCII only: a Cyrillic "а" or a zero-width character would otherwise register as an
# account that looks identical to an existing one.
_USERNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")


# What erasing a user writes in place of their name and address (api/v1/users.py). Nobody may register them: a
# registration holding "erased-user-7" would make erasing user 7 a unique-index violation.
ERASED_EMAIL_DOMAIN = "erased.invalid"
_ERASED_USERNAME = re.compile(r"^erased-user-[0-9]+$")


def validate_username(value):
    """Return the lowercased username, or raise. Identifiers are stored lowercase."""
    username = validate_text(value, "username", USERNAME_MAX)
    if len(username) < USERNAME_MIN:
        raise ValidationError(f"username must be at least {USERNAME_MIN} characters")
    if not _USERNAME.match(username):
        raise ValidationError(
            "username may only contain letters, digits, '.', '_' and '-', and must start with a letter or digit"
        )
    if _ERASED_USERNAME.match(username.lower()):
        raise ValidationError("username is reserved")
    return username.lower()


def looks_like_username(value):
    """True when `value` has the shape of a user name (letters, digits, '.', '_', '-'), whatever its length."""
    return isinstance(value, str) and bool(_USERNAME.match(value.strip()))


def validate_email(value):
    """Return the lowercased email address, or raise."""
    email = validate_text(value, "email", EMAIL_MAX)
    if not _EMAIL.match(email) or ".." in email:
        raise ValidationError("email must be a valid address such as name@example.com")
    if email.lower().endswith("@" + ERASED_EMAIL_DOMAIN):
        raise ValidationError("email must be a valid address such as name@example.com")
    return email.lower()


def validate_labels(value, field):
    """
    A list of short label strings: each trimmed, non-empty, at most LABEL_MAX_LENGTH characters;
    at most LABELS_MAX_COUNT labels; duplicates (case-insensitive) collapsed to the first
    spelling seen, so "Bug" and "bug" in the same list do not become two labels that only
    differ by case. Order is preserved. null is treated as an empty list (clearing labels).
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValidationError(f"{field} must be a list of strings")
    if len(value) > LABELS_MAX_COUNT:
        raise ValidationError(f"{field} must have at most {LABELS_MAX_COUNT} labels")

    seen_lower = set()
    labels = []
    for item in value:
        if not isinstance(item, str):
            raise ValidationError(f"{field} must be a list of strings")
        if _LABEL_CONTROL_CHARACTERS.search(item):
            # Stricter than validate_text: NUL is a database error, and a label (a short tag) is one line, so
            # tab, newline and carriage return are refused as well.
            raise ValidationError(f"{field} labels must not contain control characters")
        label = item.strip()
        if not label:
            raise ValidationError(f"{field} must not contain empty labels")
        if len(label) > LABEL_MAX_LENGTH:
            raise ValidationError(f"{field} labels must be at most {LABEL_MAX_LENGTH} characters")
        lowered = label.lower()
        if lowered in seen_lower:
            continue
        seen_lower.add(lowered)
        labels.append(label)
    return labels


def validate_choice(value, allowed, field):
    """Raise unless value is one of `allowed`."""
    if value not in allowed:
        raise ValidationError(f'Invalid {field}. Must be one of: {", ".join(allowed)}')
    return value


INT64_LIMIT = 2**63
_ASCII_INTEGER = re.compile(r"[+-]?[0-9]+", re.ASCII)


def parse_int(value, field):
    """
    Coerce to int or raise. Booleans are rejected (bool is an int subclass in Python), and so are
    floats with a fractional part or no finite value: int() would truncate 1.9 to 1, and 1e999
    (JSON parses it to infinity) would raise OverflowError, a 500.
    """
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValidationError(f"{field} must be an integer")
    if isinstance(value, str) and not _ASCII_INTEGER.fullmatch(value.strip()):
        # int() also accepts "\u0661\u0662" (Arabic-Indic digits), "1_0" and similar: not what a client means.
        raise ValidationError(f"{field} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field} must be an integer") from exc
    if not -INT64_LIMIT <= parsed < INT64_LIMIT:
        # Past a bigint the database rejects the value (SQLite raises OverflowError): a 500 either way.
        raise ValidationError(f"{field} is out of range")
    return parsed


def parse_datetime(value, field):
    """
    Parse an ISO-8601 datetime or raise.

    datetime.fromisoformat raises ValueError on anything it cannot parse, which
    is a 500 if it escapes the request handler.
    """
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be an ISO-8601 datetime string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(f"{field} must be a valid ISO-8601 datetime (e.g. 2026-01-31T14:30:00Z)") from exc
    # A value without an offset is taken to be UTC; one with an offset is converted to UTC.
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def resolve_entity(session, model, entity_id, field):
    """
    Load a referenced row or raise.

    Without this the bad id reaches the database as a foreign-key violation:
    an IntegrityError, a 500, and a poisoned session — instead of a 400 naming
    the offending field.
    """
    parsed_id = parse_int(entity_id, field)
    entity = session.get(model, parsed_id)
    if entity is None:
        raise ValidationError(f"{field} {parsed_id} does not exist")
    return entity


_UNSAFE_KEY_CHARACTERS = re.compile("[^A-Za-z0-9._-]")
STORAGE_NAME_MAX = 100


def storage_name(filename):
    """
    A filename safe to put in a storage key: ASCII letters, digits, dot, underscore and hyphen only,
    no leading dot, at most STORAGE_NAME_MAX characters, never empty. The client's own name stays in
    the database for display and download; the key never carries a path, a separator or a control
    character, whatever each storage backend would make of them.
    """
    cleaned = _UNSAFE_KEY_CHARACTERS.sub("_", filename).lstrip(".")
    return cleaned[:STORAGE_NAME_MAX] or "file"


def validate_minutes(value, field):
    """A time entry's duration: a positive integer, capped at TIME_ENTRY_MINUTES_MAX."""
    parsed = parse_int(value, field)
    if parsed < 1:
        raise ValidationError(f"{field} must be at least 1")
    if parsed > TIME_ENTRY_MINUTES_MAX:
        raise ValidationError(f"{field} cannot exceed {TIME_ENTRY_MINUTES_MAX}")
    return parsed


def validate_status_transition(old_status, new_status):
    """A no-op (old == new) is always allowed; otherwise the move must be in
    TASK_STATUS_TRANSITIONS[old_status]."""
    if old_status == new_status:
        return
    if new_status not in TASK_STATUS_TRANSITIONS.get(old_status, set()):
        raise ValidationError(f"cannot move a task from {old_status!r} to {new_status!r}")


def validate_password(password, min_length=12):
    """
    Validate a plaintext password.

    The 72-byte ceiling is bcrypt's: it silently truncates anything longer, so a
    128-character passphrase would really be its first 72 bytes. Rejecting the
    input is honest; accepting and truncating it is not. Length is measured in
    UTF-8 bytes because that is what bcrypt actually hashes.
    """
    if not isinstance(password, str):
        raise ValidationError("Password must be a string")

    if len(password) < min_length:
        raise ValidationError(f"Password must be at least {min_length} characters")

    if len(password.encode("utf-8")) > 72:
        raise ValidationError("Password must be at most 72 bytes (bcrypt truncates beyond this)")

    return password
