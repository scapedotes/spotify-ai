#!/usr/bin/env python3
"""Import the Spotify *account data* export: playlists, saved items, follows.

Reads the ``Spotify Account Data`` directory of ``Full_music-account_spotify.zip``
(``Playlist*.json``, ``YourLibrary.json``, ``Follow.json``) and fills
``user_playlists``, ``playlist_tracks``, ``saved_tracks``, ``saved_albums``,
``followed_artists`` and ``followed_users``.

Design notes
------------
* Playlists are de-duplicated by name (the export repeats them across the
  per-file splits); the first occurrence wins, as in ``import_spotify_playlists``.
* The export carries no playlist URI, so ``spotify_id`` is a deterministic hash
  of the name — stable across runs, unlike Python's randomised ``hash()``.
* Playlist items reference tracks by ``spotify:track:`` URI. Items for tracks
  the user has never played are inserted too, using the same deterministic
  local artist/album URIs as the history importer so no duplicate artists or
  albums are created.
* Rows are written in multi-row batches: a per-row ``INSERT`` over the Cloud SQL
  proxy runs at roughly 20 rows/s, which would take hours for 340k items.

Usage::

    python scripts/import_account_archive.py --source-dir "<dir>/Spotify Account Data"
    python scripts/import_account_archive.py --source-dir ... --dry-run
"""

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from import_extended_csv import _album_uri, _artist_uri  # noqa: E402

from spotify_ai.db.models import (  # noqa: E402
    Album,
    Artist,
    FollowedArtist,
    FollowedUser,
    PlaylistTrack,
    SavedAlbum,
    SavedTrack,
    Track,
    UserPlaylist,
)
from spotify_ai.db.session import sync_engine  # noqa: E402

BATCH = 4000
ENTITY_CHUNK = 1000


def _chunks(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _norm(value: Any) -> str:
    return (value or "").strip()


def load_playlists(
    src: Path,
) -> tuple[list[dict], list[tuple[str, str, str, str, str, int]]]:
    """Return (playlist records, item tuples) with playlists deduped by name."""
    playlists: dict[str, dict] = {}
    items: list[tuple[str, str, str, str, str, int]] = []
    for path in sorted(src.glob("Playlist*.json")):
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        for pl in data.get("playlists", []):
            name = _norm(pl.get("name")) or "Unnamed"
            if name not in playlists:
                playlists[name] = {
                    "spotify_id": "local:playlist:"
                    + hashlib.sha256(name.encode()).hexdigest()[:16],
                    "name": name,
                    "description": _norm(pl.get("description")) or None,
                    "last_modified": (pl.get("lastModifiedDate") or "")[:10] or None,
                    "track_count": len(pl.get("items", [])),
                }
            for position, item in enumerate(pl.get("items", [])):
                track = (item.get("track") or {}) if isinstance(item, dict) else {}
                uri = _norm(track.get("trackUri"))
                if not uri.startswith("spotify:track:"):
                    continue
                items.append(
                    (
                        name,
                        uri,
                        _norm(track.get("trackName")) or "Unknown Track",
                        _norm(track.get("artistName")) or "Unknown Artist",
                        _norm(track.get("albumName")) or "Unknown Album",
                        position,
                    )
                )
    return list(playlists.values()), items


def ensure_index() -> None:
    """Create the unique index that makes playlist re-imports idempotent."""
    with sync_engine.begin() as conn:
        dupes = conn.execute(
            text(
                "SELECT count(*) FROM (SELECT playlist_id, position FROM playlist_tracks "
                "GROUP BY 1,2 HAVING count(*) > 1) d"
            )
        ).scalar_one()
        if dupes:
            print(
                f"  [index] {dupes} duplicate (playlist_id, position) pairs exist — skipping index"
            )
            return
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_playlist_tracks_position "
                "ON playlist_tracks (playlist_id, position)"
            )
        )


