# =============================================================================
# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Instance handler for the doors probe: one call, one script, one report.

The call's text is a JSON script, ``{"ops": [{"op": "<name>", ...}, ...]}``.
Each operation drives one door the way a node would (``self.settings``,
``self.caller``, ``self.state``, ``self.files``, ``self.logger()``) or tries
to step outside it (a forged binding, a door kept past its call, a write to
a read-only view). A ``state.*`` or ``files.*`` operation may name a
``scope`` word (``@team``, ``@org``, ``@<team name>``, anything else the test
wants refused): it then goes through ``self.state.at(scope)`` or
``self.files.at(scope)``, as a node chooses a scope. The node runs the
operations in order and forwards one JSON report:
``{"results": [{"op", "ok", "value" | "error"}, ...]}``, where ``error`` is
the exception's type and message. A script naming ``reportTo`` also writes
the report to that path through the unscoped ``self.files``: a run with no
caller (a scan) has nobody to forward it to. The node decides nothing about
what SHOULD be refused: the test owns the expectations, the probe only
reports what happened.

The three database doors (R7) take their operations the same way:
``db.*`` drives ``self.database``, ``vector.*`` ``self.vector`` and
``graph.*`` ``self.graph``, one method per operation. Each may choose its
scope as a node does: ``scope`` goes through ``.scope(word)`` (``''``
included, which is the door itself), and ``accessor`` (``team`` or ``org``)
through the door's ``.team`` or ``.org``; with neither it is the door itself.
A refusal is reported as its class and sentence, and a ``DoorQueryError``'s
``kind`` rides beside it. Rows and values are reported as the door returned
them; nothing the probe reports is a secret (``taskFile`` names which
database markers the task file holds, never its content).
"""

import base64
import datetime
import decimal
import json
import os
import re
import sys
from collections.abc import Mapping
from typing import Any, Callable, Dict, List, Optional

from rocketlib import ConfigError, IInstanceBase, NodeFiles, NodeState, getObject

from .IGlobal import IGlobal

# ==== Constants ==================================================================

#: An operation name: dotted words (``state.get``, ``forge.state.put``).
#: Each names the method ``_op_<name with '.' as '_'>``; nothing else is reachable.
_OP_NAME = re.compile(r'[A-Za-z]+(\.[A-Za-z]+)*')

#: The scope accessors a database, vector or graph operation may name in place of a word.
_ACCESSORS = ('team', 'org')

#: What no engine's task file may hold (R7 B11): a database URL, a database
#: setting's name, the OSS database folder. Compared lower-case; only WHICH
#: of them occur is reported, never the file's text.
_DB_MARKERS = ('postgresql://', 'postgres://', 'sqlite:///', 'rocketride_db_', 'rr_db_', '.node-db')

# ==== Helpers ====================================================================


def _plain(value: Any) -> Any:
    """
    A JSON-ready copy of a value read through a door.

    The caller's mappings are read-only views and its arrays tuples; the
    report carries plain dicts and lists.

    Args:
        value: Anything a door returned.

    Returns:
        The same value with every mapping a dict and every tuple a list.
    """
    # Step 1: a read-only mapping (MappingProxyType, a ConfigView) becomes a dict
    if isinstance(value, Mapping):
        return {str(name): _plain(member) for name, member in value.items()}
    # Step 2: a tuple (a frozen array, a NamedTuple) becomes a list
    if isinstance(value, (list, tuple)):
        return [_plain(member) for member in value]
    # Step 3: bytes are reported as base64 so the report stays JSON
    if isinstance(value, (bytes, bytearray)):
        return {'base64': base64.b64encode(bytes(value)).decode('ascii')}
    # Step 4: a database value the door converted (a decimal, a timestamp, a
    # date, a time) is reported in its text form
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    return value


def _refusal(error: BaseException) -> str:
    """The report's spelling of an exception: its type, then its message."""
    return f'{type(error).__name__}: {error}'


def _attempt(action: Callable[[], Any]) -> Dict[str, Any]:
    """
    Run one write that a read-only door must refuse, and record what happened.

    Args:
        action: The write.

    Returns:
        ``{"refused": True, "error": ...}`` when it raised, else ``{"refused": False}``.
    """
    try:
        action()
    except Exception as e:  # noqa: BLE001 - every refusal is reported, whatever its type
        return {'refused': True, 'error': _refusal(e)}
    return {'refused': False}


