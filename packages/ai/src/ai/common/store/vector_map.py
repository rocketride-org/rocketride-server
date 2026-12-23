# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A seeded sample of a collection's chunks, and their positions on a 2-D map.

What the vector door (``ai.doors.vector``) and ``store_postgres`` share: the
Postgres statements, the limits, and the projection, a principal component
analysis (PCA) in numpy. A vector is read, used and dropped here: what is
returned names chunks and gives numbers between about -1 and 1.
"""

from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np

#: The most chunks one sample holds: as JSON they fit one 1 MiB door reply unless their IDs and paths are long.
MAX_SAMPLE = 5000

#: The most vector values one map reads (64 MB as float32): a wide collection is sampled less, 1,000 chunks at 16,000.
MAX_VALUES = 16_000_000

#: The axes are fitted to the first chunks of the sample, at most this many and this many values (64 MB as float64);
#: the sample is in random order, so they are a sample too. The rest is placed on the same axes.
FIT_CHUNKS = 2000
FIT_VALUES = 8_000_000

#: The vector values read and placed at a time.
BATCH_VALUES = 1_000_000

#: The fewest chunks that make a map.
MIN_CHUNKS = 3

#: The most chunks one call may name to be placed.
MAX_NAMED = 1000

#: The database's time limit for one sample or map, in seconds.
STATEMENT_SECONDS = 30

#: The Postgres statements; ``where`` takes the caller's bound values first. The order is a hash of the chunk's key
#: under the seed: the same chunks come first whenever they are asked for, and a chunk written again keeps its place.
PG_SQL = {
    'count_chunks': 'SELECT COUNT(*) FROM {collection} WHERE {where_clause}',
    'sample_chunks': (
        'SELECT id, objectId, chunkId, parent FROM {collection} WHERE {where_clause} ORDER BY '
        "pg_catalog.hashtextextended(pg_catalog.concat(objectId, ':', chunkId), %s), id LIMIT %s"
    ),
    'named_chunks': (
        'SELECT id, objectId, chunkId, parent FROM {collection} WHERE {where_clause} AND (objectId, chunkId) IN '
        '(SELECT k->>0, (k->>1)::bigint FROM jsonb_array_elements(%s::jsonb) AS k) ORDER BY objectId, chunkId, id'
    ),
    'chunk_vectors': 'SELECT id, vector_send(embedding) FROM {collection} WHERE id = ANY(%s)',
}

#: A chunk as the statements read it: (id, objectId, chunkId, parent).
Row = Tuple[Any, Any, Any, Any]


class NoMap(ValueError):
    """These chunks make no map; the text says why, for the caller."""


def pg_vector_values(raw: Any) -> Optional[np.ndarray]:
    """A vector as pgvector's ``vector_send`` writes it: two 16-bit numbers, then big-endian float32 values."""
    return None if raw is None else np.frombuffer(bytes(raw), dtype='>f4', offset=4)


def sample_size(limit: int, dims: int) -> int:
    """How many chunks of ``dims`` values a map of at most ``limit`` chunks reads."""
    return min(limit, MAX_SAMPLE, MAX_VALUES // max(dims, 1))


def _batches(
    rows: Sequence[Row], read: Callable[[List[Any]], Dict[Any, Any]], dims: int
) -> Iterator[Tuple[List[Row], np.ndarray]]:
    """The rows whose vector has ``dims`` finite values, some at a time, with a matrix of those vectors."""
    size = max(1, BATCH_VALUES // dims)
    for start in range(0, len(rows), size):
        batch = rows[start : start + size]
        vectors = read([row[0] for row in batch])
        good = [
            (row, vector)
            for row in batch
            if (vector := vectors.get(row[0])) is not None and len(vector) == dims and np.isfinite(vector).all()
        ]
        if good:
            yield [row for row, _ in good], np.array([vector for _, vector in good], dtype=np.float64)


class _Axes:
    """The two directions in which a set of vectors differs most, and the scale that puts the set within -1 and 1."""

    def __init__(self, matrix: np.ndarray) -> None:
        """
        Fit the axes to the rows of a matrix.

        Raises:
            NoMap: The rows are all the same.
        """
        if (matrix == matrix[0]).all():
            raise NoMap('every sampled chunk has the same vector, so there is nothing to tell apart on a map')
        self.center = matrix.mean(axis=0)
        matrix = matrix - self.center
        # The smaller of the two products has the same leading values; eigh gives them in ascending order
        wide = matrix.shape[1] > matrix.shape[0]
        values, vectors = np.linalg.eigh(matrix @ matrix.T if wide else matrix.T @ matrix)
        values, vectors = values[::-1][:2], vectors[:, ::-1][:, :2]
        axes = np.zeros((matrix.shape[1], 2))
        for index, value in enumerate(values):
            # Vectors that differ along one line only have no second axis: every point keeps 0 there
            if value > values[0] * 1e-12:
                axis = matrix.T @ vectors[:, index] if wide else vectors[:, index]
                axis = axis / np.linalg.norm(axis)
                # An axis has no direction of its own: its largest part points up
                axes[:, index] = axis * np.sign(axis[np.argmax(np.abs(axis))])
        self.scale = float(np.abs(matrix @ axes).max())
        self.axes = axes
        self.explained = float(np.clip(values.sum() / np.square(matrix).sum(), 0, 1))

    def place(self, matrix: np.ndarray) -> List[List[float]]:
        """The position of each row, to six decimals (adding 0 turns -0.0 into 0.0)."""
        return (np.round((matrix - self.center) @ self.axes / self.scale, 6) + 0.0).tolist()


def project(
    sample: Sequence[Row],
    named: Optional[Sequence[Row]],
    read: Callable[[List[Any]], Dict[Any, Any]],
    dims: int,
) -> Dict[str, Any]:
    """
    Place chunks on the map of a sample.

    Args:
        sample: The sample, at most ``sample_size`` rows; the axes are fitted to its first ones.
        named: The chunks to place instead of the sample's own.
        read: Returns the vectors of some row ids, by id; a row without one is left out or None.
        dims: The width of the collection's vectors; a row of another width is skipped.

    Returns:
        ``points``: (objectId, chunkId, parent, x, y) of each placed chunk; ``skipped``: how many had no usable
        vector; ``explained``: the share of the fitted vectors' variance the two axes show.

    Raises:
        NoMap: Fewer than MIN_CHUNKS usable vectors, or all of them the same.
    """
    fit = list(sample[: max(MIN_CHUNKS, min(FIT_CHUNKS, FIT_VALUES // dims))])
    fitted = list(_batches(fit, read, dims))
    rows = [row for batch, _ in fitted for row in batch]
    if len(rows) < MIN_CHUNKS:
        raise NoMap(f'a map needs at least {MIN_CHUNKS} chunks with a vector; the sample holds {len(rows)}')
    matrix = np.concatenate([part for _, part in fitted])
    del fitted
    axes = _Axes(matrix)

    points: List[Tuple[Any, ...]] = []
    if named is None:
        points += [(*row[1:], *spot) for row, spot in zip(rows, axes.place(matrix))]
    del matrix
    for batch, part in _batches(sample[len(fit) :] if named is None else named, read, dims):
        points += [(*row[1:], *spot) for row, spot in zip(batch, axes.place(part))]
    placed = len(sample if named is None else named)
    return {'points': points, 'skipped': placed - len(points), 'explained': round(axes.explained, 4)}
