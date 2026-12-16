"""Page numbers: a quote is checked on the page the model cites, so the printed numbering is used only when it is
reliable; otherwise the page of the PDF (Festo catalogues, 24 Nov)."""
from prepare_manuals import numbering_reliable, printed_number, title_of


def pages(pairs, total=None):
    out = [{"pdf": a, "page": b} for a, b in pairs]
    out += [{"pdf": 1000 + i, "page": None} for i in range((total or len(out)) - len(out))]
    return out


def test_printed_number_is_the_last_line_of_digits():
    assert printed_number("Shenzhen Yuejiang\nMotion range Base\n23\n") == 23
    assert printed_number("Motion range Base -90°-90°\n") is None


def test_one_offset_on_almost_every_page_is_reliable():
    assert numbering_reliable(pages([(i, i + 5) for i in range(1, 21)]))


def test_a_few_pages_with_another_offset_are_tolerated():
    assert numbering_reliable(pages([(i, i + 5) for i in range(1, 17)] + [(i, i) for i in range(17, 21)]))


def test_numbers_on_too_few_pages_are_not_reliable():
    assert not numbering_reliable(pages([(1, 3), (2, 4)], total=20))


def test_numbers_without_a_common_offset_are_not_reliable():
    assert not numbering_reliable(pages([(1, 7), (2, 2), (3, 30), (4, 11), (5, 5), (6, 52)]))


def test_no_numbers_at_all():
    assert not numbering_reliable(pages([], total=10))


def test_the_five_dobot_documents_are_reliable():
    import os, json, glob
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    docs = [json.load(open(p, encoding="utf-8")) for p in glob.glob(os.path.join(root, "manuals", "*.json"))]
    docs = [d for d in docs if isinstance(d, dict) and "pages" in d]
    if not docs:
        import pytest
        pytest.skip("the Dobot documents are not in manuals/ (see common/prepare_manuals.py)")
    assert len(docs) == 5
    assert all(numbering_reliable(d["pages"]) for d in docs)


def test_the_five_dobot_documents_get_their_titles_and_others_the_name_of_the_file():
    assert title_of("manuals/dobot-magician-user-guideV1.5.1.pdf") == "Dobot Magician User Guide V1.5.1"
    assert title_of("Dobot-Communication-Protocol-V1.1.5.pdf") == "Dobot Magician Communication Protocol V1.1.5"
    assert title_of("manuals/Festo catalogue.pdf") == "Festo catalogue"
