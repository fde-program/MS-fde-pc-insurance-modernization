"""Local SQLite cache of embedding vectors (T2 AC6).

- One file under .local/ (git-ignored).
- Keyed by the SHA-256 of the exact sanitized embedding text; no document id, passage
  id or text is stored, so identical texts in different documents share one vector
  while passages and citations stay separate.
- Valid only for one CacheKey (model id, dimensions, normalise flag, index version).
  Any difference rejects the whole cache; vectors are never mixed.
- Each vector is referenced by owners: "corpus" (active passages) and "eval"
  (evaluation and demonstration questions). Pruning the corpus never drops a vector the
  evaluation still uses.
- Every vector is validated on load (length, finite values, norm); an invalid one is
  treated as missing.
"""

from __future__ import annotations

import hashlib
import sqlite3
from array import array
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

from app.modernization.embeddings import CacheKey, VectorError, validate_vector

CORPUS = "corpus"
EVAL = "eval"
OWNERS = (CORPUS, EVAL)


class CacheKeyMismatchError(RuntimeError):
    """The cache was built for another model, dimension, normalisation or index version."""


class NotAVectorCacheError(RuntimeError):
    """The file at the cache path is something else; it is never deleted."""


_KEY_FIELDS = frozenset({"model_id", "dimensions", "normalize", "index_version"})


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_vector_cache(path: Path) -> bool:
    """True when the file is a SQLite vector cache with a full cache key. Read-only."""
    if not path.is_file():
        return False
    try:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            names = {row[0] for row in connection.execute("SELECT name FROM meta")}
            connection.execute("SELECT text_hash, vector FROM vectors LIMIT 1")
    except sqlite3.Error:
        return False
    return names == _KEY_FIELDS


