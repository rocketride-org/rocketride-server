# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""Lane-handler tests for the tool_filesystem sink."""

from __future__ import annotations

import json
import sys
from unittest.mock import MagicMock

import pytest
from test_sink_naming import _fs, _install_iinstance_stubs, _sink_instance


# ---------------------------------------------------------------------------
# documents lane
# ---------------------------------------------------------------------------


def test_documents_lane_stores_txt_even_for_named_object():
    # page_content is parsed text, so a parsed report.pdf stores as report.txt.
    fs = _fs()
    inst = _sink_instance(fs, name='report.pdf', object_id='obj-123')
    inst.writeDocuments([MagicMock(page_content='parsed text')])
    (path_arg, data_arg), _ = fs.write.call_args
    assert path_arg == 'output/report.txt' and data_arg == b'parsed text'


def test_documents_nameless_uses_object_id_txt():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='d7')
    inst.writeDocuments([MagicMock(page_content='x')])
    (path_arg, _d), _ = fs.write.call_args
    assert path_arg == 'output/d7.txt'


def test_documents_multi_doc_emits_one_json_ref_per_file():
    fs = _fs()
    inst = _sink_instance(fs, name='a.txt', object_id='obj-x')
    result = inst.writeDocuments([MagicMock(page_content='one'), MagicMock(page_content='two')])
    assert result == 'PREVENT_DEFAULT'
    paths = [c.args[0] for c in fs.write.call_args_list]
    assert paths == ['output/a_0.txt', 'output/a_1.txt']
    payloads = [c.args[0] for c in inst.instance.writeJson.call_args_list]
    assert payloads == [{'path': '.node-storage/output/a_0.txt'}, {'path': '.node-storage/output/a_1.txt'}]


def test_documents_single_doc_has_no_index_suffix():
    fs = _fs()
    inst = _sink_instance(fs, name='a.txt', object_id='obj-x')
    inst.writeDocuments([MagicMock(page_content='only')])
    (path_arg, _d), _ = fs.write.call_args
    assert path_arg == 'output/a.txt'


def test_documents_persists_without_listener_but_does_not_emit():
    fs = _fs()
    inst = _sink_instance(fs, name='a.txt', listeners=())
    inst.writeDocuments([MagicMock(page_content='hello')])
    fs.write.assert_called_once()  # still persisted
    inst.instance.writeJson.assert_not_called()  # nothing to emit to


# ---------------------------------------------------------------------------
# text / table lanes — content is markdown, so .md wins over the source ext
# ---------------------------------------------------------------------------


def test_text_lane_forces_md_even_for_named_object():
    # A report.pdf routed through the TEXT lane must be saved as .md because the
    # content is now markdown. The old code let the source .pdf extension win.
    fs = _fs()
    inst = _sink_instance(fs, name='report.pdf', object_id='obj-123')
    result = inst.writeText('# heading')
    assert result == 'PREVENT_DEFAULT'
    (path_arg, data_arg), _ = fs.write.call_args
    assert path_arg == 'output/report.md' and data_arg == b'# heading'


def test_table_lane_forces_md_even_for_named_object():
    fs = _fs()
    inst = _sink_instance(fs, name='sheet.xlsx', object_id='obj-7')
    result = inst.writeTable('| a | b |')
    assert result == 'PREVENT_DEFAULT'
    (path_arg, _d), _ = fs.write.call_args
    assert path_arg == 'output/sheet.md'


def test_text_lane_nameless_uses_object_id():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='t1')
    inst.writeText('some text')
    (path_arg, data_arg), _ = fs.write.call_args
    assert path_arg == 'output/t1.md' and data_arg == b'some text'


# ---------------------------------------------------------------------------
# media lanes — streamed to the store, extension from mime
# ---------------------------------------------------------------------------


