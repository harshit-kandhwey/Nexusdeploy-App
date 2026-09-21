"""
D17: request-body schemas. The fields apply the validators in utils/validation.py, so what they
reject and the message they give are the ones the hand-written checks had.
"""

from datetime import timezone

import pytest

from src.schemas import BodySchema, load_body
from src.schemas.fields import Boolean, Choice, DateTime, Email, Integer, Password, Text, Username
from src.utils.validation import ValidationError


class Sample(BodySchema):
    title = Text(200, required=True)
    description = Text(50, non_empty=False, allow_null=True, strip=False, load_default="")
    status = Choice(("todo", "done"), load_default="todo")
    project_id = Integer(required=True)
    assignee_id = Integer(allow_null=True)
    due_date = DateTime(allow_null=True)
    active = Boolean()
    email = Email()
    username = Username()
    password = Password()


GOOD = {"title": "T", "project_id": 1}


def _load(app, body, partial=False, schema=Sample):
    with app.test_request_context(json=body):
        return load_body(schema, partial=partial)


def _error(app, body, **kwargs):
    with pytest.raises(ValidationError) as exc:
        _load(app, body, **kwargs)
    return exc.value


# ── the messages are the validators' ─────────────────────────────────────────


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("title", 5, "title must be a string"),
        ("title", None, "title must be a string"),
        ("title", "   ", "title must not be empty"),
        ("title", "x" * 201, "title must be at most 200 characters"),
        ("description", ["a"], "description must be a string"),
        ("description", "x" * 51, "description must be at most 50 characters"),
        ("status", "later", "Invalid status. Must be one of: todo, done"),
        ("project_id", True, "project_id must be an integer"),
        ("project_id", "abc", "project_id must be an integer"),
        ("project_id", None, "project_id must be an integer"),
        ("assignee_id", 1.9, "assignee_id must be an integer"),
        ("assignee_id", float("inf"), "assignee_id must be an integer"),
        ("assignee_id", float("nan"), "assignee_id must be an integer"),
        ("due_date", "tomorrow", "due_date must be a valid ISO-8601 datetime (e.g. 2026-01-31T14:30:00Z)"),
        ("due_date", 5, "due_date must be an ISO-8601 datetime string"),
        ("active", 1, "active must be a boolean"),
        ("active", "true", "active must be a boolean"),
        ("active", None, "active must be a boolean"),
        ("email", "nope", "email must be a valid address such as name@example.com"),
        ("username", "a", "username must be at least 3 characters"),
        ("password", "short", "Password must be at least 8 characters"),
        ("password", "x" * 73, "Password must be at most 72 bytes (bcrypt truncates beyond this)"),
    ],
)
def test_a_bad_value_gives_the_validators_message(app, field, value, message):
    error = _error(app, {**GOOD, field: value})

    assert error.message == message
    assert error.errors == {field: message}


def test_null_is_left_to_the_validator_not_refused_by_marshmallow(app):
    assert _error(app, {"title": None, "project_id": 1}).message == "title must be a string"


# ── what is accepted ─────────────────────────────────────────────────────────


def test_good_values_are_returned_cleaned_and_defaults_applied(app):
    data = _load(
        app, {"title": "  T  ", "project_id": "7", "due_date": "2026-01-31T14:30:00+02:00", "email": "A@X.com"}
    )

    assert data["title"] == "T" and data["project_id"] == 7
    assert data["email"] == "a@x.com"
    assert data["description"] == "" and data["status"] == "todo"
    assert data["due_date"].utcoffset() == timezone.utc.utcoffset(None) and data["due_date"].hour == 12


def test_text_options_are_honoured(app):
    data = _load(app, {**GOOD, "description": "  padded  "})
    assert data["description"] == "  padded  "  # strip=False keeps the text as sent

    assert _load(app, {**GOOD, "description": "   "})["description"] == "   "  # non_empty=False accepts blank

    assert _load(app, {**GOOD, "username": "Alice.B"})["username"] == "alice.b"


def test_a_whole_number_float_is_an_integer(app):
    assert _load(app, {"title": "T", "project_id": 2.0})["project_id"] == 2


def test_null_is_accepted_where_allowed_and_kept(app):
    data = _load(app, {**GOOD, "description": None, "assignee_id": None, "due_date": None})

    assert data["description"] is None and data["assignee_id"] is None and data["due_date"] is None


def test_unknown_fields_are_ignored(app):
    assert "role" not in _load(app, {**GOOD, "role": "admin", "is_admin": True})


def test_password_uses_the_configured_minimum(app):
    app.config["MIN_PASSWORD_LENGTH"] = 12

    assert _error(app, {**GOOD, "password": "elevenchars"}).message == "Password must be at least 12 characters"
    assert _load(app, {**GOOD, "password": "twelve chars"})["password"] == "twelve chars"


# ── missing and first errors ─────────────────────────────────────────────────


def test_every_missing_field_is_reported_at_once(app):
    error = _error(app, {})

    assert error.message == "Missing required fields: title, project_id"
    assert set(error.errors) == {"title", "project_id"}


def test_missing_is_reported_before_other_errors(app):
    error = _error(app, {"title": 5})

    assert error.message == "Missing required fields: project_id"
    assert error.errors["title"] == "title must be a string"


def test_with_several_bad_values_the_message_is_the_first_declared_and_the_map_has_all(app):
    error = _error(app, {"title": 5, "project_id": 1, "status": "later"})

    assert error.message == "title must be a string"
    assert set(error.errors) == {"title", "status"}


def test_partial_skips_absent_fields_but_still_checks_the_present_ones(app):
    assert "title" not in _load(app, {"status": "done"}, partial=True)
    assert _error(app, {"title": ""}, partial=True).message == "title must not be empty"


def test_partial_does_not_apply_defaults_for_absent_fields(app):
    """An update that omits `status` must not reset it to the default."""
    data = _load(app, {"title": "T"}, partial=True)

    assert "status" not in data and "description" not in data


# ── the body itself ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("body", [None, [], [1], "text", 5])
def test_a_body_that_is_not_an_object_is_refused(app, body):
    assert _error(app, body).message == "Request body must be a JSON object"


def test_a_missing_or_malformed_body_is_refused(app):
    with app.test_request_context(data="{not json", content_type="application/json"):
        with pytest.raises(ValidationError, match="must be a JSON object"):
            load_body(Sample)
    with app.test_request_context():
        with pytest.raises(ValidationError, match="must be a JSON object"):
            load_body(Sample)


# ── the 400 response ─────────────────────────────────────────────────────────


@pytest.fixture
def probe(app):
    @app.post("/__probe")
    def _probe():
        load_body(Sample)
        return {"ok": True}

    @app.post("/__plain")
    def _plain():
        raise ValidationError("plain failure")

    return app.test_client()


def test_a_failed_load_is_a_400_with_the_message_and_the_field_map(probe):
    r = probe.post("/__probe", json={"title": 5, "project_id": 1})

    assert r.status_code == 400
    assert r.json == {"error": "title must be a string", "errors": {"title": "title must be a string"}}


def test_a_good_body_passes_through(probe):
    assert probe.post("/__probe", json=GOOD).json == {"ok": True}


def test_a_validation_error_without_a_field_map_has_no_errors_key(probe):
    r = probe.post("/__plain")

    assert r.status_code == 400 and r.json == {"error": "plain failure"}