def sync_entities(needed: dict[str, tuple[str, str, str]]) -> dict[str, int]:
    """Create any missing artists/albums/tracks; return uri → track_id."""
    artist_uris: dict[str, str] = {}
    album_uris: dict[str, tuple[str, str]] = {}
    for uri, (tname, aname, alname) in needed.items():
        auri = _artist_uri(aname)
        artist_uris.setdefault(auri, aname)
        album_uris.setdefault(_album_uri(aname, alname), (alname, auri))

    uri_to_id: dict[str, int] = {}
    with sync_engine.begin() as conn:
        for chunk in _chunks(list(artist_uris.items()), ENTITY_CHUNK):
            conn.execute(
                pg_insert(Artist.__table__)
                .values([{"spotify_uri": u, "name": n} for u, n in chunk])
                .on_conflict_do_nothing(index_elements=["spotify_uri"])
            )
        for chunk in _chunks(list(album_uris.items()), ENTITY_CHUNK):
            conn.execute(
                pg_insert(Album.__table__)
                .values([{"spotify_uri": u, "name": n} for u, (n, _a) in chunk])
                .on_conflict_do_nothing(index_elements=["spotify_uri"])
            )
        amap = {
            u: i
            for u, i in conn.execute(
                text("SELECT spotify_uri, id FROM artists WHERE spotify_uri = ANY(:u)"),
                {"u": list(artist_uris)},
            ).fetchall()
        }
        almap = {
            u: i
            for u, i in conn.execute(
                text("SELECT spotify_uri, id FROM albums WHERE spotify_uri = ANY(:u)"),
                {"u": list(album_uris)},
            ).fetchall()
        }
        for chunk in _chunks(list(needed.items()), ENTITY_CHUNK // 2):
            conn.execute(
                pg_insert(Track.__table__)
                .values(
                    [
                        {
                            "spotify_uri": uri,
                            "name": tname,
                            "artist_id": amap.get(_artist_uri(aname)),
                            "album_id": almap.get(_album_uri(aname, alname)),
                        }
                        for uri, (tname, aname, alname) in chunk
                    ]
                )
                .on_conflict_do_nothing(index_elements=["spotify_uri"])
            )
        for chunk in _chunks(list(needed), ENTITY_CHUNK):
            for u, i in conn.execute(
                text("SELECT spotify_uri, id FROM tracks WHERE spotify_uri = ANY(:u)"),
                {"u": chunk},
            ).fetchall():
                uri_to_id[u] = i
    return uri_to_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-dir", required=True, help="'Spotify Account Data' directory"
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    src = Path(args.source_dir).expanduser()
    if not src.is_dir():
        parser.error(f"not a directory: {src}")

    started = time.time()
    playlists, items = load_playlists(src)
    print(f"playlists (deduped by name): {len(playlists):,}")
    print(f"playlist items with a track URI: {len(items):,}")

    lib = json.loads(
        (src / "YourLibrary.json").read_text(encoding="utf-8", errors="replace")
    )
    saved_tracks = lib.get("tracks", [])
    saved_albums = lib.get("albums", [])
    followed_artists = lib.get("artists", [])
    follows = json.loads(
        (src / "Follow.json").read_text(encoding="utf-8", errors="replace")
    )
    following = follows.get("userIsFollowing", [])
    print(
        f"library: {len(saved_tracks):,} saved tracks, {len(saved_albums):,} albums, "
        f"{len(followed_artists):,} artists; following {len(following):,} users"
    )
    if args.dry_run:
        print("\ndry run: nothing written")
        return

    ensure_index()

    # ---- playlists -----------------------------------------------------
    # Dedup by spotify_id, not just name: a batch must never carry the same
    # constrained value twice (Postgres rejects ON CONFLICT DO UPDATE then).
    unique_playlists = list({p["spotify_id"]: p for p in playlists}.values())
    with sync_engine.begin() as conn:
        for chunk in _chunks(unique_playlists, 200):
            conn.execute(
                pg_insert(UserPlaylist.__table__)
                .values(chunk)
                .on_conflict_do_update(
                    index_elements=["spotify_id"],
                    set_={
                        "name": pg_insert(UserPlaylist.__table__).excluded.name,
                        "track_count": pg_insert(
                            UserPlaylist.__table__
                        ).excluded.track_count,
                        "last_modified": pg_insert(
                            UserPlaylist.__table__
                        ).excluded.last_modified,
                    },
                )
            )
        playlist_ids = {
            name: pid
            for name, pid in conn.execute(
                text("SELECT name, id FROM user_playlists")
            ).fetchall()
        }
    print(f"user_playlists written: {len(playlist_ids):,}")

    # ---- playlist items → tracks --------------------------------------
    with sync_engine.connect() as conn:
        uri_to_id = dict(
            conn.execute(text("SELECT spotify_uri, id FROM tracks")).fetchall()
        )
    needed = {}
    for _name, uri, tname, aname, alname, _pos in items:
        if uri not in uri_to_id and uri not in needed:
            needed[uri] = (tname, aname, alname)
    print(f"playlist tracks not yet in the catalog: {len(needed):,}")
    if needed:
        uri_to_id.update(sync_entities(needed))
        print(f"  catalog now resolves {len(uri_to_id):,} track URIs")

    rows = [
        {"playlist_id": playlist_ids[name], "track_id": uri_to_id[uri], "position": pos}
        for name, uri, _t, _a, _al, pos in items
        if name in playlist_ids and uri in uri_to_id
    ]
    written = 0
    for chunk in _chunks(rows, BATCH):
        with sync_engine.begin() as conn:
            written += conn.execute(
                pg_insert(PlaylistTrack.__table__)
                .values(chunk)
                .on_conflict_do_nothing(index_elements=["playlist_id", "position"])
            ).rowcount
    print(f"playlist_tracks written: {written:,} of {len(rows):,} items")

    # Older snapshots of the same playlist name contribute memberships that the
    # larger/newer copy does not have. They are appended after the primary
    # version's items so no playlist membership is lost.
    db_pairs = set()
    max_pos: dict[int, int] = {}
    with sync_engine.connect() as conn:
        uri_by_id = dict(
            conn.execute(text("SELECT id, spotify_uri FROM tracks")).fetchall()
        )
        for pid, pos, tid in conn.execute(
            text("SELECT playlist_id, position, track_id FROM playlist_tracks")
        ).fetchall():
            max_pos[pid] = max(max_pos.get(pid, -1), pos)
            db_pairs.add((pid, uri_by_id.get(tid)))
    extra_rows = []
    seen_extra: set[tuple[int, str]] = set()
    for name, uri, _t, _a, _al, _pos in items:
        pid = playlist_ids.get(name)
        if pid is None or (pid, uri) in db_pairs:
            continue
        if (pid, uri) in seen_extra:
            continue
        seen_extra.add((pid, uri))
        max_pos[pid] = max_pos.get(pid, -1) + 1
        extra_rows.append(
            {"playlist_id": pid, "track_id": uri_to_id[uri], "position": max_pos[pid]}
        )
    if extra_rows:
        added = 0
        for chunk in _chunks(extra_rows, BATCH):
            with sync_engine.begin() as conn:
                added += conn.execute(
                    pg_insert(PlaylistTrack.__table__)
                    .values(chunk)
                    .on_conflict_do_nothing(index_elements=["playlist_id", "position"])
                ).rowcount
        print(f"snapshot-only memberships appended: {added:,}")

    # ---- saved tracks / albums / artists -------------------------------
    st_rows = []
    missing = {}
    for item in saved_tracks:
        uri = _norm(item.get("uri"))
        if not uri.startswith("spotify:track:"):
            continue
        if uri not in uri_to_id:
            missing[uri] = (
                _norm(item.get("track")) or "Unknown Track",
                _norm(item.get("artist")) or "Unknown Artist",
                _norm(item.get("album")) or "Unknown Album",
            )
        st_rows.append(uri)
    if missing:
        uri_to_id.update(sync_entities(missing))

    saved_album_rows = []
    album_missing = {}
    with sync_engine.connect() as conn:
        album_ids = dict(
            conn.execute(text("SELECT spotify_uri, id FROM albums")).fetchall()
        )
    for item in saved_albums:
        aname = _norm(item.get("artist"))
        alname = _norm(item.get("album"))
        if not alname:
            continue
        auri = _album_uri(aname, alname)
        if auri not in album_ids:
            album_missing[auri] = alname
        saved_album_rows.append(auri)
    with sync_engine.begin() as conn:
        for chunk in _chunks(list(album_missing.items()), ENTITY_CHUNK):
            conn.execute(
                pg_insert(Album.__table__)
                .values([{"spotify_uri": u, "name": n} for u, n in chunk])
                .on_conflict_do_nothing(index_elements=["spotify_uri"])
            )
        album_ids = dict(
            conn.execute(text("SELECT spotify_uri, id FROM albums")).fetchall()
        )

    followed_rows = []
    artist_missing = {}
    with sync_engine.connect() as conn:
        artist_ids = dict(
            conn.execute(text("SELECT spotify_uri, id FROM artists")).fetchall()
        )
    for item in followed_artists:
        name = _norm(item.get("name"))
        if not name:
            continue
        auri = _artist_uri(name)
        if auri not in artist_ids:
            artist_missing[auri] = name
        followed_rows.append(auri)
    with sync_engine.begin() as conn:
        for chunk in _chunks(list(artist_missing.items()), ENTITY_CHUNK):
            conn.execute(
                pg_insert(Artist.__table__)
                .values([{"spotify_uri": u, "name": n} for u, n in chunk])
                .on_conflict_do_nothing(index_elements=["spotify_uri"])
            )
        artist_ids = dict(
            conn.execute(text("SELECT spotify_uri, id FROM artists")).fetchall()
        )

    stats = {}
    with sync_engine.begin() as conn:
        st = [
            {"track_id": uri_to_id[u]} for u in dict.fromkeys(st_rows) if u in uri_to_id
        ]
        for chunk in _chunks(st, BATCH):
            conn.execute(
                pg_insert(SavedTrack.__table__)
                .values(chunk)
                .on_conflict_do_nothing(index_elements=["track_id"])
            )
        stats["saved_tracks"] = len(st)

        sa = [
            {"album_id": album_ids[u]}
            for u in dict.fromkeys(saved_album_rows)
            if u in album_ids
        ]
        for chunk in _chunks(sa, BATCH):
            conn.execute(
                pg_insert(SavedAlbum.__table__)
                .values(chunk)
                .on_conflict_do_nothing(index_elements=["album_id"])
            )
        stats["saved_albums"] = len(sa)

        fa = [
            {"artist_id": artist_ids[u]}
            for u in dict.fromkeys(followed_rows)
            if u in artist_ids
        ]
        for chunk in _chunks(fa, BATCH):
            conn.execute(
                pg_insert(FollowedArtist.__table__)
                .values(chunk)
                .on_conflict_do_nothing(index_elements=["artist_id"])
            )
        stats["followed_artists"] = len(fa)

        fu = [{"username": _norm(u)} for u in following if _norm(u)]
        for chunk in _chunks(fu, ENTITY_CHUNK):
            conn.execute(
                pg_insert(FollowedUser.__table__)
                .values(chunk)
                .on_conflict_do_nothing(index_elements=["username"])
            )
        stats["followed_users"] = len(fu)

    with sync_engine.connect() as conn:
        final = {
            t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one()
            for t in (
                "user_playlists",
                "playlist_tracks",
                "saved_tracks",
                "saved_albums",
                "followed_artists",
                "followed_users",
                "tracks",
                "artists",
                "albums",
            )
        }
    print("\nwritten this run:", stats)
    print("table totals:")
    for t, n in final.items():
        print(f"  {t:18s} {n:>8,}")
    print(f"\nelapsed {time.time() - started:.1f}s")


if __name__ == "__main__":
    main()