def test_image_streams_to_store_and_emits_on_end():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='img1')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'rest')
    fs.open_write.assert_called_once()  # opened lazily on first non-empty chunk
    fs.write.assert_not_called()  # streamed, never one-shot
    result = inst.writeImage(AVI_ACTION.END, 'image/png', b'')
    assert result == 'PREVENT_DEFAULT'
    fs.close_write.assert_called_once()
    ((_handle, stream),) = fs.streams.items()
    assert stream['path'] == 'output/img1.png'
    assert b''.join(stream['chunks']) == b'\x89PNGrest'
    (payload,), _ = inst.instance.writeJson.call_args
    assert payload == {'path': '.node-storage/output/img1.png'}


def test_audio_uses_mime_extension():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='a1')
    from rocketlib import AVI_ACTION

    inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    inst.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'RIFF')
    inst.writeAudio(AVI_ACTION.END, 'audio/wav', b'')
    ((_handle, stream),) = fs.streams.items()
    assert stream['path'] == 'output/a1.wav'
    assert b''.join(stream['chunks']) == b'RIFF'


def test_video_streams_with_mime_extension():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='v1')
    from rocketlib import AVI_ACTION

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'ftyp')
    result = inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')
    assert result == 'PREVENT_DEFAULT'
    ((_handle, stream),) = fs.streams.items()
    assert stream['path'] == 'output/v1.mp4'
    assert b''.join(stream['chunks']) == b'ftyp'


def test_empty_media_stream_writes_no_file():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='e1')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'')  # empty chunk
    inst.writeImage(AVI_ACTION.END, 'image/png', b'')
    fs.open_write.assert_not_called()  # nothing was ever opened
    fs.close_write.assert_not_called()
    inst.instance.writeJson.assert_not_called()


def test_new_begin_discards_half_written_prior_stream():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='s1')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'partial')
    # A fresh BEGIN before END must discard the aborted stream: its handle dropped uncommitted, nothing deleted
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    fs.discard_write.assert_called_once_with('h1')
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()


def test_open_discards_stream_the_previous_object_left_unfinished():
    fs = _fs()
    inst = _sink_instance(fs, name='track.wav', object_id='a1')
    from rocketlib import AVI_ACTION

    inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    inst.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'RIFF')  # aborted: no END
    inst.open(MagicMock())  # engine opens the next object
    fs.discard_write.assert_called_once_with('h1')  # stale handle dropped, never committed
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()  # the uncommitted write never became a file
    inst.instance.writeJson.assert_not_called()


def test_close_discards_a_stream_no_later_object_would_sweep():
    """The last object of a run gets no following open(), so close() is the only sweep; it runs on cancel too."""
    fs = _fs()
    inst = _sink_instance(fs, name='track.wav', object_id='a9')
    from rocketlib import AVI_ACTION

    inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    inst.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'RIFF')  # cut off: no END
    inst.close()
    fs.discard_write.assert_called_once_with('h1')
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()
    inst.instance.writeJson.assert_not_called()  # nothing was completed, so nothing is claimed


def test_close_under_overwrite_discards_the_staging_handle_and_deletes_nothing():
    """Under overwrite the destination must survive a run that ended mid-stream."""
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='o9', on_conflict='overwrite')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    inst.close()
    # The staging handle is dropped uncommitted: neither the sibling nor the destination is a delete target
    assert fs.streams['h1']['path'] == 'output/o9.png.part-o9'
    fs.discard_write.assert_called_once_with('h1')
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()
    fs.rename.assert_not_called()


def test_close_without_any_stream_is_a_noop():
    """Nothing in flight: close closes, discards and deletes nothing."""
    fs = _fs()
    inst = _sink_instance(fs, name='a.txt')
    inst.close()
    fs.close_write.assert_not_called()
    fs.discard_write.assert_not_called()
    fs.delete.assert_not_called()


