"""Error paths in app/zotero_service.py: upstream pyzotero failures, the
error translation in _translate, and "failed"/key-only response shapes
Zotero can send. Happy paths live in test_zotero_service.py."""

from __future__ import annotations

import base64

import pytest
from pyzotero import zotero_errors

import app.zotero_service as mod
from app.zotero_service import (
    IdempotencyConflictError,
    ItemNotFoundError,
    ValidationError,
    ZoteroApiError,
    ZoteroAuthError,
)
from tests.fakes import FakeZotero

_PDF_B64 = base64.b64encode(b"%PDF-1.4 fake").decode("ascii")

# ---- _translate -----------------------------------------------------------


@pytest.mark.parametrize(
    ("upstream", "expected"),
    [
        (zotero_errors.InvalidItemFieldsError("bad field"), ValidationError),
        (zotero_errors.UserNotAuthorisedError("read-only key"), ZoteroAuthError),
        (zotero_errors.PyZoteroError("boom"), ZoteroApiError),
        (RuntimeError("not a pyzotero error"), ZoteroApiError),
    ],
)
def test_upstream_errors_are_translated(service, fake_zot, upstream, expected):
    fake_zot.fail("item", upstream)
    with pytest.raises(expected):
        service.get_item("ANY")


# ---- every call to Zotero translates upstream failures --------------------

_KEY = "KEY1"  # the item seeded by the test below


# (fake method made to fail, call into ZoteroService)
_UPSTREAM_FAILURES = [
    ("items", lambda s: s.search_items(query="x")),
    ("collection_items", lambda s: s.search_items(collection_key="C")),
    ("item", lambda s: s.get_item(_KEY)),
    ("trash", lambda s: s.list_trash()),
    ("collections", lambda s: s.list_collections()),
    ("searches", lambda s: s.list_saved_searches()),
    ("groups", lambda s: s.list_groups()),
    ("item_types", lambda s: s.list_item_types()),
    ("item_fields", lambda s: s.list_item_fields()),
    ("item_type_fields", lambda s: s.list_item_type_fields("book")),
    ("item_creator_types", lambda s: s.list_item_creator_types("book")),
    ("creator_fields", lambda s: s.list_creator_fields()),
    ("children", lambda s: s.list_attachments(_KEY)),
    ("children", lambda s: s.list_notes(_KEY)),
    ("fulltext_item", lambda s: s.get_fulltext(_KEY)),
    ("items", lambda s: s.export_bibliography([_KEY])),
    ("items", lambda s: s.export_bibliography([_KEY], format="csljson")),
    ("item_template", lambda s: s.create_item("book")),
    ("create_items", lambda s: s.create_item("book")),
    ("item", lambda s: s.add_tags(_KEY, 1, ["t"])),
    ("tags", lambda s: s.list_tags(query="x")),
    ("items", lambda s: s.rename_tag("old", "new")),
    ("delete_tags", lambda s: s.delete_tag("t")),
    ("create_collections", lambda s: s.create_collection("C")),
    ("saved_search", lambda s: s.create_saved_search("S", [])),
    ("attachment_both", lambda s: s.upload_attachment(_KEY, "a.pdf", _PDF_B64)),
    ("item_template", lambda s: s.create_note(_KEY, "<p>n</p>")),
    ("create_items", lambda s: s.create_note(_KEY, "<p>n</p>")),
    ("delete_saved_search", lambda s: s.delete_saved_search("S")),
    ("item", lambda s: s.move_item_to_library(_KEY, 1, "456", "group")),
]


@pytest.mark.parametrize(
    ("method", "call"),
    _UPSTREAM_FAILURES,
    ids=[f"{m}-{i}" for i, (m, _) in enumerate(_UPSTREAM_FAILURES)],
)
def test_upstream_failure_becomes_zotero_api_error(service, fake_zot, method, call):
    assert fake_zot.seed_item("book", {"title": "T"})["key"] == _KEY
    fake_zot.fail(method)
    with pytest.raises(ZoteroApiError, match="simulated"):
        call(service)


def test_patch_fails_when_reread_after_write_fails(service, fake_zot):
    item = fake_zot.seed_item("book", {"title": "T"})
    fake_zot.fail("item")  # update_item succeeds, the follow-up read doesn't
    with pytest.raises(ZoteroApiError):
        service.set_tags(item["key"], 1, ["t"])


# ---- "failed" responses -----------------------------------------------------


def test_create_item_rejected_by_zotero(service, fake_zot):
    fake_zot.respond("create_items", {"failed": {"0": {"message": "nope"}}})
    with pytest.raises(ValidationError, match="rejected the new item"):
        service.create_item("book", collections=["C1"])


def test_create_collection_rejected_by_zotero(service, fake_zot):
    fake_zot.respond("create_collections", {"failed": {"0": {"message": "nope"}}})
    with pytest.raises(ValidationError, match="rejected the new collection"):
        service.create_collection("C")


def test_create_saved_search_rejected_by_zotero(service, fake_zot):
    fake_zot.respond("saved_search", {"failed": {"0": {"message": "nope"}}})
    with pytest.raises(ValidationError, match="rejected the new saved search"):
        service.create_saved_search("S", [])


def test_create_note_rejected_by_zotero(service, fake_zot):
    parent = fake_zot.seed_item("book", {"title": "T"})
    fake_zot.respond("create_items", {"failed": {"0": {"message": "nope"}}})
    with pytest.raises(ValidationError, match="rejected the new note"):
        service.create_note(parent["key"], "<p>n</p>")


