"""An in-memory fake of the subset of pyzotero.zotero.Zotero's interface
that app/zotero_service.py calls, so ZoteroService (and the MCP tools built
on it) can be exercised in tests with no network access and no live Zotero
library involved -- see README's "Testing" note: real write calls are never
made in tests, even with real ZOTERO_API_KEY credentials in the environment.

Mirrors the behaviors ZoteroService actually depends on: version-checked
writes (If-Unmodified-Since-Version -> PreConditionFailedError on
mismatch), 404s for unknown keys, and the create_items/create_collections
success/failed response shape.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pyzotero import zotero_errors


class FakeZotero:
    def __init__(self, library_id: str = "123", library_type: str = "user") -> None:
        self.library_id = library_id
        self.library_type = library_type
        self._items: dict[str, dict[str, Any]] = {}
        self._collections: dict[str, dict[str, Any]] = {}
        self._files: dict[str, bytes] = {}
        self._fulltext: dict[str, dict[str, Any]] = {}
        self._saved_searches: dict[str, dict[str, Any]] = {}
        self._groups: list[dict[str, Any]] = []
        self._next_id = 1
        # Mirrors pyzotero's Zotero.request -- the raw response object from
        # the last call, set as a side effect by items() when format="bibtex"
        # (see export_bibliography's use of self.zot.request.text).
        self.request: SimpleNamespace | None = None

    # ---- test setup helpers (not part of pyzotero's real interface) ----

    def seed_item(self, item_type: str, data: dict[str, Any] | None = None) -> dict:
        key = self._new_key()
        full = {
            "key": key,
            "version": 1,
            "library": {"type": self.library_type, "id": self.library_id},
            "links": {},
            "meta": {},
            "data": {
                "key": key,
                "version": 1,
                "itemType": item_type,
                "title": "",
                "creators": [],
                "tags": [],
                "collections": [],
                **(data or {}),
            },
        }
        self._items[key] = full
        return full

    def seed_collection(self, name: str, parent_key: str | None = None) -> dict:
        key = self._new_key()
        full = {
            "key": key,
            "version": 1,
            "data": {
                "key": key,
                "version": 1,
                "name": name,
                "parentCollection": parent_key or False,
            },
        }
        self._collections[key] = full
        return full

    def seed_group(self, name: str, group_id: int | None = None, **extra: Any) -> dict:
        gid = group_id if group_id is not None else self._next_id
        if group_id is None:
            self._next_id += 1
        full = {
            "id": gid,
            "version": 1,
            "data": {
                "id": gid,
                "version": 1,
                "name": name,
                "type": "Private",
                "owner": 1,
                "libraryEditing": "members",
                "libraryReading": "members",
                **extra,
            },
        }
        self._groups.append(full)
        return full

    def seed_attachment(
        self,
        parent_key: str,
        *,
        title: str = "paper.pdf",
        filename: str = "paper.pdf",
        content: bytes = b"%PDF-fake",
        content_type: str = "application/pdf",
    ) -> dict:
        key = self._new_key()
        full = {
            "key": key,
            "version": 1,
            "library": {"type": self.library_type, "id": self.library_id},
            "links": {},
            "meta": {},
            "data": {
                "key": key,
                "version": 1,
                "itemType": "attachment",
                "linkMode": "imported_file",
                "title": title,
                "filename": filename,
                "contentType": content_type,
                "parentItem": parent_key,
                "tags": [],
            },
        }
        self._items[key] = full
        self._files[key] = content
        return full

    def seed_fulltext(self, key: str, content: str, **extra: Any) -> None:
        self._fulltext[key] = {"content": content, **extra}

    def seed_note(
        self, parent_key: str, content: str = "<p>A note.</p>", **extra: Any
    ) -> dict:
        key = self._new_key()
        full = {
            "key": key,
            "version": 1,
            "library": {"type": self.library_type, "id": self.library_id},
            "links": {},
            "meta": {},
            "data": {
                "key": key,
                "version": 1,
                "itemType": "note",
                "note": content,
                "parentItem": parent_key,
                "tags": [],
                **extra,
            },
        }
        self._items[key] = full
        return full

    def _new_key(self) -> str:
        key = f"KEY{self._next_id}"
        self._next_id += 1
        return key

    # ---- failure/response injection (test setup, not pyzotero's API) ----

    def fail(self, method: str, exc: Exception | None = None) -> None:
        """Make `method` raise `exc` on every call from now on -- by
        default a generic PyZoteroError, i.e. an upstream API failure
        with no more specific pyzotero error class."""
        error = exc or zotero_errors.PyZoteroError(f"simulated {method} failure")

        def _raise(*args: Any, **kwargs: Any) -> Any:
            raise error

        setattr(self, method, _raise)

    def respond(self, method: str, value: Any) -> None:
        """Make `method` return `value` on every call from now on -- for
        response shapes Zotero can send but this fake doesn't produce on
        its own (a "failed" entry, a key-only "success", ...)."""
        setattr(self, method, lambda *args, **kwargs: value)

    # ---- pyzotero-shaped interface used by ZoteroService ----

    def item_template(self, itemtype: str, linkmode: str | None = None) -> dict:
        return {
            "itemType": itemtype,
            "title": "",
            "creators": [],
            "tags": [],
            "collections": [],
        }

    def create_items(
        self, payload: list[dict[str, Any]], parentid: str | None = None, **_: Any
    ) -> dict:
        if parentid is not None and parentid not in self._items:
            raise zotero_errors.ResourceNotFoundError(f"No item {parentid}")
        success: dict[str, str] = {}
        successful: dict[str, dict] = {}
        for i, data in enumerate(payload):
            key = self._new_key()
            item_data = {**data, "key": key, "version": 1}
            if parentid:
                item_data["parentItem"] = parentid
            full = {
                "key": key,
                "version": 1,
                "library": {"type": self.library_type, "id": self.library_id},
                "links": {},
                "meta": {},
                "data": item_data,
            }
            self._items[key] = full
            success[str(i)] = key
            successful[str(i)] = full
        return {
            "success": success,
            "successful": successful,
            "unchanged": {},
            "failed": {},
        }

    def item(self, key: str, **kwargs: Any) -> dict:
        try:
            return self._items[key]
        except KeyError:
            raise zotero_errors.ResourceNotFoundError(f"No item {key}") from None

    def items(self, **kwargs: Any) -> list[dict]:
        # Real Zotero API excludes trashed items from the normal /items
        # listing by default -- they only show up via /items/trash.
        results = [i for i in self._items.values() if not i["data"].get("deleted")]
        item_key = kwargs.get("itemKey")
        if item_key:
            wanted = set(item_key.split(","))
            results = [i for i in results if i["data"].get("key") in wanted]

        content = kwargs.get("content")
        export_format = kwargs.get("format")
        if content == "bib":
            style = kwargs.get("style", "apa")
            return [
                f"<div class='csl-entry'>FAKE-BIB[{style}]: "
                f"{i['data'].get('title', '')}</div>"
                for i in results
            ]
        if content == "citation":
            style = kwargs.get("style", "apa")
            return [f"(FAKE-CITATION[{style}]: {i['data']['key']})" for i in results]
        if export_format == "csljson":
            return [
                {
                    "id": i["data"]["key"],
                    "title": i["data"].get("title", ""),
                    "type": i["data"].get("itemType", ""),
                }
                for i in results
            ]
        if export_format == "bibtex":
            text = "\n".join(
                "@article{"
                f"{i['data']['key']}, title={{{i['data'].get('title', '')}}}"
                "}"
                for i in results
            )
            self.request = SimpleNamespace(text=text)
            return results

        q = kwargs.get("q")
        if q:
            needle = q.lower()
            if kwargs.get("qmode") == "everything":
                results = [
                    i
                    for i in results
                    if needle in (i["data"].get("title") or "").lower()
                    or needle
                    in (
                        self._fulltext.get(i["data"]["key"], {}).get("content") or ""
                    ).lower()
                ]
            else:
                results = [
                    i
                    for i in results
                    if needle in (i["data"].get("title") or "").lower()
                ]
        item_type = kwargs.get("itemType")
        if item_type:
            results = [i for i in results if i["data"].get("itemType") == item_type]
        tag = kwargs.get("tag")
        if tag:
            results = [
                i
                for i in results
                if tag in [t.get("tag") for t in i["data"].get("tags", [])]
            ]
        start = kwargs.get("start", 0)
        limit = kwargs.get("limit")
        if limit is not None:
            return results[start : start + limit]
        return results[start:]

    def trash(self, **kwargs: Any) -> list[dict]:
        results = [i for i in self._items.values() if i["data"].get("deleted")]
        start = kwargs.get("start", 0)
        limit = kwargs.get("limit")
        if limit is not None:
            return results[start : start + limit]
        return results[start:]

    def tags(self, **kwargs: Any) -> list[str]:
        all_tags = sorted(
            {
                t.get("tag")
                for i in self._items.values()
                for t in i["data"].get("tags", [])
                if t.get("tag")
            }
        )
        q = kwargs.get("q")
        if q:
            all_tags = [t for t in all_tags if q.lower() in t.lower()]
        start = kwargs.get("start", 0)
        limit = kwargs.get("limit")
        if limit is not None:
            return all_tags[start : start + limit]
        return all_tags[start:]

    def delete_tags(self, *tags: str) -> None:
        tag_set = set(tags)
        for item in self._items.values():
            item["data"]["tags"] = [
                t for t in item["data"].get("tags", []) if t.get("tag") not in tag_set
            ]

    def everything(self, query: Any) -> Any:
        return query

    def collection_items(self, collection: str, **kwargs: Any) -> list[dict]:
        results = [
            i
            for i in self._items.values()
            if collection in i["data"].get("collections", [])
            and not i["data"].get("deleted")
        ]
        limit = kwargs.get("limit")
        start = kwargs.get("start", 0)
        if limit is not None:
            return results[start : start + limit]
        return results[start:]

    def update_item(
        self, payload: dict[str, Any], last_modified: int | None = None
    ) -> None:
        key = payload["key"]
        if key not in self._items:
            raise zotero_errors.ResourceNotFoundError(f"No item {key}")
        current = self._items[key]
        expected_version = (
            last_modified if last_modified is not None else payload["version"]
        )
        if current["data"]["version"] != expected_version:
            raise zotero_errors.PreConditionFailedError(
                f"Version mismatch for {key}: expected {current['data']['version']}, "
                f"got {expected_version}"
            )
        changes = {k: v for k, v in payload.items() if k not in ("key", "version")}
        current["data"].update(changes)
        current["data"]["version"] += 1
        current["version"] = current["data"]["version"]

    def delete_item(
        self, payload: dict[str, Any], last_modified: int | None = None
    ) -> None:
        key = payload["key"]
        if key not in self._items:
            raise zotero_errors.ResourceNotFoundError(f"No item {key}")
        current = self._items[key]
        expected_version = (
            last_modified if last_modified is not None else payload["version"]
        )
        if current["data"]["version"] != expected_version:
            raise zotero_errors.PreConditionFailedError(
                f"Version mismatch for {key}: expected {current['data']['version']}, "
                f"got {expected_version}"
            )
        del self._items[key]

    def children(self, item: str, **kwargs: Any) -> list[dict]:
        if item not in self._items:
            raise zotero_errors.ResourceNotFoundError(f"No item {item}")
        return [i for i in self._items.values() if i["data"].get("parentItem") == item]

    def fulltext_item(self, itemkey: str, **kwargs: Any) -> dict:
        try:
            return self._fulltext[itemkey]
        except KeyError:
            raise zotero_errors.ResourceNotFoundError(
                f"No fulltext for {itemkey}"
            ) from None

    def file(self, item: str, **kwargs: Any) -> bytes:
        try:
            return self._files[item]
        except KeyError:
            raise zotero_errors.ResourceNotFoundError(f"No file for {item}") from None

    def attachment_both(
        self, files: list[tuple[str, str]], parentid: str | None = None
    ) -> dict:
        if parentid is not None and parentid not in self._items:
            raise zotero_errors.ResourceNotFoundError(f"No item {parentid}")
        success = []
        for title, filepath in files:
            key = self._new_key()
            content = Path(filepath).read_bytes()
            content_type = (
                mimetypes.guess_type(filepath)[0] or "application/octet-stream"
            )
            data = {
                "key": key,
                "version": 1,
                "itemType": "attachment",
                "linkMode": "imported_file",
                "title": title,
                "filename": Path(filepath).name,
                "contentType": content_type,
                "tags": [],
            }
            if parentid:
                data["parentItem"] = parentid
            full = {
                "key": key,
                "version": 1,
                "library": {"type": self.library_type, "id": self.library_id},
                "links": {},
                "meta": {},
                "data": data,
            }
            self._items[key] = full
            self._files[key] = content
            success.append(dict(data))
        return {"success": success, "failure": [], "unchanged": []}

    def collections(self, **kwargs: Any) -> list[dict]:
        return list(self._collections.values())

    def collection(self, collection: str, **kwargs: Any) -> dict:
        try:
            return self._collections[collection]
        except KeyError:
            raise zotero_errors.ResourceNotFoundError(
                f"No collection {collection}"
            ) from None

    def update_collection(
        self, payload: dict[str, Any], last_modified: int | None = None
    ) -> None:
        key = payload["key"]
        if key not in self._collections:
            raise zotero_errors.ResourceNotFoundError(f"No collection {key}")
        current = self._collections[key]
        expected_version = (
            last_modified if last_modified is not None else payload["version"]
        )
        if current["data"]["version"] != expected_version:
            raise zotero_errors.PreConditionFailedError(
                f"Version mismatch for {key}: expected "
                f"{current['data']['version']}, got {expected_version}"
            )
        changes = {k: v for k, v in payload.items() if k not in ("key", "version")}
        current["data"].update(changes)
        current["data"]["version"] += 1
        current["version"] = current["data"]["version"]

    def delete_collection(
        self, payload: dict[str, Any], last_modified: int | None = None
    ) -> None:
        key = payload["key"]
        if key not in self._collections:
            raise zotero_errors.ResourceNotFoundError(f"No collection {key}")
        current = self._collections[key]
        expected_version = (
            last_modified if last_modified is not None else payload["version"]
        )
        if current["data"]["version"] != expected_version:
            raise zotero_errors.PreConditionFailedError(
                f"Version mismatch for {key}: expected "
                f"{current['data']['version']}, got {expected_version}"
            )
        del self._collections[key]

    def create_collections(self, payload: list[dict[str, Any]], **_: Any) -> dict:
        success: dict[str, str] = {}
        for i, item in enumerate(payload):
            key = self._new_key()
            full = {
                "key": key,
                "version": 1,
                "data": {
                    "key": key,
                    "version": 1,
                    "name": item["name"],
                    "parentCollection": item.get("parentCollection") or False,
                },
            }
            self._collections[key] = full
            success[str(i)] = key
        return {"success": success, "unchanged": {}, "failed": {}}

    def searches(self, **kwargs: Any) -> list[dict]:
        return list(self._saved_searches.values())

    def saved_search(self, name: str, conditions: list[dict[str, str]]) -> dict:
        key = self._new_key()
        full = {
            "key": key,
            "version": 1,
            "data": {"key": key, "version": 1, "name": name, "conditions": conditions},
        }
        self._saved_searches[key] = full
        return {
            "success": {"0": key},
            "successful": {"0": full},
            "unchanged": {},
            "failed": {},
        }

    def delete_saved_search(self, keys: list[str]) -> int:
        for k in keys:
            self._saved_searches.pop(k, None)
        return 204

    def groups(self, **kwargs: Any) -> list[dict]:
        return list(self._groups)

    def item_types(self, **kwargs: Any) -> list[dict]:
        return [
            {"itemType": "book", "localized": "Book"},
            {"itemType": "journalArticle", "localized": "Journal Article"},
        ]

    def item_fields(self, **kwargs: Any) -> list[dict]:
        return [
            {"field": "title", "localized": "Title"},
            {"field": "date", "localized": "Date"},
            {"field": "publicationTitle", "localized": "Publication"},
        ]

    def item_type_fields(self, itemtype: str, **kwargs: Any) -> list[dict]:
        return [
            {"field": "title", "localized": "Title"},
            {"field": "date", "localized": "Date"},
        ]

    def item_creator_types(self, itemtype: str, **kwargs: Any) -> list[dict]:
        return [
            {"creatorType": "author", "localized": "Author"},
            {"creatorType": "editor", "localized": "Editor"},
        ]

    def creator_fields(self, **kwargs: Any) -> list[dict]:
        return [
            {"field": "firstName", "localized": "First Name"},
            {"field": "lastName", "localized": "Last Name"},
            {"field": "name", "localized": "Name"},
        ]