def test_flush_releases_nothing_however_often_it_runs():
    """A flush mid-stream, twice, keeps the stream: it ends afterwards and is committed once."""
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='f1')
    from rocketlib import AVI_ACTION

    # Two flushes while the stream is still arriving: its handle stays open and nothing is deleted
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    if hasattr(inst, 'flush'):
        inst.flush()
        inst.flush()
    fs.close_write.assert_not_called()
    fs.discard_write.assert_not_called()
    fs.delete.assert_not_called()

    # The rest of the stream lands in the same handle, which END commits once
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'rest')
    inst.writeImage(AVI_ACTION.END, 'image/png', b'')
    fs.close_write.assert_called_once()
    ((_handle, stream),) = fs.streams.items()
    assert b''.join(stream['chunks']) == b'\x89PNGrest'
    assert [c.args[0] for c in inst.instance.writeJson.call_args_list] == [{'path': '.node-storage/output/f1.png'}]


@pytest.fixture
def on_engine_base(monkeypatch):
    """The node class built on the engine's own base, which settles a stream before the node's close body.

    The package import can give a class built on a bare stub base: another
    module of this suite imports the node at collection time under one and the
    module stays cached. This loads the node's source again, under its own
    module name, against the engine's ``rocketlib``; the module is dropped after
    the test.
    """
    import importlib.util
    from pathlib import Path

    from test_sink_naming import _install_iinstance_stubs

    # The engine's base is the one with the settle; without it there is nothing to test here
    import rocketlib

    if not hasattr(getattr(rocketlib, 'IInstanceBase', None), '_avi_settle_lanes'):
        pytest.skip('the engine rocketlib is not importable in this process')

    # Load IInstance.py inside the node package (its relative imports resolve there)
    _install_iinstance_stubs()
    source = Path(__file__).parents[2] / 'src' / 'nodes' / 'tool_filesystem' / 'IInstance.py'
    spec = importlib.util.spec_from_file_location('tool_filesystem._on_engine_base', source)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module.IInstance


def _declared(size: int) -> bytes:
    """An image BEGIN payload declaring the stream's byte count, as the engine's descriptor does."""
    return json.dumps({'size': size}).encode()


def test_a_complete_stream_without_its_end_is_committed_at_close_not_deleted(on_engine_base):
    """Every declared byte arrived but no END: close settles it (commit and reference), then sweeps nothing."""
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='c1', instance_class=on_engine_base)
    from rocketlib import AVI_ACTION

    # The whole declared stream arrives; the producer never sends END
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', _declared(4))
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'\x89PNG')

    # The base settles before the node's own close body: the file is committed, never deleted
    inst.instance.currentObject.objectFailed = False
    inst.close()
    fs.close_write.assert_called_once()
    fs.discard_write.assert_not_called()
    fs.delete.assert_not_called()
    assert [c.args[0] for c in inst.instance.writeJson.call_args_list] == [{'path': '.node-storage/output/c1.png'}]


def test_a_failed_objects_stream_is_discarded_not_committed(on_engine_base):
    """A failed or cancelled object settles nothing: close discards its write and claims nothing."""
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='c2', instance_class=on_engine_base)
    from rocketlib import AVI_ACTION

    # The whole declared stream arrives, but the object failed
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', _declared(4))
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    inst.instance.currentObject.objectFailed = True
    inst.close()
    fs.discard_write.assert_called_once_with('h1')
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()
    inst.instance.writeJson.assert_not_called()


def test_close_logs_a_handle_that_will_not_discard_by_type_only(monkeypatch):
    """A failed discard in close is logged by its type, never its text, deletes nothing, and close does not raise."""
    fs = _fs()
    inst = _sink_instance(fs, name='track.wav', object_id='h1')
    from rocketlib import AVI_ACTION

    import tool_filesystem.IInstance as instance_module

    warned = []
    monkeypatch.setattr(instance_module, 'warning', lambda message: warned.append(message))
    fs.discard_write.side_effect = OSError('handle stuck at /srv/secret')

    # A stream cut off mid-way, whose handle refuses to be discarded
    inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    inst.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'RIFF')
    inst.close()
    assert any('OSError' in message for message in warned), warned
    assert not any('handle stuck' in message or '/srv/secret' in message for message in warned), warned
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()


