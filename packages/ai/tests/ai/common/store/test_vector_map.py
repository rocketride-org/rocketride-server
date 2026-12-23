"""The projection behind the ``project`` tool, on plain arrays."""

import numpy as np
import pytest
from ai.common.store import vector_map
from ai.common.store.vector_map import NoMap, pg_vector_values, project, sample_size


def _map(matrix, named=None, dims=None):
    """Project the rows of a matrix, their row number as the id and the object ID; return the answer."""
    vectors = {i: np.asarray(row, dtype=np.float32) for i, row in enumerate(matrix)}
    rows = [(i, i, 0, None) for i in vectors]
    chosen = None if named is None else [rows[i] for i in named]
    return project(rows, chosen, lambda ids: {i: vectors[i] for i in ids}, dims or len(matrix[0]))


def _xy(answer):
    """Return the positions alone."""
    return np.array([point[3:] for point in answer['points']])


@pytest.mark.parametrize('shape', [(200, 12), (30, 400)], ids=['more chunks', 'more values'])
def test_the_positions_are_the_first_two_principal_components(shape):
    """Compared with numpy's own decomposition of the centred data, up to the one scale both axes share."""
    matrix = np.random.default_rng(3).normal(size=shape) * np.linspace(5, 1, shape[1])
    answer = _map(matrix)
    centred = matrix.astype(np.float32).astype(np.float64)
    centred -= centred.mean(axis=0)
    left, values, axes = np.linalg.svd(centred, full_matrices=False)
    scores = left[:, :2] * values[:2] * np.sign([axis[np.argmax(np.abs(axis))] for axis in axes[:2]])
    np.testing.assert_allclose(_xy(answer), scores / np.abs(scores).max(), atol=2e-6)
    assert answer['explained'] == pytest.approx((values[:2] ** 2).sum() / (values**2).sum(), abs=1e-4)


def test_an_axis_points_where_its_largest_part_does():
    """Without a rule its sign would be up to the library, and a map could come back mirrored."""
    xy = _xy(_map([[0, 0], [10, 0], [20, 1], [30, 0]]))
    assert (np.diff(xy[:, 0]) > 0).all()
    assert xy[2, 1] == xy[:, 1].max()


@pytest.mark.parametrize('shape', [(40, 6), (6, 40)])
def test_the_smaller_product_is_decomposed(monkeypatch, shape):
    """At 16,000 values a vector the other one would take 2 GB."""
    sizes, eigh = [], np.linalg.eigh
    monkeypatch.setattr(np.linalg, 'eigh', lambda product: sizes.append(product.shape) or eigh(product))
    _map(np.random.default_rng(1).normal(size=shape))
    assert sizes == [(6, 6)]


@pytest.mark.parametrize('scale', [1e-30, 1.0, 1e30])
def test_the_size_of_the_values_does_not_matter(scale):
    """Neither tiny nor huge vectors leave the range or lose their shape."""
    matrix = np.random.default_rng(5).normal(size=(20, 6))
    np.testing.assert_allclose(_xy(_map(matrix * scale)), _xy(_map(matrix)), atol=2e-6)


def test_vectors_of_one_value_and_vectors_on_a_line_have_no_second_axis():
    """There is nothing to show on it, so it is 0 and not noise."""
    for matrix in ([[1], [2], [4]], [[1, 2, 3], [2, 4, 6], [4, 8, 12]], np.outer([1, 2, 4], [0.1, 0.7, 0.3, 0.9, 0.2])):
        xy = _xy(_map(matrix))
        assert (xy[:, 1] == 0).all() and xy[0, 0] < xy[1, 0] < xy[2, 0]


@pytest.mark.parametrize('value', [0.0, 0.1, 3e38])
def test_chunks_that_are_all_the_same_make_no_map(value):
    """Zero vectors too; the sentence names no number of them."""
    with pytest.raises(NoMap, match='every sampled chunk has the same vector'):
        _map([[value] * 5] * 7)


def test_a_named_chunk_that_is_far_away_is_placed_outside_the_sample():
    """The scale is the sample's; a chunk that was not in it may lie beyond 1."""
    matrix = [[0, 0], [1, 0], [2, 0.5], [50, 0]]
    rows = [(i, i, 0, None) for i in range(4)]
    vectors = {i: np.asarray(row, dtype=np.float32) for i, row in enumerate(matrix)}
    answer = project(rows[:3], [rows[3]], lambda ids: {i: vectors[i] for i in ids}, 2)
    assert _xy(answer)[0, 0] > 10


def test_usable_vectors_after_unusable_ones_count():
    """Three in the fitted part are enough; two are not."""
    nan = float('nan')
    assert len(_map([[1, 2], [nan, 1], [2, 1], [5, 5]])['points']) == 3
    with pytest.raises(NoMap, match='the sample holds 2'):
        _map([[1, 2], [nan, 1], [2, 1]])


def test_the_limits_hold_at_every_width():
    """At most 5,000 chunks and 16 million values, never fewer than a map needs at the widest column."""
    assert [sample_size(9999, dims) for dims in (1, 384, 3200, 16000)] == [5000, 5000, 5000, 1000]
    assert sample_size(10, 384) == 10
    assert sample_size(5000, 16000) * 16000 <= vector_map.MAX_VALUES


def test_pgvector_values_are_read_from_its_binary_form():
    """Two 16-bit numbers, then big-endian float32; a NULL is None."""
    raw = memoryview(b'\x00\x02\x00\x00' + np.array([1.5, -2], dtype='>f4').tobytes())
    assert pg_vector_values(raw).tolist() == [1.5, -2]
    assert pg_vector_values(None) is None
