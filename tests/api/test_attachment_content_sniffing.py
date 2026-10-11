"""An upload's declared type must match its bytes. Without this, a file declared as a PDF can be an
HTML page or a script, and the download serves whatever the declaration says."""

import io
from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User
from src.utils.validation import content_matches_type

DELAY = "src.tasks.scan_tasks.scan_attachment.delay"
HTML = b"<html><script>alert(1)</script></html>"


@pytest.fixture
def task_id(app, auth_headers):
    with app.app_context():
        team = Team.query.first()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        creator = User.query.filter_by(username="testuser").first()
        task = Task(title="T", project_id=project.id, creator_id=creator.id)
        db.session.add(task)
        db.session.commit()
        return task.id


def _upload(client, task_id, headers, filename, content_type, content):
    return client.post(
        f"/api/v1/tasks/{task_id}/attachments",
        data={"file": (io.BytesIO(content), filename, content_type)},
        headers=headers,
        content_type="multipart/form-data",
    )


@pytest.mark.parametrize(
    "content_type, content",
    [
        ("application/pdf", b"%PDF-1.7 real"),
        ("image/png", b"\x89PNG\r\n\x1a\n rest"),
        ("image/jpeg", b"\xff\xd8\xff\xe0 rest"),
        ("image/gif", b"GIF89a rest"),
        ("image/webp", b"RIFF\x00\x00\x00\x00WEBPVP8 rest"),
        ("text/plain", "plain text, with unicode é".encode("utf-8")),
        ("text/csv", b"a,b,c\n1,2,3\n"),
        ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"PK\x03\x04 rest"),
        ("application/msword", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 rest"),
    ],
)
def test_matching_content_is_accepted(client, auth_headers, task_id, content_type, content):
    with patch(DELAY):
        r = _upload(client, task_id, auth_headers, "f", content_type, content)
    assert r.status_code == 201, r.get_json()


def test_html_declared_as_a_pdf_is_refused(client, auth_headers, task_id):
    with patch(DELAY) as delay:
        r = _upload(client, task_id, auth_headers, "report.pdf", "application/pdf", HTML)
    assert r.status_code == 400
    assert "does not match its declared type" in r.get_json()["error"]
    delay.assert_not_called()


def test_binary_declared_as_plain_text_is_refused(client, auth_headers, task_id):
    with patch(DELAY):
        r = _upload(client, task_id, auth_headers, "notes.txt", "text/plain", b"\x89PNG\r\n\x1a\n\x00\x01")
    assert r.status_code == 400


@pytest.mark.parametrize("content", [b"", b"\x00\x00binary"])
def test_empty_or_nul_text_is_refused(content):
    assert content_matches_type("text/plain", content) is False


def test_content_matches_type_rejects_an_unknown_declared_type():
    assert content_matches_type("application/x-msdownload", b"MZ\x90\x00") is False


# ── a container format needs its own marker, and text may only be cut off, never wrong ───────────────────


@pytest.mark.parametrize(
    "head",
    [
        b"RIFF\x24\x00\x00\x00WAVEfmt ",  # a WAV
        b"RIFF\x24\x00\x00\x00AVI LIST",  # an AVI
        b"RIFF\x00\x00\x00\x00",  # RIFF and nothing after
        b"RIFF",
    ],
)
def test_a_riff_file_that_is_not_webp_is_refused_as_image_webp(head):
    assert content_matches_type("image/webp", head) is False


def test_a_real_webp_is_accepted():
    assert content_matches_type("image/webp", b"RIFF\x24\x00\x00\x00WEBPVP8 rest") is True


@pytest.mark.parametrize("content", [b"\xff", b"abc\xff", b"\xfe\xff", b"ok \xc3\x28", b"\x80text", b"\xe2\x82\x28"])
def test_text_with_an_invalid_byte_is_refused_wherever_it_sits(content):
    """A lone 0xFF at the end used to pass, because anything in the last three bytes was waved through."""
    assert content_matches_type("text/plain", content) is False


@pytest.mark.parametrize("content", [b"caf\xc3", b"price \xe2\x82", b"\xf0\x9f\x98", b"euro \xe2"])
def test_text_cut_in_the_middle_of_a_character_is_accepted(content):
    """The sample is the first 8192 bytes of the file, so it can end half way through a character."""
    assert content_matches_type("text/plain", content) is True


def test_complete_unicode_text_is_accepted():
    assert content_matches_type("text/csv", "naïve,€,😀\n".encode("utf-8")) is True