def test_open_does_not_leak_state_between_objects():
    fs = _fs()
    inst = _sink_instance(fs, name='a.txt', object_id='obj-a')
    inst.writeText('one')
    inst.open(MagicMock())  # engine opens the next object
    inst.writeText('two')
    payloads = [c.args[0]['path'] for c in inst.instance.writeJson.call_args_list]
    # _fs() reports no existing paths, so both writes resolve the same name.
    assert payloads == ['.node-storage/output/a.md', '.node-storage/output/a.md']


def test_media_blank_mime_falls_back_to_source_extension():
    fs = _fs()
    inst = _sink_instance(fs, name='clip.mov', object_id='v9')
    from rocketlib import AVI_ACTION

    inst.writeVideo(AVI_ACTION.BEGIN, '', b'')
    inst.writeVideo(AVI_ACTION.WRITE, '', b'ftyp')
    inst.writeVideo(AVI_ACTION.END, '', b'')
    ((_handle, stream),) = fs.streams.items()
    assert stream['path'] == 'output/clip.mov'


def test_media_unmappable_mime_nameless_falls_back_to_bin():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='v1')
    from rocketlib import AVI_ACTION

    mime = 'application/vnd.acme.report'
    inst.writeVideo(AVI_ACTION.BEGIN, mime, b'')
    inst.writeVideo(AVI_ACTION.WRITE, mime, b'x')
    inst.writeVideo(AVI_ACTION.END, mime, b'')
    ((_handle, stream),) = fs.streams.items()
    assert stream['path'] == 'output/v1.bin'


def test_named_source_with_conflicting_mime_mime_wins():
    fs = _fs()
    # Source named photo.jpg but the stream is declared image/png: the stored
    # extension must match the actual bytes, not the stale source name.
    inst = _sink_instance(fs, name='photo.jpg', object_id='p1')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    inst.writeImage(AVI_ACTION.END, 'image/png', b'')
    ((_handle, stream),) = fs.streams.items()
    assert stream['path'] == 'output/photo.png'


# ---------------------------------------------------------------------------
# emitUrl end to end
# ---------------------------------------------------------------------------


def test_emit_url_lands_in_json_payload():
    fs = _fs()
    inst = _sink_instance(fs, name='report.pdf', object_id='obj-1', emit_url=True)
    inst.writeText('# heading')
    (payload,), _ = inst.instance.writeJson.call_args
    assert payload == {'path': '.node-storage/output/report.md', 'url': 'https://x/task/fetch?token=t'}


def test_no_url_key_when_emit_url_off():
    fs = _fs()
    inst = _sink_instance(fs, name='report.pdf', object_id='obj-1', emit_url=False)
    inst.writeText('# heading')
    (payload,), _ = inst.instance.writeJson.call_args
    assert 'url' not in payload


def test_media_stream_ops_go_through_the_files_door_in_order():
    # The handle lives on the server (self.files, plan 5.7): open, every chunk
    # and the close reach the same door, in order, on the same handle
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='loop1')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'\x89PNG')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'\xde\xad')
    inst.writeImage(AVI_ACTION.END, 'image/png', b'')

    fs.open_write.assert_called_once()
    assert [c.args[0] for c in fs.write_chunk.call_args_list] == ['h1', 'h1']
    fs.close_write.assert_called_once_with('h1')
    assert fs.streams['h1']['chunks'] == [b'\x89PNG', b'\xde\xad']


def test_abort_survives_a_failed_discard_and_deletes_nothing():
    # A failed discard on an aborted stream does not stop the next stream, and still commits nothing:
    # the handle left open is discarded by the binding's end
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='s2')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'partial')
    fs.discard_write.side_effect = RuntimeError('discard boom')
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')  # abort path
    fs.discard_write.assert_called_once_with('h1')
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()