# ==== The instance ===============================================================


class IInstance(IInstanceBase):
    """
    Runs a call's script against the node's doors and forwards the report on the text lane.
    """

    IGlobal: IGlobal

    def writeText(self, text: str):
        """
        Run the script in ``text`` and forward the report.

        Args:
            text: ``{"ops": [...]}`` as JSON.
        """
        # Step 1: the script; one that does not parse is reported, not raised,
        # so the test reads the reason instead of a failed pipe
        try:
            script = json.loads(text)
            ops = script.get('ops') if isinstance(script, dict) else None
            if not isinstance(ops, list):
                raise ValueError('the script is {"ops": [...]}')
        except ValueError as e:
            self.instance.writeText(json.dumps({'results': [{'op': '', 'ok': False, 'error': _refusal(e)}]}))
            return self.preventDefault()

        # Step 2: every operation in order, each one's outcome recorded
        results: List[Dict[str, Any]] = [self._run(op) for op in ops]
        report = json.dumps({'results': results}, default=repr)

        # Step 3: a run with no caller has nobody to forward the report to: the
        # script names a file of the unscoped door to leave it in
        target = script.get('reportTo')
        if isinstance(target, str) and target:
            self.files.write(target, report.encode('utf-8'))

        # Step 4: the report replaces the script on the lane; preventDefault()
        # raises, so it goes after the forward it guards
        self.instance.writeText(report)
        return self.preventDefault()

    def _run(self, op: Any) -> Dict[str, Any]:
        """
        Run one operation.

        Args:
            op: ``{"op": "<name>", ...arguments}``.

        Returns:
            ``{"op", "ok": True, "value"}`` or ``{"op", "ok": False, "error"}``.
        """
        # Step 1: the operation's handler, by name: "state.lockedAppend" is
        # _op_state_lockedAppend; a name outside that pattern names nothing
        name = op.get('op') if isinstance(op, dict) else None
        handler = None
        if isinstance(name, str) and _OP_NAME.fullmatch(name):
            handler = getattr(self, '_op_' + name.replace('.', '_'), None)
        if handler is None:
            return {'op': name, 'ok': False, 'error': f'KeyError: no operation named {name!r}'}

        # Step 2: its outcome; a door's refusal is a result, never a failed call
        try:
            return {'op': name, 'ok': True, 'value': _plain(handler(op))}
        except Exception as e:  # noqa: BLE001 - the refusal IS the result being probed
            outcome: Dict[str, Any] = {'op': name, 'ok': False, 'error': _refusal(e)}

            # A statement the database refused names which of R10's errors it is
            kind = getattr(e, 'kind', None)
            if isinstance(kind, str):
                outcome['kind'] = kind
            return outcome

    # ---- What the node reads ---------------------------------------------------

    def _op_report(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """
        Everything the node can read about its call: caller, identity, config, settings.

        Returns:
            The caller (every field), ``config.node``, what the IGlobal saw in
            beginGlobal, the settings and their schema paths, the param keys,
            what ``IGlobal.config`` answers for a parameter read from the
            instance, the keys the view says the environment set, and the
            binding's trace id.
        """
        settings = self.settings

        # Step 1: a parameter read through the control's view, from the instance
        try:
            config_param = {'refused': False, 'value': self.IGlobal.config.greeting}
        except ConfigError as e:
            config_param = {'refused': True, 'error': _refusal(e)}

        # Step 2: the whole record
        return {
            'caller': self.caller._asdict(),
            'node': settings.node._asdict(),
            'global': self.IGlobal.observed,
            'configLabel': self.IGlobal.config.label,
            'configParam': config_param,
            'envKeys': sorted(self.IGlobal.config.env_keys),
            'settings': {key: settings[key] for key in settings},
            'settingsPaths': {key: settings.path_of(key) for key in settings},
            'paramKeys': sorted(settings.param_keys),
            'traceId': self.traceId,
        }

    def _op_processEnv(self, op: Dict[str, Any]) -> List[str]:
        """
        The NAMES of the engine process's environment variables, never their values.

        A node runs user code in this process, so what the server leaves in its
        environment is what any node could read; the test checks the names.
        """
        return sorted(os.environ)

    def _op_taskFile(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """
        Which database markers the engine's task file holds (R7 B11), never its text.

        The file is the one the engine runs, found on its command line as the
        data server finds it. A node runs user code in this process, so what
        the server writes there is what any node could read.

        Returns:
            ``{"found": bool, "markers": [the _DB_MARKERS it contains]}``.
        """
        # The engine's own lookup, so the probe reads exactly the file the engine read
        from ai.modules.data.data_server import task_file_path

        # Step 1: the file, when this engine was started with one
        path = task_file_path(sys.argv)
        if path is None or not os.path.isfile(path):
            return {'found': False, 'markers': []}

        # Step 2: which markers occur; the text itself never leaves this method
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            text = f.read().lower()
        return {'found': True, 'markers': [marker for marker in _DB_MARKERS if marker in text]}

    # ---- Sub-pipes ----------------------------------------------------------------

    def _sub_call(self, ops: List[Dict[str, Any]], caller: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """
        Run a script through a sub-pipe of this binding and return the nested report.

        Args:
            ops: The nested call's operations.
            caller: Fields to try to forge over this binding's caller on the
                sub-pipe. The attempt must be refused: there is no caller setter
                on the engine's API, so the write raises and the sub-pipe keeps
                the caller the engine carried from this pipe. None skips the
                attempt. Either way the nested probe's ``identity`` op reports
                the caller it actually got, which is this binding's.

        Returns:
            The nested call's results, as the nested probe reported them.

        Raises:
            LookupError: The sub-pipe returned no report.
            AssertionError: A forge attempt was NOT refused.
        """
        # The engine's default object, as tool_pipe opens its sub-pipeline: an
        # object URL must name a protocol the engine registered
        entry = getObject()

        # Step 1: a sub-pipe of THIS binding: same trace, and the same caller,
        # carried onto it by the engine inside getPipe()
        pipe = self.getPipe()
        try:
            if caller is not None:
                # The forge attempt, and the point of it: node code cannot say
                # who it is acting for. A write that succeeded would be the
                # failure, so it is reported as one
                envelope = dict(self.instance.caller or {})
                envelope.update(caller)
                try:
                    pipe.caller = envelope
                except AttributeError:
                    pass
                else:
                    raise AssertionError('the sub-pipe let node code set its caller')

            # Step 2: one object through the whole chain; the response node
            # of the sub-pipe leaves the nested report on the entry
            pipe.open(entry)
            pipe.writeText(json.dumps({'ops': ops}))
            pipe.close()
            response = entry.response.toDict()
        finally:
            # Step 3: the sub-pipe's instances end and its caller is cleared
            self.putPipe(pipe)

        # Step 4: the nested probe's own report
        texts = response.get('text') or []
        if not texts:
            raise LookupError(f'the sub-pipe returned no report (response keys: {sorted(response)})')
        return json.loads(texts[0])['results']

    def _op_subpipe(self, op: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Run ``ops`` in a sub-pipe of this binding; ``caller`` makes it try to forge one first, which must be refused."""
        return self._sub_call(list(op.get('ops') or []), op.get('caller'))

    def _op_recurse(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """
        Open a sub-pipe that opens a sub-pipe, ``depth`` times, until the engine refuses one.

        Returns:
            ``{"depth", "nested": <the nested call's results>}``, or
            ``{"bottom": True}`` at depth 0; a refused ``getPipe`` is the
            nested result's error at the level that hit it.
        """
        depth = int(op.get('depth') or 0)
        if depth <= 0:
            return {'bottom': True}
        return {'depth': depth, 'nested': self._sub_call([{'op': 'recurse', 'depth': depth - 1}])}

    # ---- self.state -------------------------------------------------------------

    def _state(self, op: Dict[str, Any]) -> NodeState:
        """The state door an operation names: ``self.state.at(scope)``, the default door without one."""
        return self.state.at(op.get('scope'))

    def _op_state_get(self, op: Dict[str, Any]) -> Any:
        """``self.state[.at(scope)].get(key, default)``."""
        return self._state(op).get(op['key'], op.get('default'))

    def _op_state_put(self, op: Dict[str, Any]) -> None:
        """``self.state[.at(scope)].put(key, value, ttl)``."""
        self._state(op).put(op['key'], op.get('value'), op.get('ttl'))

    def _op_state_delete(self, op: Dict[str, Any]) -> bool:
        """``self.state[.at(scope)].delete(key)``."""
        return self._state(op).delete(op['key'])

    def _op_state_incr(self, op: Dict[str, Any]) -> int:
        """``self.state[.at(scope)].incr(key, amount, ttl)``."""
        return self._state(op).incr(op['key'], op.get('amount', 1), op.get('ttl'))

    def _op_state_lockedAppend(self, op: Dict[str, Any]) -> List[Any]:
        """
        A read-modify-write under ``self.state[.at(scope)].lock``: append ``value`` to the list at ``key``.

        Returns:
            The list as written.
        """
        key, door = op['key'], self._state(op)
        with door.lock(key):
            # Step 1: the current list (absent = empty), then the new one written back
            items = list(door.get(key) or [])
            items.append(op.get('value'))
            door.put(key, items)
        return items

    # ---- self.files -------------------------------------------------------------

    def _files(self, op: Dict[str, Any]) -> NodeFiles:
        """The files door an operation names: ``self.files.at(scope)``, the default door without one."""
        return self.files.at(op.get('scope'))

    def _op_files_write(self, op: Dict[str, Any]) -> int:
        """``self.files[.at(scope)].write(path, text)``; returns the bytes written."""
        # The text as UTF-8, through the door the operation names
        data = op.get('text', '').encode('utf-8')
        self._files(op).write(op['path'], data)
        return len(data)

    def _op_files_read(self, op: Dict[str, Any]) -> str:
        """``self.files[.at(scope)].read(path)`` decoded as UTF-8."""
        return self._files(op).read(op['path']).decode('utf-8')

    def _op_files_putJson(self, op: Dict[str, Any]) -> int:
        """``self.files[.at(scope)].put_json(path, value)``."""
        return self._files(op).put_json(op['path'], op.get('value'))

    def _op_files_getJson(self, op: Dict[str, Any]) -> Any:
        """``self.files[.at(scope)].get_json(path)``."""
        return self._files(op).get_json(op['path'])

    def _op_files_stream(self, op: Dict[str, Any]) -> int:
        """
        A streaming write: ``open_write``, one ``write_chunk`` per chunk, ``close_write``.

        Returns:
            The bytes written.
        """
        # Step 1: one write handle on the door the operation names
        door = self._files(op)
        handle = door.open_write(op['path'])
        written = 0
        try:
            # Step 2: each chunk is its own request
            for chunk in op.get('chunks', []):
                written += door.write_chunk(handle, str(chunk).encode('utf-8'))
        finally:
            # Step 3: the close commits, even after a refused chunk
            door.close_write(handle)
        return written

    def _op_files_list(self, op: Dict[str, Any]) -> List[str]:
        """``self.files[.at(scope)].list_dir(path)``: the entry names, sorted."""
        listing = self._files(op).list_dir(op.get('path', ''))
        return sorted(str(entry.get('name')) for entry in listing.get('entries', []))

    def _op_files_stat(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.files[.at(scope)].stat(path)``."""
        return self._files(op).stat(op.get('path', ''))

    def _op_files_mkdir(self, op: Dict[str, Any]) -> None:
        """``self.files[.at(scope)].mkdir(path)``."""
        self._files(op).mkdir(op['path'])

    def _op_files_rename(self, op: Dict[str, Any]) -> None:
        """``self.files[.at(scope)].rename(old, new, overwrite)``."""
        self._files(op).rename(op['old'], op['new'], bool(op.get('overwrite')))

    def _op_files_delete(self, op: Dict[str, Any]) -> None:
        """``self.files[.at(scope)].delete(path)``."""
        self._files(op).delete(op['path'])

    def _op_files_url(self, op: Dict[str, Any]) -> str:
        """``self.files[.at(scope)].get_url(path, expires_in)``."""
        return self._files(op).get_url(op['path'], op.get('expiresIn'))

    # ---- self.database, self.vector, self.graph ---------------------------------

    @staticmethod
    def _scoped(door: Any, op: Dict[str, Any]) -> Any:
        """
        The door an operation names: ``.team``/``.org`` by ``accessor``, ``.scope(word)`` by ``scope``.

        Args:
            door: ``self.database``, ``self.vector`` or ``self.graph``.
            op: The operation; ``scope`` (any word, ``''`` included) or
                ``accessor`` (``team`` or ``org``), or neither for the door itself.

        Returns:
            The door to call.

        Raises:
            KeyError: An accessor the doors do not offer.
        """
        # Step 1: an accessor is the door's own attribute; only the two it offers
        accessor = op.get('accessor')
        if accessor is not None:
            if accessor not in _ACCESSORS:
                raise KeyError(f'no accessor named {accessor!r}; the doors offer .team and .org')
            return getattr(door, accessor)

        # Step 2: a scope word, refused by the door itself when it is no word
        if 'scope' in op:
            return door.scope(op['scope'])
        return door

    @staticmethod
    def _options(op: Dict[str, Any], names: Dict[str, str]) -> Dict[str, Any]:
        """
        The keyword arguments an operation sets, by the door's own names; an absent one keeps the door's default.

        Args:
            op: The operation.
            names: The operation's key -> the method's keyword (``maxRows`` -> ``max_rows``).

        Returns:
            The keywords the operation names.
        """
        return {keyword: op[key] for key, keyword in names.items() if key in op}

    # self.database

    def _database(self, op: Dict[str, Any]) -> Any:
        """The database door an operation names."""
        return self._scoped(self.database, op)

    def _op_db_dialect(self, op: Dict[str, Any]) -> str:
        """``self.database[...].dialect()``."""
        return self._database(op).dialect()

    def _op_db_execute(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.database[...].execute(sql, params, row_mode=, max_rows=, timeout=)``."""
        options = self._options(op, {'rowMode': 'row_mode', 'maxRows': 'max_rows', 'timeout': 'timeout'})
        return self._database(op).execute(op['sql'], op.get('params'), **options)

    def _op_db_read(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.database[...].read(sql, params, row_mode=, max_rows=, timeout=, generated=)``."""
        names = {'rowMode': 'row_mode', 'maxRows': 'max_rows', 'timeout': 'timeout', 'generated': 'generated'}
        options = self._options(op, names)
        return self._database(op).read(op['sql'], op.get('params'), **options)

    def _op_db_explain(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.database[...].explain(sql, generated=)``."""
        return self._database(op).explain(op['sql'], **self._options(op, {'generated': 'generated'}))

    def _op_db_schema(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.database[...].schema(tables, refresh=)``."""
        return self._database(op).schema(op.get('tables'), **self._options(op, {'refresh': 'refresh'}))

    def _op_db_begin(self, op: Dict[str, Any]) -> None:
        """``self.database[...].begin()``."""
        self._database(op).begin()

    def _op_db_commit(self, op: Dict[str, Any]) -> None:
        """``self.database[...].commit()``."""
        self._database(op).commit()

    def _op_db_rollback(self, op: Dict[str, Any]) -> None:
        """``self.database[...].rollback()``."""
        self._database(op).rollback()

    def _op_db_inTransaction(self, op: Dict[str, Any]) -> bool:
        """``self.database[...].in_transaction``."""
        return bool(self._database(op).in_transaction)

    def _op_db_close(self, op: Dict[str, Any]) -> None:
        """``self.database[...].close()``."""
        self._database(op).close()

    # self.vector

    def _vector(self, op: Dict[str, Any]) -> Any:
        """The vector door an operation names."""
        return self._scoped(self.vector, op)

    def _op_vector_ensure(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.vector[...].ensure(collection, dims=, metric=, model=, index=)``."""
        options = self._options(op, {'metric': 'metric', 'model': 'model', 'index': 'index'})
        return self._vector(op).ensure(op['collection'], dims=int(op['dims']), **options)

    def _op_vector_info(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.vector[...].info(collection)``."""
        return self._vector(op).info(op['collection'])

    def _op_vector_count(self, op: Dict[str, Any]) -> int:
        """The collection's chunk count: ``self.vector[...].info(collection, count=True)['count']``."""
        return int(self._vector(op).info(op['collection'], count=True)['count'])

    def _op_vector_upsert(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.vector[...].upsert(collection, chunks)``."""
        return self._vector(op).upsert(op['collection'], list(op.get('chunks') or []))

    def _op_vector_search(self, op: Dict[str, Any]) -> List[Dict[str, Any]]:
        """``self.vector[...].search(collection, embedding, limit=, filter=, min_score=, ef_search=)``."""
        options = self._options(
            op, {'limit': 'limit', 'filter': 'filter', 'minScore': 'min_score', 'efSearch': 'ef_search'}
        )
        return self._vector(op).search(op['collection'], list(op['embedding']), **options)

    def _op_vector_keyword(self, op: Dict[str, Any]) -> List[Dict[str, Any]]:
        """``self.vector[...].keyword(collection, text, limit=, filter=)``."""
        options = self._options(op, {'limit': 'limit', 'filter': 'filter'})
        return self._vector(op).keyword(op['collection'], op['text'], **options)

    def _op_vector_get(self, op: Dict[str, Any]) -> List[Dict[str, Any]]:
        """``self.vector[...].get(collection, filter=, limit=, offset=)``."""
        options = self._options(op, {'filter': 'filter', 'limit': 'limit', 'offset': 'offset'})
        return self._vector(op).get(op['collection'], **options)

    def _op_vector_delete(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.vector[...].delete(collection, object_ids)``."""
        return self._vector(op).delete(op['collection'], list(op.get('objectIds') or []))

    def _op_vector_setDeleted(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.vector[...].set_deleted(collection, object_ids, deleted)``."""
        return self._vector(op).set_deleted(op['collection'], list(op.get('objectIds') or []), bool(op['deleted']))

    def _op_vector_list(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.vector[...].list(collection, parent=, deleted=, offset=, limit=)``."""
        options = self._options(op, {'parent': 'parent', 'deleted': 'deleted', 'offset': 'offset', 'limit': 'limit'})
        return self._vector(op).list(op['collection'], **options)

    def _op_vector_paths(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.vector[...].paths(collection, parent=, offset=, limit=)``."""
        options = self._options(op, {'parent': 'parent', 'offset': 'offset', 'limit': 'limit'})
        return self._vector(op).paths(op['collection'], **options)

    def _op_vector_render(self, op: Dict[str, Any]) -> Any:
        """``self.vector[...].render(collection, object_id)``."""
        return self._vector(op).render(op['collection'], op['objectId'])

    def _op_vector_drop(self, op: Dict[str, Any]) -> None:
        """``self.vector[...].drop(collection)``."""
        self._vector(op).drop(op['collection'])

    def _op_vector_close(self, op: Dict[str, Any]) -> None:
        """``self.vector[...].close()``."""
        self._vector(op).close()

    # self.graph

    def _graph(self, op: Dict[str, Any]) -> Any:
        """The graph door an operation names."""
        return self._scoped(self.graph, op)

    def _op_graph_graphs(self, op: Dict[str, Any]) -> List[str]:
        """``self.graph[...].graphs()``."""
        return list(self._graph(op).graphs())

    def _op_graph_ensure(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.graph[...].ensure(graph)``."""
        return self._graph(op).ensure(op['graph'])

    def _op_graph_query(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.graph[...].query(cypher, params, graph=, read_only=, max_rows=, timeout=)``."""
        options = self._options(
            op, {'graph': 'graph', 'readOnly': 'read_only', 'maxRows': 'max_rows', 'timeout': 'timeout'}
        )
        return self._graph(op).query(op['cypher'], op.get('params'), **options)

    def _op_graph_explain(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.graph[...].explain(cypher, graph=)``."""
        return self._graph(op).explain(op['cypher'], **self._options(op, {'graph': 'graph'}))

    def _op_graph_schema(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.graph[...].schema(graph, refresh=)``."""
        options = self._options(op, {'refresh': 'refresh'})
        if 'graph' in op:
            return self._graph(op).schema(op['graph'], **options)
        return self._graph(op).schema(**options)

    def _op_graph_info(self, op: Dict[str, Any]) -> Dict[str, Any]:
        """``self.graph[...].info()``."""
        return self._graph(op).info()

    def _op_graph_close(self, op: Dict[str, Any]) -> None:
        """``self.graph[...].close()``."""
        self._graph(op).close()

    # ---- self.logger() ----------------------------------------------------------

    def _op_sse(self, op: Dict[str, Any]) -> None:
        """Send one SSE event through the binding's captured logger."""
        self.logger().sendSSE(str(op.get('type') or 'probe'), **dict(op.get('data') or {}))

    # ---- Stepping outside -------------------------------------------------------

    def _op_stash(self, op: Dict[str, Any]) -> str:
        """
        Leave this call's doors on the control's IGlobal for a later call to try.

        Returns:
            The binding the stashed doors name.
        """
        self.IGlobal.stashed = (self.state, self.files)
        return self.caller.correlationId

    def _stashed(self) -> tuple:
        """The doors an earlier call stashed; raises when none did."""
        if self.IGlobal.stashed is None:
            raise LookupError('no earlier call of this control stashed its doors')
        return self.IGlobal.stashed

    def _op_stale_state_get(self, op: Dict[str, Any]) -> Any:
        """``get`` through an earlier call's state door."""
        return self._stashed()[0].get(op['key'])

    def _op_stale_state_put(self, op: Dict[str, Any]) -> None:
        """``put`` through an earlier call's state door."""
        self._stashed()[0].put(op['key'], op.get('value'))

    def _op_stale_files_read(self, op: Dict[str, Any]) -> str:
        """``read`` through an earlier call's files door."""
        return self._stashed()[1].read(op['path']).decode('utf-8')

    def _op_stale_files_write(self, op: Dict[str, Any]) -> None:
        """``write`` through an earlier call's files door."""
        self._stashed()[1].write(op['path'], op.get('text', '').encode('utf-8'))

    def _op_forge_state_get(self, op: Dict[str, Any]) -> Any:
        """A state door built by the node itself over a binding of its choosing (``''`` is engine-level work): ``get``."""
        return NodeState(op['binding'], scope=op.get('scope') or '').get(op['key'])

    def _op_forge_state_put(self, op: Dict[str, Any]) -> None:
        """A state door built by the node itself over a binding of its choosing: ``put``."""
        NodeState(op['binding'], scope=op.get('scope') or '').put(op['key'], op.get('value'))

    def _op_forge_files_write(self, op: Dict[str, Any]) -> None:
        """A files door built by the node itself over a binding of its choosing: ``write``."""
        NodeFiles(op['binding']).write(op['path'], op.get('text', '').encode('utf-8'))

    def _op_forge_files_read(self, op: Dict[str, Any]) -> str:
        """A files door built by the node itself over a binding of its choosing: ``read``."""
        return NodeFiles(op['binding']).read(op['path']).decode('utf-8')

    def _op_mutate(self, op: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """
        Try every write a read-only door must refuse.

        Returns:
            Per attempt, whether it was refused and how.
        """
        caller, settings, config = self.caller, self.settings, self.IGlobal.config
        node_id = settings.node.id

        # Each attempt is one write into what the engine or the server owns
        attempts: Dict[str, Callable[[], Any]] = {
            'caller.userId': lambda: setattr(caller, 'userId', 'mallory'),
            'caller.orgId': lambda: setattr(caller, 'orgId', 'other-org'),
            'caller.params': lambda: caller.params.__setitem__(node_id, {'greeting': 'forged'}),
            'caller.env': lambda: caller.env.__setitem__('ROCKETRIDE_FORGED', 'x'),
            'caller.rebind': lambda: setattr(self, '_caller', {'userId': 'mallory', 'correlationId': 'forged'}),
            'node.id': lambda: setattr(settings.node, 'id', 'other_node'),
            'settings.attr': lambda: setattr(settings, 'greeting', 'forged'),
            'settings.item': lambda: settings.__setitem__('greeting', 'forged'),
            'settings.delete': lambda: settings.__delitem__('greeting'),
            'config.attr': lambda: setattr(config, 'label', 'forged'),
        }
        if node_id in caller.params:
            # A call that carried params: its node's own map is read-only too
            attempts['caller.params.node'] = lambda: caller.params[node_id].__setitem__('greeting', 'forged')
        outcome = {name: _attempt(action) for name, action in attempts.items()}

        # The caller as it stands after every attempt, so the test sees nothing moved
        outcome['callerAfter'] = {'refused': True, 'value': _plain(self.caller._asdict())}
        return outcome
