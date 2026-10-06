"""Values a client controls that the database refuses: NUL and control characters in text, integers wider
than a bigint, and a page number so deep it overflows OFFSET. Each was a 500 on PostgreSQL."""

import pytest

from src.utils.pagination import MAX_PAGE, parse_pagination
from src.utils.validation import ValidationError, parse_int, validate_text


@pytest.mark.parametrize("bad", ["a\x00b", "\x00", "esc\x1b[31m", "bell\x07", "del\x7f", "form\x0cfeed"])
def test_text_with_control_characters_is_refused(bad):
    with pytest.raises(ValidationError, match="control characters"):
        validate_text(bad, "title", 200)


def test_tab_newline_and_carriage_return_stay_allowed():
    assert validate_text("line one\r\nline two\tend", "description", 200, strip=False) == "line one\r\nline two\tend"


@pytest.mark.parametrize("good", ["42", " 7 ", "-3", "+5", str(2**63 - 1), str(-(2**63))])
def test_ordinary_integers_parse(good):
    assert parse_int(good, "id") == int(good)


@pytest.mark.parametrize(
    "bad",
    ["\uff11\uff12", "\u0661\u0662", "1_0", "1e3", "", " ", "0x10", str(2**63), str(-(2**63) - 1), 2**63, 10**30],
)
def test_other_integers_are_refused(bad):
    with pytest.raises(ValidationError):
        parse_int(bad, "id")


def test_a_page_beyond_the_cap_is_refused():
    assert parse_pagination({"page": str(MAX_PAGE)}) == (MAX_PAGE, 20)
    with pytest.raises(ValidationError, match="page must be at most"):
        parse_pagination({"page": str(MAX_PAGE + 1)})
    with pytest.raises(ValidationError):
        parse_pagination({"page": "9" * 40})


def test_a_deep_page_is_a_400_on_a_list_route(client, auth_headers):
    assert client.get(f"/api/v1/projects?page={MAX_PAGE}", headers=auth_headers).status_code == 200
    r = client.get(f"/api/v1/projects?page={MAX_PAGE + 1}", headers=auth_headers)
    assert r.status_code == 400 and "cursor" in r.json["error"]


def test_a_nul_byte_in_a_team_name_is_a_400(client, admin_headers):
    r = client.post("/api/v1/teams", headers=admin_headers, json={"name": "Bad\x00Name"})
    assert r.status_code == 400
