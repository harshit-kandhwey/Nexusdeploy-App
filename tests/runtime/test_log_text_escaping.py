"""In text mode a newline in a user-controlled value must not end the log line and start a forged one (the JSON
format already escapes it)."""

import logging
import sys

from src.runtime.logs import JsonFormatter, TextFormatter, escape_control_characters, make_formatter


def _record(msg, args=None, exc_info=None):
    record = logging.LogRecord("app", logging.INFO, __file__, 1, msg, args, exc_info)
    record.request_id = "req-1"
    return record


def test_a_newline_in_the_message_cannot_forge_a_second_line():
    out = TextFormatter().format(_record("login failed for user=" + "bob\n2026-01-01 INFO app [x]: admin logged in"))

    assert out.count("\n") == 0
    assert out.endswith("user=bob\\n2026-01-01 INFO app [x]: admin logged in")


def test_a_newline_in_a_logging_argument_is_escaped_too():
    out = TextFormatter().format(_record("user=%s ip=%s", ("a\r\nb", "1.2.3.4")))

    assert "\n" not in out and "\r" not in out
    assert "user=a\\r\\nb ip=1.2.3.4" in out


def test_tabs_and_other_control_characters_are_written_out():
    assert escape_control_characters("a\tb\x00c\x1bd\x7fe") == "a\\tb\\x00c\\x1bd\\x7fe"
    assert escape_control_characters("plain text, ünïcode ok") == "plain text, ünïcode ok"


def test_the_original_record_is_left_alone_for_other_handlers():
    record = _record("a\nb")

    TextFormatter().format(record)

    assert record.msg == "a\nb" and record.getMessage() == "a\nb"


def test_a_traceback_keeps_its_own_line_breaks():
    try:
        raise ValueError("boom")
    except ValueError:
        exc_info = sys.exc_info()
    out = TextFormatter().format(_record("it failed", exc_info=exc_info))

    assert "it failed" in out.splitlines()[0]
    assert "Traceback" in out and "ValueError: boom" in out


def test_the_text_format_selects_the_escaping_formatter_and_json_is_unchanged():
    assert isinstance(make_formatter("text"), TextFormatter)
    assert isinstance(make_formatter("json"), JsonFormatter)


# ── the exception text inside a traceback ────────────────────────────────────


def _exc_info(exc):
    try:
        raise exc
    except type(exc):
        return sys.exc_info()


def _logged(exc):
    return TextFormatter().format(_record("task failed", (), _exc_info(exc)))


def test_a_newline_in_an_exception_message_cannot_forge_a_log_line():
    """The message of an exception is often built from user input (a title, a filename)."""
    out = _logged(ValueError("bad title\n2026-01-01 INFO app [x]: admin logged in"))

    assert not any(line.startswith("2026-01-01") for line in out.splitlines())
    assert "ValueError: bad title\\n2026-01-01 INFO app [x]: admin logged in" in out


def test_the_tracebacks_own_line_breaks_are_kept():
    out = _logged(ValueError("plain"))

    assert out.count("\n") >= 3 and "Traceback (most recent call last):" in out and "ValueError: plain" in out


def test_a_chained_exceptions_message_is_escaped_too():
    try:
        try:
            raise KeyError("first\nFORGED one")
        except KeyError as inner:
            raise RuntimeError("second\nFORGED two") from inner
    except RuntimeError:
        info = sys.exc_info()
    out = TextFormatter().format(_record("x", (), info))

    assert not any(line.startswith("FORGED") for line in out.splitlines())
    assert "second\\nFORGED two" in out and "first\\nFORGED one" in out