class VectorCache:
    def __init__(self, path: Path, key: CacheKey) -> None:
        self.path = path
        self.key = key
        self._read_only = False
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS vectors (
                    text_hash TEXT PRIMARY KEY,
                    vector BLOB NOT NULL,
                    input_units INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS refs (
                    text_hash TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    PRIMARY KEY (text_hash, owner)
                );
                """
            )
            stored = dict(connection.execute("SELECT name, value FROM meta").fetchall())
            expected = key.as_dict()
            if not stored:
                if connection.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]:
                    raise CacheKeyMismatchError("cache holds vectors without a cache key")
                connection.executemany(
                    "INSERT INTO meta (name, value) VALUES (?, ?)", sorted(expected.items())
                )
            elif stored != expected:
                raise CacheKeyMismatchError("cache key does not match; rebuild the cache")

    @classmethod
    def open_read_only(cls, path: Path, key: CacheKey) -> VectorCache | None:
        """Open an existing cache for reading only (the app's search path).

        Returns None when there is no vector cache at the path. Nothing is created,
        written or reset; every connection is opened with ``mode=ro``. A cache built for
        another key raises CacheKeyMismatchError.
        """
        if not is_vector_cache(path):
            return None
        cache = cls.__new__(cls)
        cache.path = path
        cache.key = key
        cache._read_only = True
        with closing(cache._connect()) as connection:
            stored = dict(connection.execute("SELECT name, value FROM meta").fetchall())
        if stored != key.as_dict():
            raise CacheKeyMismatchError("cache key does not match; rebuild the cache")
        return cache

    def _connect(self) -> sqlite3.Connection:
        if self._read_only:
            return sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
        return sqlite3.connect(self.path)

    @classmethod
    def reset(cls, path: Path, key: CacheKey) -> VectorCache:
        """Delete the cache file and start an empty one for this key.

        Only a file that is a vector cache (of any key) is deleted; any other file at
        the path is left alone and the reset is refused.
        """
        if path.exists() and not is_vector_cache(path):
            raise NotAVectorCacheError("the file at the cache path is not a vector cache")
        path.unlink(missing_ok=True)
        return cls(path, key)

    # Reads -------------------------------------------------------------------

    def get_many(self, hashes: Iterable[str]) -> dict[str, tuple[float, ...]]:
        """Valid vectors for the given hashes; missing or invalid ones are left out.

        The stored cache key is checked again on the same connection, so a file replaced
        by a cache for another key after opening is refused, never read (T2 AC6).
        """
        wanted = sorted(set(hashes))
        found: dict[str, tuple[float, ...]] = {}
        with closing(self._connect()) as connection:
            stored = dict(connection.execute("SELECT name, value FROM meta").fetchall())
            if stored != self.key.as_dict():
                raise CacheKeyMismatchError("cache key does not match; rebuild the cache")
            for start in range(0, len(wanted), 500):
                chunk = wanted[start : start + 500]
                marks = ",".join("?" * len(chunk))
                rows = connection.execute(
                    f"SELECT text_hash, vector FROM vectors WHERE text_hash IN ({marks})",  # noqa: S608
                    chunk,
                ).fetchall()
                for digest, blob in rows:
                    vector = self._decode(blob)
                    if vector is not None:
                        found[digest] = vector
        return found

    def get(self, digest: str) -> tuple[float, ...] | None:
        return self.get_many([digest]).get(digest)

    def _decode(self, blob: bytes) -> tuple[float, ...] | None:
        values = array("f")
        try:
            values.frombytes(blob)
            return validate_vector(values.tolist(), self.key.dimensions)
        except (TypeError, ValueError, VectorError):  # P05: a stored value of the wrong type
            return None

    def counts(self) -> dict[str, int]:
        with closing(self._connect()) as connection:
            result = {"vectors": connection.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]}
            for owner in OWNERS:
                result[owner] = connection.execute(
                    "SELECT COUNT(*) FROM refs WHERE owner = ?", (owner,)
                ).fetchone()[0]
        return result

    # Writes ------------------------------------------------------------------

    def put(self, digest: str, vector: tuple[float, ...], input_units: int, owner: str) -> None:
        """Store one vector as soon as it is embedded, so an interrupted run resumes."""
        if owner not in OWNERS:
            raise ValueError("unknown vector owner")
        checked = validate_vector(vector, self.key.dimensions)
        blob = array("f", checked).tobytes()
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT OR REPLACE INTO vectors (text_hash, vector, input_units) VALUES (?, ?, ?)",
                (digest, blob, max(int(input_units), 0)),
            )
            connection.execute(
                "INSERT OR IGNORE INTO refs (text_hash, owner) VALUES (?, ?)", (digest, owner)
            )

    def add_refs(self, hashes: Iterable[str], owner: str) -> None:
        """Mark already-cached vectors as used by an owner."""
        if owner not in OWNERS:
            raise ValueError("unknown vector owner")
        with closing(self._connect()) as connection, connection:
            connection.executemany(
                "INSERT OR IGNORE INTO refs (text_hash, owner) "
                "SELECT ?, ? WHERE EXISTS (SELECT 1 FROM vectors WHERE text_hash = ?)",
                [(digest, owner, digest) for digest in set(hashes)],
            )

    def retain(self, active: Iterable[str], owner: str) -> int:
        """Keep the owner's references to ``active`` only; drop vectors nobody uses.

        Run after a complete, successful pass so an interrupted run never discards
        usable vectors. Returns the number of vectors removed.
        """
        if owner not in OWNERS:
            raise ValueError("unknown vector owner")
        keep = set(active)
        with closing(self._connect()) as connection, connection:
            current = {
                row[0]
                for row in connection.execute(
                    "SELECT text_hash FROM refs WHERE owner = ?", (owner,)
                ).fetchall()
            }
            connection.executemany(
                "DELETE FROM refs WHERE text_hash = ? AND owner = ?",
                [(digest, owner) for digest in current - keep],
            )
            removed = connection.execute(
                "DELETE FROM vectors WHERE text_hash NOT IN (SELECT text_hash FROM refs)"
            ).rowcount
        return removed