def test_upload_attachment_rejected_by_zotero(service, fake_zot):
    parent = fake_zot.seed_item("book", {"title": "T"})
    fake_zot.respond("attachment_both", {"success": [], "failure": [{"key": "x"}]})
    with pytest.raises(ValidationError, match="rejected the attachment upload"):
        service.upload_attachment(parent["key"], "a.pdf", _PDF_B64)


def test_upload_attachment_without_success_entry(service, fake_zot):
    parent = fake_zot.seed_item("book", {"title": "T"})
    fake_zot.respond("attachment_both", {"success": [], "unchanged": []})
    with pytest.raises(ZoteroApiError, match="did not report success"):
        service.upload_attachment(parent["key"], "a.pdf", _PDF_B64)


def test_upload_attachment_created_item_unreadable(service, fake_zot):
    parent = fake_zot.seed_item("book", {"title": "T"})
    fake_zot.respond("attachment_both", {"success": [{"key": "GONE"}]})
    with pytest.raises(ItemNotFoundError):
        service.upload_attachment(parent["key"], "a.pdf", _PDF_B64)


# ---- key-only / dict "success" shapes ----------------------------------------


def test_create_item_accepts_key_only_success(service, fake_zot):
    # Older responses carry just the new key; the item is then re-read.
    existing = fake_zot.seed_item("book", {"title": "Re-read"})
    fake_zot.respond("create_items", {"success": {"0": existing["key"]}})
    assert service.create_item("book")["title"] == "Re-read"


def test_create_collection_accepts_dict_success_entry(service, fake_zot):
    fake_zot.respond("create_collections", {"success": {"0": {"key": "COLL9"}}})
    assert service.create_collection("C")["key"] == "COLL9"


def test_create_saved_search_accepts_key_only_success(service, fake_zot):
    fake_zot.respond("saved_search", {"success": {"0": "SRCH9"}})
    result = service.create_saved_search("S", [])
    assert result == {"key": "SRCH9", "name": "S", "conditions": []}


def test_create_note_accepts_key_only_success(service, fake_zot):
    parent = fake_zot.seed_item("book", {"title": "T"})
    note = fake_zot.seed_note(parent["key"], "<p>existing</p>")
    fake_zot.respond("create_items", {"success": {"0": note["key"]}})
    assert service.create_note(parent["key"], "<p>n</p>")["key"] == note["key"]


def test_create_note_key_only_success_unreadable(service, fake_zot):
    parent = fake_zot.seed_item("book", {"title": "T"})
    fake_zot.respond("create_items", {"success": {"0": "GONE"}})
    with pytest.raises(ItemNotFoundError):
        service.create_note(parent["key"], "<p>n</p>")


# ---- search filters ----------------------------------------------------------


def test_search_items_passes_item_type_and_tag(service, fake_zot):
    seen: dict = {}

    def items(**kwargs):
        seen.update(kwargs)
        return []

    fake_zot.items = items
    service.search_items(item_type="book", tag="ml")
    assert seen["itemType"] == "book"
    assert seen["tag"] == "ml"


# ---- rename_tag ----------------------------------------------------------------


def test_rename_tag_skips_items_without_the_tag(service, fake_zot):
    untagged = fake_zot.seed_item("book", {"title": "T", "tags": []})
    fake_zot.respond("items", [untagged])
    assert service.rename_tag("old", "new")["items_updated"] == 0


def test_rename_tag_reports_progress_when_an_item_fails(service, fake_zot):
    item = fake_zot.seed_item("book", {"title": "T", "tags": [{"tag": "old"}]})
    fake_zot.respond("items", [item])
    fake_zot.fail("update_item")
    with pytest.raises(ZoteroApiError, match="on 0 item"):
        service.rename_tag("old", "new")


# ---- move_item_to_library ------------------------------------------------------


def test_move_fails_when_target_create_fails(service, fake_zot, monkeypatch):
    item = fake_zot.seed_item("book", {"title": "T"})
    target = FakeZotero(library_id="456", library_type="group")
    target.fail("create_items")
    monkeypatch.setattr(mod.zotero, "Zotero", lambda *a, **kw: target)
    with pytest.raises(ZoteroApiError):
        service.move_item_to_library(item["key"], 1, "456", "group")
    assert fake_zot.item(item["key"])  # source untouched


def test_move_fails_when_target_rejects_item(service, fake_zot, monkeypatch):
    item = fake_zot.seed_item("book", {"title": "T"})
    target = FakeZotero(library_id="456", library_type="group")
    target.respond("create_items", {"failed": {"0": {"message": "nope"}}})
    monkeypatch.setattr(mod.zotero, "Zotero", lambda *a, **kw: target)
    with pytest.raises(ValidationError, match="source item was NOT deleted"):
        service.move_item_to_library(item["key"], 1, "456", "group")
    assert fake_zot.item(item["key"])


# ---- idempotency cache expiry ------------------------------------------------


def test_expired_idempotency_key_can_be_reused(service, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: now[0])
    service.delete_tag("a", idempotency_key="k")
    with pytest.raises(IdempotencyConflictError):
        service.delete_tag("b", idempotency_key="k")

    now[0] += mod._IDEMPOTENCY_TTL_SECONDS + 1
    assert service.delete_tag("b", idempotency_key="k") == {
        "tag": "b",
        "deleted": True,
    }
