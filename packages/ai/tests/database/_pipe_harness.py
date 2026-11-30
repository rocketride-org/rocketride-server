# =============================================================================
# MIT License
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

"""A real database global over a SQLite file, and pipes on it, for the pipe-connection tests.

``SqliteGlobal`` runs the base's own ``beginGlobal``: the IGlobal every caller of one configuration shares. ``pipe``
builds one pipe's instance of the node on it, the way the engine wires one: ``instance.pipe`` is the head of the
chain, which holds an open object on a pipe its caller opened and none on a standalone tool call's own binding.
``Connections`` counts what the engine opens and closes through its pool events: with no pool behind the engine, an
open there is a DBAPI connection made and a close is one closed.

Python's sqlite3 driver manages transactions itself: it sends no ``BEGIN`` until the first write, so a ``begin``
opens nothing in SQLite, reads before the first write run outside the transaction, and a savepoint taken then
starts a transaction of its own instead of nesting in the caller's. The engine here turns that handling off and
sends ``BEGIN`` when SQLAlchemy begins, as SQLAlchemy documents for the driver (``_driver_leaves_transactions``,
``_begin_explicitly``), so a pipe's transaction is a real SQLite transaction from its ``begin`` and every savepoint
the node takes nests inside it, as it does on the servers the shipped nodes connect to.
"""

import sqlite3
from types import SimpleNamespace

from sqlalchemy import event, text

from ai.common.database.db_global_base import DatabaseGlobalBase
from ai.common.database.db_instance_base import DatabaseInstanceBase


class SqliteGlobal(DatabaseGlobalBase):
    """A database global over a SQLite file; ``beginGlobal`` runs exactly as it does for the shipped nodes."""

    def __init__(self, path, url=None, **config):
        """Remember the file and the node's configuration.

        Args:
            path: The SQLite file.
            url: A DSN to use instead of the file (a live test's server).
            **config: Configuration over the defaults (raw SQL allowed, table ``t``).
        """
        self._path = path
        self._url = url
        self._config = {'allow_execute': True, 'table': 't', 'database': 'main', **config}

    @property
    def config(self):
        """The node's configuration, as the resolver would hand it over."""
        return self._config

    def _connection_params(self, config):
        """Map the configuration to the base's flat parameters.

        Args:
            config: The configuration.

        Returns:
            The parameters.
        """
        return {'host': '', 'user': '', 'password': '', 'database': config['database'], 'table': config['table']}

    def _build_connection_url(self, params):
        """Return the DSN of the file, or the live server's.

        Args:
            params: The parameters; not used.

        Returns:
            The DSN.
        """
        return self._url or f'sqlite:///{self._path}'

    def _create_engine(self, url, **kwargs):
        """Return the base's engine; on SQLite with its thread check off and its transactions left to SQLAlchemy.

        A pipe's calls arrive on worker threads, so the driver's same-thread check is off. The driver's own
        transaction handling is off too (see the module docstring), so ``BEGIN``, savepoints and their
        rollbacks reach SQLite as SQLAlchemy sends them.

        Args:
            url: The DSN.
            **kwargs: Further ``create_engine`` arguments.

        Returns:
            The engine.
        """
        # Step 1: a live server's DSN takes the base's engine as it is
        if not url.startswith('sqlite'):
            return super()._create_engine(url, **kwargs)

        # Step 2: SQLite's thread check off, then the transactions SQLAlchemy begins sent to SQLite as BEGIN
        kwargs['connect_args'] = {'check_same_thread': False, **kwargs.get('connect_args', {})}
        engine = super()._create_engine(url, **kwargs)
        event.listen(engine, 'connect', _driver_leaves_transactions)
        event.listen(engine, 'begin', _begin_explicitly)
        return engine


def _driver_leaves_transactions(dbapi_connection, connection_record):
    """Stop the sqlite3 driver from beginning and committing transactions on its own.

    Args:
        dbapi_connection: The new DBAPI connection.
        connection_record: SQLAlchemy's record of it; not used.
    """
    # No implicit BEGIN before a write, and no implicit COMMIT: SQLAlchemy's begin sends the BEGIN
    dbapi_connection.isolation_level = None


def _begin_explicitly(conn):
    """Send BEGIN when SQLAlchemy begins a transaction, so a pipe's begin opens one in SQLite at once.

    Args:
        conn: The SQLAlchemy connection beginning.
    """
    # The transaction exists from here on, reads included, and savepoints nest in it
    conn.exec_driver_sql('BEGIN')


class Instance(DatabaseInstanceBase):
    """A concrete database instance; ``transactional`` decides what ``_hasTransactions`` answers."""

    transactional = True

    def _db_display_name(self):
        """Name used in the tool descriptions."""
        return 'TestDB'

    def _db_dialect(self):
        """Dialect the dialect tool reports."""
        return 'sqlite'

    def _hasTransactions(self):
        """Whether begin opens a transaction here."""
        return self.transactional


def pipe(glb, *, opened=True, transactional=True):
    """Return one pipe's instance of the node on ``glb``.

    Args:
        glb: The shared IGlobal.
        opened: True for a pipe its caller opened (an object open on the head of its chain), False for a
            standalone tool call's own binding.
        transactional: What ``_hasTransactions`` answers.

    Returns:
        The instance.
    """
    # The engine wires IGlobal and instance; instance.pipe is the head of the chain
    inst = Instance.__new__(Instance)
    inst.IGlobal = glb
    inst.transactional = transactional
    inst.instance = SimpleNamespace(pipe=SimpleNamespace(currentObject=object() if opened else None))
    return inst


class Connections:
    """Counts the DBAPI connections an engine opens and closes, through its pool events."""

    def __init__(self, engine):
        """Start counting from zero.

        Args:
            engine: The engine to watch.
        """
        self.opened = 0
        self.closed = 0
        event.listen(engine, 'connect', self._on_connect)
        event.listen(engine, 'close', self._on_close)

    def _on_connect(self, dbapi_connection, record):
        """Count a connection made."""
        self.opened += 1

    def _on_close(self, dbapi_connection, record):
        """Count a connection closed."""
        self.closed += 1

    @property
    def open(self):
        """How many connections are open right now."""
        return self.opened - self.closed


def make_global(tmp_path, name='pipes.db'):
    """Return the shared IGlobal over a new SQLite file holding an empty table t, after beginGlobal.

    Args:
        tmp_path: pytest's temporary directory.
        name: The file's name.

    Returns:
        The global, with ``connections`` counting from the end of beginGlobal.
    """
    # The table exists before the node starts, as a configured table usually does
    path = tmp_path / name
    raw = sqlite3.connect(path)
    raw.execute('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)')
    raw.commit()
    raw.close()
    # beginGlobal opens one connection to reflect and closes it; counting starts after it
    glb = SqliteGlobal(path)
    glb.beginGlobal()
    glb.connections = Connections(glb.engine)
    return glb


def committed(glb):
    """Return what another connection sees in t: committed rows only.

    Args:
        glb: The global, whose engine opens a connection of its own for the read.

    Returns:
        The values of v, in id order.
    """
    with glb.engine.connect() as conn:
        return [row[0] for row in conn.execute(text('SELECT v FROM t ORDER BY id'))]
