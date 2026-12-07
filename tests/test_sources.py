"""The check of the sources (phase 1 and the chat): a unit or a limit enters the DT only if it is in the words quoted
from a document, and those words are on the cited page, or if the operator gave it."""
import pytest

import documents as D
import dt_builder_mcp as B

UG = "Dobot Magician User Guide V1.5.1"
UM = "Dobot Magician User Manual V1.2.4"
AL = "Dobot Magician ALARM Description V1.0.1"


# ---------------------------------------------------------------- values inside a quote

@pytest.mark.parametrize("field, value, text, expected", [
    ("max", 85, "Rear Arm 0°-85°", True),
    ("min", -90, "Motion range Base -90°-90°", True),
    ("max", 8, "Rear Arm 0°-85°", False),                  # 8 is not 85
    ("max", 5, "Operating pressure 2.5 ... 10", False),     # 5 is not the decimals of 2.5
    ("min", 1.8, "DPDM-... [bar] 1,8 ... 8", True),         # decimal comma (Festo catalogue)
    ("min", 2.5, "Operating pressure 2.5 ... 10", True),
    ("unit", "°", "rotation range of Joint4 is ± 150 degrees", True),
    ("unit", "mm", "Unit: mm", True),
    ("unit", "mm", "comma", False),
])
def test_value_on_page(field, value, text, expected):
    assert D.value_on_page(field, value, text) is expected


def test_normalize_unifies_dashes_and_spaces():
    assert D.normalize("Motion range Base ﹣90°-90°\n  Rear") == "motion range base -90°-90° rear"


def test_split_quotes():
    assert D.split_quotes('«Rear Arm 0°-85°» | Forearm -10°-90° ... J4 -90° 90°') == \
        ["Rear Arm 0°-85°", "Forearm -10°-90°", "J4 -90° 90°"]


# ---------------------------------------------------------------- cited pages

def test_cited_pages_one_document(pages):
    found = D.cited_pages(f"{UG}, p. 23", pages)
    assert [(p["title"], p["page"]) for p in found] == [(UG, 23)]


def test_cited_pages_two_documents(pages):
    found = D.cited_pages(f"{UG}, p. 23; {AL}, p. 7", pages)
    assert sorted((p["title"], p["page"]) for p in found) == [(AL, 7), (UG, 23)]


def test_cited_pages_unknown_title(pages):
    assert D.cited_pages("Manuale inventato, p. 23", pages) == []


# ---------------------------------------------------------------- the check of describe_quantity

@pytest.fixture
def grounding(pages, monkeypatch):
    """_grounding on the real pages, with the operator's answers given by each test."""
    answers = {}
    monkeypatch.setattr(D, "load_documents", lambda *a, **k: pages)
    monkeypatch.setattr(D, "operator_answers", lambda key, *a, **k: answers.get(key, {}))
    monkeypatch.setattr(B, "CHECK_SOURCES", True)
    return answers


def test_limits_in_the_quote_on_the_cited_page_are_accepted(grounding):
    prov, problems = B._grounding("j2", f"{UG}, p. 23", {"min": 0, "max": 85}, "Rear Arm 0°-85°")
    assert problems == [] and prov == {"min": "document", "max": "document"}


def test_a_value_not_in_the_quote_is_refused(grounding):
    prov, problems = B._grounding("j2", f"{UG}, p. 23", {"max": 90}, "Rear Arm 0°-85°")
    assert problems == ["max=90"] and prov == {}


def test_a_quote_not_on_the_cited_page_is_refused(grounding):
    prov, problems = B._grounding("j2", f"{UG}, p. 22", {"max": 85}, "Rear Arm 0°-85°")
    assert "max=85" in problems
    assert any("quote not found" in p for p in problems)


def test_a_value_without_quote_is_refused(grounding):
    prov, problems = B._grounding("j1", f"{UG}, p. 23", {"max": 90}, "")
    assert "max=90" in problems
    assert any("evidence is missing" in p for p in problems)


def test_a_value_on_the_page_but_outside_the_quote_is_refused(grounding):
    # 320 is on p. 23 (maximum reach), but the quote is about the base
    prov, problems = B._grounding("j1", f"{UG}, p. 23", {"max": 320}, "Motion range Base")
    assert problems == ["max=320"]


def test_the_operator_answer_is_accepted(grounding):
    grounding["x"] = {"unit": "mm"}
    prov, problems = B._grounding("x", "operator", {"unit": "mm"}, "")
    assert problems == [] and prov == {"unit": "operator"}


def test_the_operator_answer_counts_only_for_its_value(grounding):
    grounding["x"] = {"unit": "mm"}
    prov, problems = B._grounding("x", "operator", {"unit": "°"}, "")
    assert problems and "unit=°" in problems[0]