def test_end_close_failure_deletes_partial_and_raises():
    # On END, a failed commit leaves an incomplete file: delete it, propagate
    # the error (engine marks the object failed), and emit no reference.
    import pytest

    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='s3')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'partial')
    fs.close_write.side_effect = RuntimeError('close boom')
    with pytest.raises(RuntimeError, match='close boom'):
        inst.writeImage(AVI_ACTION.END, 'image/png', b'')
    fs.delete.assert_called_once_with('output/s3.png')
    inst.instance.writeJson.assert_not_called()


# ---------------------------------------------------------------------------
# overwrite stages the stream and swaps it in only when it is complete
#
# open_write is itself destructive, so writing straight to the destination would leave a
# failed stream's file neither old nor new.
# ---------------------------------------------------------------------------


def test_overwrite_streams_to_a_sibling_and_renames_on_success():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='o1', on_conflict='overwrite')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'bytes')
    inst.writeImage(AVI_ACTION.END, 'image/png', b'')

    (opened,), _ = fs.open_write.call_args
    assert opened == 'output/o1.png.part-o1', 'the destination must not be opened directly'
    (src, dst), kwargs = fs.rename.call_args
    assert (src, dst) == ('output/o1.png.part-o1', 'output/o1.png') and kwargs == {'overwrite': True}


def test_overwrite_leaves_the_destination_alone_when_the_stream_fails():
    """The whole point: a failed replacement must not damage what was already there."""
    fs = _fs()
    fs.close_write.side_effect = RuntimeError('commit failed')
    inst = _sink_instance(fs, has_name=False, object_id='o2', on_conflict='overwrite')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'bytes')
    with pytest.raises(RuntimeError, match='commit failed'):
        inst.writeImage(AVI_ACTION.END, 'image/png', b'')

    fs.rename.assert_not_called()  # nothing was swapped in
    (deleted,), _ = fs.delete.call_args
    assert deleted == 'output/o2.png.part-o2', 'only the staging file may be removed'


def test_overwrite_abort_discards_the_staging_handle_and_deletes_nothing():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='o3', on_conflict='overwrite')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'partial')
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')  # abort the first stream

    assert fs.streams['h1']['path'] == 'output/o3.png.part-o3'
    fs.discard_write.assert_called_once_with('h1')
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()
    fs.rename.assert_not_called()


def test_unique_writes_straight_to_the_destination():
    """No staging where the path was probed free — there is nothing to protect."""
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='o4')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'bytes')
    inst.writeImage(AVI_ACTION.END, 'image/png', b'')

    (opened,), _ = fs.open_write.call_args
    assert opened == 'output/o4.png'
    fs.rename.assert_not_called()


def test_unique_abort_discards_its_handle():
    fs = _fs()
    inst = _sink_instance(fs, has_name=False, object_id='o5')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'partial')
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')

    # The write never became the file, so there is no partial to delete
    assert fs.streams['h1']['path'] == 'output/o5.png'
    fs.discard_write.assert_called_once_with('h1')
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()


def test_whitelist_rejecting_the_sibling_falls_back_to_writing_in_place():
    """A tight whitelist must not fail a pipeline that worked before staging existed."""
    import re

    fs = _fs()
    inst = _sink_instance(
        fs,
        has_name=False,
        object_id='o6',
        on_conflict='overwrite',
        path_patterns=[re.compile(r'^output/o6\.png$')],
    )
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'bytes')
    inst.writeImage(AVI_ACTION.END, 'image/png', b'')

    (opened,), _ = fs.open_write.call_args
    assert opened == 'output/o6.png'
    fs.rename.assert_not_called()


def test_in_place_overwrite_abort_never_deletes_the_destination():
    """Written in place (the whitelist rejects the sibling), an aborted stream leaves the existing file as it was."""
    import re

    fs = _fs()
    inst = _sink_instance(
        fs,
        has_name=False,
        object_id='o10',
        on_conflict='overwrite',
        path_patterns=[re.compile(r'^output/o10\.png$')],
    )
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'partial')
    inst.close()

    # The handle was on the destination itself: discarded, so its old content stands, and never deleted
    assert fs.streams['h1']['path'] == 'output/o10.png'
    fs.discard_write.assert_called_once_with('h1')
    fs.close_write.assert_not_called()
    fs.delete.assert_not_called()


