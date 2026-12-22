"""An admitted observation can be easier to scan without changing its meaning."""

from __future__ import annotations

from copy import deepcopy
import hashlib

import pytest

from era.experience import catalog_focus as focus
from era.foundation import config
from era.foundation.runtime_io import digest
from era.hosts import recall_advice

_CSV = "books.find_chapters,books.list_categories,books.list_items,books.show_book,books.show_book_chapters,books.show_shelf"
_INTRO = "The books catalogue listed these read operations: "
_TAIL = ". Check current signatures and prerequisites before use."
_NOTE = _INTRO + _CSV.replace(",", ", ") + _TAIL
_PRIOR = "Observed nonempty reads in order: Step 4 books.show_shelf (HTTP 200, dict) → Step 8 books.list_items (HTTP 200, list). "


@pytest.mark.parametrize(
    ("text", "head"),
    [
        ("Compare categories", "books.list_categories"),
        ("Compare the category", "books.list_categories"),
        ("Check the shelf", "books.show_shelf"),
        ("Locate a book", "books.show_book"),
        ("Check the two BOOKS", "books.show_book"),
        ("Match chapter to book", "books.show_book_chapters"),
        ("Look up item counts", "books.list_items"),
        ("Compare the chapter", "books.find_chapters"),
        ("category and chapter", "books.find_chapters"),
        ("Chapter, chapter, book", "books.show_book_chapters"),
    ],
)
def test_names_related_to_the_public_request_appear_first(text, head):
    out = focus.present(text, _CSV, _NOTE)
    assert out.startswith(_INTRO + head + ", ")
    assert out.endswith(_TAIL) and len(out.encode()) == len(_NOTE.encode())
    assert sorted(out.removeprefix(_INTRO).removesuffix(_TAIL).split(", ")) == _CSV.split(",")
    assert out == focus.present(text, _CSV, _NOTE)


@pytest.mark.parametrize("text", ["", "look", "list find show", "shelfside", "shelf2", "shelfα", "ничего", "リスト"])
def test_no_object_term_preserves_sort(text):
    assert focus.present(text, _CSV, _NOTE) == _NOTE


def test_history_and_limits_are_literal_and_all_methods_still_listed():
    out = focus.present("Locate a chapter about a book, CANARY_INLINE", _CSV, _PRIOR + _NOTE)
    assert out.startswith(_PRIOR + _INTRO + "books.list_items, books.show_shelf, books.show_book_chapters, ")
    assert out.endswith(_TAIL) and "CANARY" not in out
    assert len(out.encode()) == len((_PRIOR + _NOTE).encode())


@pytest.mark.parametrize(
    "note",
    [_NOTE + _NOTE, _NOTE.replace("books.show_book,", "books.show_extra,"), "Untyped " + _NOTE, _PRIOR.replace("show_shelf", "show_extra") + _NOTE],
)
def test_irregular_notes_never_get_a_reconstructed_glossary(note):
    assert focus.present("book", _CSV, note) == note


@pytest.mark.parametrize("csv", ["", _CSV + ",other.list_invoices", _CSV + ",books.find_chapters", "books.write_entry"])
def test_mismatched_names_do_not_change_a_note(csv):
    assert focus.present("book", csv, _NOTE) == _NOTE


def _sample():
    card = dict(id="item-1", version=1, status=config.ST_VERIFIED, source_task_id="task1", author_id="donor", body="Already admitted synthetic evidence.")
    ref = dict(
        id=card["id"],
        version=1,
        source_task_id=card["source_task_id"],
        author_id="donor",
        body_sha256=digest(card["body"]),
        note=_NOTE,
        catalog_names=_CSV,
    )
    return card, ref


def test_previous_presentation_remains_pinned_and_non_executable():
    card, ref = _sample()
    original = deepcopy((card, ref))
    old = recall_advice.observation(ref, card)
    assert old is not None
    fresh = recall_advice.observation(ref, card, task_text="Look for categories.")
    assert fresh is not None and fresh["body"] != old["body"]
    for entry in (old, fresh):
        actual = hashlib.sha256(entry["body"].encode()).hexdigest()
        assert actual == entry["content_sha256"]
        assert not entry["executable"] and entry["mode"] == "advice_only"
        assert recall_advice.observation(ref, card, task_text="Look for categories.", pinned=actual) == entry
    assert original == (card, ref)


@pytest.mark.parametrize(
    "update", [dict(retired=True), dict(warning="withdrawn"), dict(version=2), dict(author_id="other"), dict(source_task_id="other"), dict(body="edited")]
)
def test_presentation_follows_revalidation(update):
    card, ref = _sample()
    assert recall_advice.observation(ref, dict(card, **update), task_text="chapter") is None


def test_free_form_text_is_not_a_catalogue():
    card, ref = _sample()
    ref.pop("catalog_names")
    assert recall_advice.observation(ref, card, task_text="books") == recall_advice.observation(ref, card)