def test_firmware_limits_of_the_alarm_description(grounding):
    prov, problems = B._grounding("j3", f"{AL}, p. 7", {"min": -10, "max": 90}, "J3 -10° 90°")
    assert problems == []


# ---------------------------------------------------------------- several ranges in one quote (chat only)

def test_a_quote_with_several_minimums_is_ambiguous():
    amb = B._ambiguous({"min": 2, "max": None}, "Operating pressure 2.5 ... 10 2 ... 10 2.5 ... 10",
                       {"min": "document"})
    assert amb and amb[0][0] == "min"


def test_the_same_maximum_in_every_range_is_not_ambiguous():
    assert B._ambiguous({"min": None, "max": 10}, "Operating pressure 2.5 ... 10 2 ... 10 2.5 ... 10",
                        {"max": "document"}) == []


def test_one_range_is_not_ambiguous():
    assert B._ambiguous({"min": -90, "max": 90}, "Motion range Base -90°-90°",
                        {"min": "document", "max": "document"}) == []


def test_a_value_from_the_operator_is_never_ambiguous():
    assert B._ambiguous({"min": 2.5, "max": None}, "Operating pressure 2.5 ... 10 2 ... 10 2.5 ... 10",
                        {"min": "operator"}) == []


# ---------------------------------------------------------------- 26 Nov: sign, end of the number, unit words, quotes

@pytest.mark.parametrize("field, value, text, expected", [
    ("min", -85, "Rear Arm 0°-85°", False),                 # the dash is the range, not a minus
    ("max", 85, "Rear Arm 0°-85°", True),
    ("max", 10, "J3 -10° 90°", False),                      # only -10 is written
    ("min", -10, "J3 -10° 90°", True),
    ("min", -90, "Motion range Base ﹣90°-90°", True),
    ("max", 90, "Motion range Base ﹣90°-90°", True),
    ("min", -150, "the rotation range of Joint4 is ± 150°", True),
    ("max", 150, "the rotation range of Joint4 is +/- 150°", True),
    ("min", 2, "Operating pressure 2.5 ... 10", False),     # 2 is not the 2 of 2.5
    ("min", 2, "Operating pressure 2,5 ... 10", False),
    ("min", 2, "Operating pressure 2.5 ... 10 2 ... 10", True),
    ("max", 85, "Rear Arm 0°-85.0°", True),                 # 85 written as 85.0
    ("min", 2.5, "Operating pressure 2.50 ... 10", True),
    ("max", 8, "[bar] 1,8 ... 8", True),
])
def test_sign_and_end_of_the_number(field, value, text, expected):
    assert D.value_on_page(field, value, text) is expected


@pytest.mark.parametrize("unit, text, expected", [
    ("V", "Operating voltage [V DC] 24", True),
    ("V", "Solenoid valve", False),                         # not the v of "valve"
    ("m", "Maximum reach 320mm", False),                    # not the m of "mm"
    ("mm", "Maximum reach 320mm", True),                    # mm glued to the number is still mm
    ("°", "rotation of 2 degrees", True),
    ("bar", "barrier", False),
    ("V", "Dobot Magician API Description V1.2.2", False),  # 26 Nov: not the v of a version
    ("m", "CPE18-M1H-5L-1/4", False),                       # nor the m of a product code
    ("V", "24V DC", True),
])
def test_unit_words(unit, text, expected):
    assert D.value_on_page("unit", unit, text) is expected


def test_three_dots_between_numbers_are_a_range_not_a_cut():
    assert D.split_quotes("DPDM-... [bar] 1,8 ... 8") == ["DPDM-", "[bar] 1,8 ... 8"]
    assert D.split_quotes("Rear Arm 0°-85° ... Forearm -10°-90°") == ["Rear Arm 0°-85°", "Forearm -10°-90°"]


@pytest.mark.parametrize("quote, short", [("85°", True), ("8", True), ("± 150°", True),
                                          ("J2 0° 85°", False), ("Rear Arm 0°-85°", False), ("r: °", False)])
def test_a_number_alone_is_not_a_quote(quote, short):
    assert D.too_short(quote) is short


def test_a_quote_made_only_of_the_number_is_refused(grounding):
    prov, problems = B._grounding("j4", f"{UM}, p. 17", {"min": -150, "max": 150}, "± 150°")
    assert "min=-150" in problems and "max=150" in problems
    assert any("only of a number" in p for p in problems)


def test_the_same_limits_with_the_words_around_are_accepted(grounding):
    prov, problems = B._grounding("j4", f"{UM}, p. 17", {"min": -150, "max": 150},
                                  "the rotation range of Joint4 is ± 150°")
    assert problems == []


def test_a_wrong_sign_is_refused(grounding):
    prov, problems = B._grounding("j2", f"{UG}, p. 23", {"min": -85}, "Rear Arm 0°-85°")
    assert problems == ["min=-85"]