def test_chunk_write_failure_discards_the_stream():
    """A failed chunk must not leave the handle open, and commits nothing."""
    fs = _fs()
    fs.write_chunk.side_effect = RuntimeError('chunk failed')
    order = []
    for name in ('close_write', 'discard_write', 'delete'):
        getattr(fs, name).side_effect = (lambda n: lambda *a, **k: order.append((n, a)))(name)
    inst = _sink_instance(fs, has_name=False, object_id='o7')
    from rocketlib import AVI_ACTION

    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    with pytest.raises(RuntimeError, match='chunk failed'):
        inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'bytes')

    # The handle is discarded, once and alone: never committed, and nothing to delete after it
    assert order == [('discard_write', ('h1',))], order
    assert not inst._media_streams.get('image'), 'the stream must not stay pending'


def test_failed_cleanup_is_reported_not_swallowed():
    """An undeletable leftover must at least be named, or it is only found by hand."""
    fs = _fs()
    fs.close_write.side_effect = RuntimeError('close failed')
    fs.delete.side_effect = RuntimeError('still open')
    inst = _sink_instance(fs, has_name=False, object_id='o8', on_conflict='overwrite')
    # The node's module as this test's instance was built from it (the harness put its package in place)
    import tool_filesystem.IInstance as mod
    from rocketlib import AVI_ACTION

    said = []
    original = mod.warning
    mod.warning = lambda msg: said.append(msg)
    try:
        inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
        inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'bytes')
        with pytest.raises(RuntimeError, match='close failed'):
            inst.writeImage(AVI_ACTION.END, 'image/png', b'')
    finally:
        mod.warning = original

    (attempted,), _ = fs.delete.call_args
    assert attempted == 'output/o8.png.part-o8', 'the staging path is what cleanup must try to remove'
    assert any('o8.png.part-o8' in m for m in said), f'the leftover path must be named: {said}'


# ---------------------------------------------------------------------------
# the reported path (nodes/test/test_filestore_path.py reads it back end to end)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('store_path', 'reported'),
    [
        ('output/a.md', '.node-storage/output/a.md'),
        ('deep/er/a.md', '.node-storage/deep/er/a.md'),
        ('@me/out/a.md', '@me/.node-storage/out/a.md'),
        ('@Alpha/out/a.md', '@Alpha/.node-storage/out/a.md'),
        ('=team/t-1/out/a.md', '=team/t-1/.node-storage/out/a.md'),
        # Spelled as the server normalizes before it reads the scope word
        ('/@Alpha/out/a.md', '@Alpha/.node-storage/out/a.md'),
        ('./@Alpha//out/a.md', '@Alpha/.node-storage/out/a.md'),
        ('\\@Alpha\\out\\a.md', '@Alpha/.node-storage/out/a.md'),
    ],
)
def test_caller_path_puts_the_folder_after_any_scope_word(store_path, reported):
    _install_iinstance_stubs()
    from tool_filesystem.IInstance import caller_path

    assert caller_path(store_path) == reported


@pytest.mark.parametrize(
    ('store_path', 'reported'),
    [
        ('output/a.md', '.node-storage/org-1/output/a.md'),
        ('@me/out/a.md', '@me/.node-storage/org-1/out/a.md'),
        ('@ME/out/a.md', '@ME/.node-storage/org-1/out/a.md'),
        ('@Alpha/out/a.md', '@Alpha/.node-storage/out/a.md'),
        ('@org/out/a.md', '@org/.node-storage/out/a.md'),
        ('=team/t-1/out/a.md', '=team/t-1/.node-storage/out/a.md'),
    ],
)
def test_caller_path_includes_org_only_for_user_scope(store_path, reported):
    _install_iinstance_stubs()
    from tool_filesystem.IInstance import caller_path

    assert caller_path(store_path, 'org-1') == reported
