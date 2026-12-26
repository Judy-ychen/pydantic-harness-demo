"""SQLite media and catalog. Remote uploads require an explicitly supplied TOS adapter."""

import asyncio
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pydantic_ai_harness.media import MediaContext, SqliteMediaStore


class StorageUnavailable(RuntimeError):
    """A safe public reason for a failed visual material read."""


class CatalogChanged(ValueError):
    """A choice or material was saved while this snapshot was in flight."""


def media(db):
    return SqliteMediaStore(database=db)


@contextmanager
def database(db):
    db.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db)
    try:
        with connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS visual_sets (id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
            yield connection
    finally:
        connection.close()


def _commit(db, manifest):
    # Old catalogs have no revision. Never hold a SQLite lock across a remote call.
    with database(db) as connection:
        result = connection.execute(
            "INSERT INTO visual_sets VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload "
            "WHERE COALESCE(json_extract(visual_sets.payload, '$.revision'), 0) = ?",
            (manifest["id"], json.dumps(manifest, ensure_ascii=False), manifest["revision"] - 1),
        )
        if not result.rowcount:
            raise CatalogChanged("The visual set changed. Reload it and retry.")


def save(db, manifest):
    updated = dict(manifest, revision=manifest.get("revision", 0) + 1)
    _commit(db, updated)
    manifest["revision"] = updated["revision"]


def load(db, set_id=None):
    with database(db) as connection:
        row = (
            connection.execute("SELECT payload FROM visual_sets WHERE id=?", (set_id,)).fetchone()
            if set_id
            else connection.execute(
                "SELECT payload FROM visual_sets ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        )
    if row is None:
        raise FileNotFoundError("visual-set-not-found")
    return json.loads(row[0])


async def asset(db, data, content_type):
    if not data or len(data) > 8_000_000:
        raise ValueError("material-size-out-of-range")
    uri = await media(db).put(data, context=MediaContext(media_type=content_type))
    return {
        "uri": uri,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "content_type": content_type,
        "persistence": "same-host-sqlite",
    }


def configured_tos(client=None):
    if client is None:
        raise StorageUnavailable("A remote storage adapter is required. TOS is not included in this demo.")
    return client


async def read_asset(db, item, storage=None):
    remote = item.get("remote")
    if remote:
        storage = configured_tos(storage)
    try:
        if remote:
            stored = await storage.get(remote["key"])
            data = stored.data if stored is not None else None
        else:
            data = await media(db).get(item["uri"])
    except Exception:
        # Storage exceptions may contain private URLs. Never serve a stale local copy.
        raise StorageUnavailable("Could not read the visual material.") from None
    if not isinstance(data, bytes) or hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise StorageUnavailable("Visual material is missing or failed verification.")
    return data


async def upload_tos(db, set_id, storage=None, *, only_new=False):
    storage = configured_tos(storage)
    try:
        return await _upload_snapshot(db, load(db, set_id), storage, only_new)
    except CatalogChanged:
        # Replay the upload, never the user's choice. Further conflicts stay retryable.
        return await _upload_snapshot(db, load(db, set_id), storage, only_new)


async def _upload_snapshot(db, manifest, storage, only_new):
    prefix = f"agent-spikes/visual/{manifest['owner']}/{manifest['id']}"
    for option in manifest["candidates"]:
        for kind in ("html", "image"):
            item = option[kind]
            if item is None or (only_new and item.get("remote")):
                continue
            # Read local content explicitly for upload, then verify actual remote bytes.
            data = await media(db).get(item["uri"])
            if data is None or hashlib.sha256(data).hexdigest() != item["sha256"]:
                raise StorageUnavailable("Local visual material is missing or failed verification.")
            key = storage.scoped_key(
                prefix + "/" + item["sha256"] + (".html" if kind == "html" else ".image")
            )
            await storage.put(key, data)
            stored = await storage.get(key)
            if stored is None or stored.data != data:
                raise RuntimeError("TOS-material-readback-failed")
            item.update(remote={"key": key}, persistence="tos-readback-confirmed")
    # Switch all read paths together only after all assets and this revision verify.
    key = storage.scoped_key(prefix + "/manifest.json")
    revision = manifest.get("revision", 0) + 1
    manifest.update(
        revision=revision, remote_revision=revision, remote_catalog_key=key,
        remote_catalog_synced_choices=len(manifest["choices"]),
    )
    payload = json.dumps(manifest, ensure_ascii=False).encode()
    try:
        await storage.put(key, payload)
        downloaded = await storage.get(key)
        if downloaded is None or downloaded.data != payload:
            raise RuntimeError("TOS-catalog-readback-failed")
        _commit(db, manifest)
    except (Exception, asyncio.CancelledError):
        # A late PUT may have replaced a newer remote catalog. Invalidate only
        # its confirmation in SQLite. Never write a stale selection list back.
        with database(db) as connection:
            connection.execute(
                "UPDATE visual_sets SET payload=json_remove(payload, '$.remote_revision') "
                "WHERE id=? AND json_extract(payload, '$.remote_revision') IS NOT NULL",
                (manifest["id"],),
            )
        raise
    return manifest
