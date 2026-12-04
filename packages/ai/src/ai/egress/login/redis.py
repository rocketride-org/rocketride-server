# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
The Redis terminator of the login lane: the proxy is the server to the node and the client to the database (one node).

A node's driver (redis-py) connects to the ``redis`` listener on loopback and
logs in with the user ``<type>/<label>`` and its engine's per-launch token as
the password. The proxy logs in to the database as the connection's user and
relays the bytes, checking the node's commands as they pass against an
allow-list of the command families the shipped nodes send (step 8).

Toward the node (the proxy as the server):

1. Loopback only, decided at accept: a peer from another machine is told
   ``-ERR`` (:data:`NOT_LOCAL`) and closed before anything is read; the
   password is the engine's token, in clear text.
2. Until its engine is proven, the connection holds one of the lane's pending
   places (:data:`~.lane.MAX_PENDING_LOGINS`, the oldest cut when they are
   full) for :data:`~.lane.PRE_PROOF_TIMEOUT` at most (:data:`PRE_PROOF_CUT`).
   Its first command must log in: ``AUTH <user> <password>`` (two
   arguments), or ``HELLO <2|3> AUTH <user> <password> [SETNAME <name>]``
   (RESP3 when the driver asks for it). Any other command is answered
   ``-NOAUTH Authentication required.``, as Redis answers it, and the login
   is still waited for (:data:`MAX_PRE_AUTH_COMMANDS` at most). ``AUTH`` with
   the password alone is refused ``-WRONGPASS`` (:data:`NEEDS_USER`): the
   user names the connection. Commands are read strictly as RESP arrays of
   bulk strings within Redis's own limits for a client not yet authenticated
   (:data:`MAX_PRE_AUTH_ARGS` arguments, :data:`MAX_PRE_AUTH_BULK` bytes
   each); an inline command is refused (:data:`INLINE`).
3. The token proves the engine (:meth:`LoginLane.engine_by_token`); the
   revocation epoch is taken first. From the proof until the node's answer
   the login holds one of its engine's places
   (:data:`~.lane.MAX_ENGINE_LOGINS`), waiting for one within the login's
   timeout; one that runs out while it waits is told ``-ERR max number of
   clients reached`` (:data:`BUSY`, which redis-py reads as a connection
   error to retry).
4. :meth:`LoginLane.authorize` with the database ``"0"``
   (:data:`LOGIN_DATABASE`): a Redis login names no database, and every
   session starts in db 0. A grant that does not list ``"0"`` is admitted
   for its first db index (``lane.redis_login_database``; one listing no db
   is refused), and the login itself selects that db (step 6), so the
   session never sits in a db the grant does not list. Every later
   ``SELECT n`` is checked against the grant's targets (step 8).

Toward the database (the proxy as the client):

5. :func:`open_upstream` (the one node; Cluster and Sentinel replace it),
   and both sockets tracked with the lane against the epoch of step 3. TLS
   is direct (rediss), right after the connect and before any byte, when the
   connection's policy wants it (its ``tls`` flag, or a hosted server's
   public address: ``verify-full``); a byte buffered before the handshake
   refuses the login.
6. ``AUTH <user> <password>`` (``AUTH <password>`` when the connection has
   no user; a server before 6.0 that refuses two arguments is asked again
   with the password alone, as redis-py does), or, for a node that said
   ``HELLO``, ``HELLO <ver> AUTH <user> <password> [SETNAME <name>]``. No
   user and no password: no ``AUTH``. Then ``SELECT <db>`` when the db of
   step 4 is not 0; a refused ``SELECT`` refuses the login
   (:data:`SELECT_FAILED`). The node then gets ``+OK``, or the database's
   own ``HELLO`` reply, so RESP3 is negotiated end to end. An error is a
   failed login: the node gets the lane's fixed words under the error's own
   code where it is one the lane names (:data:`UPSTREAM_REFUSALS`:
   ``WRONGPASS`` ...), else ``-ERR`` (:data:`LOGIN_FAILED`); the database's
   text goes to the server log only, the password and token blanked in it
   before it is cut short, and any arguments it echoes cut off.

After the login:

7. Both directions are relayed. The database's bytes pass unchanged; the
   node's are read command by command (pipelining included) and pass
   unchanged unless refused: their framing is read strictly, so the lane and
   Redis split them alike, and a bulk the lane does not need to read
   streams through, waiting on the database after each argument. Redis
   reads a command name, a subcommand and an option word only up to its
   first NUL byte (C ``strcasecmp``), so the lane reads every word it
   checks the same way (``DB\\x00`` is ``DB``), and refuses a command name
   holding a NUL byte (:data:`NAME_NUL`) or longer than any Redis command
   (:data:`MAX_NAME`, :data:`NAME_TOO_LONG`). Keys and values may hold NUL
   bytes, and pass.
8. Relayed: only the commands of :data:`_ALLOWED`, an allow-list of the
   families the shipped nodes send (``tool_redis``, ``memory_persistent``
   and ``graph_falkordb``, through redis-py and falkordb-py), inside
   ``MULTI`` as outside it:

   - the session: ``PING``, ``QUIT``, ``HELLO`` without ``AUTH`` (RESP3),
     ``SELECT`` of a db the grant lists, ``CLIENT SETINFO`` and ``CLIENT
     SETNAME`` (redis-py's handshake), and ``INFO server`` alone
     (falkordb-py's Sentinel and Cluster checks);
   - transactions: ``MULTI`` and ``EXEC`` (redis-py's pipelines);
   - keys, in the session's db: ``DEL``, ``EXISTS``, ``EXPIRE``,
     ``PEXPIRE``, ``TTL``, ``PTTL``, ``SCAN``, and ``MOVE`` or ``COPY ...
     DB`` to a db the grant lists;
   - strings: ``GET``, ``GETRANGE``, ``SET``, ``INCRBY``;
   - hashes: ``HGET``, ``HSET``; lists: ``RPUSH``, ``LRANGE``; sets:
     ``SADD``, ``SREM``, ``SMEMBERS``, ``SISMEMBER``, ``SCARD``;
   - graphs (FalkorDB): ``GRAPH.QUERY``, ``GRAPH.RO_QUERY``,
     ``GRAPH.EXPLAIN``, ``GRAPH.LIST`` (the session's db) and
     ``GRAPH.CONFIG GET``.

   A graph query's reach is the database's: with :data:`LOAD_CSV_REFUSED`
   off (the default, Rod's decisions item 56), a ``GRAPH.QUERY`` or
   ``GRAPH.RO_QUERY`` holding ``LOAD CSV`` (FalkorDB 4.6 and later) makes
   the database read a file under its ``IMPORT_FOLDER`` or fetch an https
   URL, neither of which the lane sees. With it on, such a query is read
   whole (:data:`MAX_CHECKED_QUERY_BYTES` at most) and refused
   (:data:`LOAD_CSV`) when its text holds the keyword ``LOAD`` and then
   ``CSV`` outside string literals, backtick names and comments
   (:func:`_loads_csv`, failing closed); ``GRAPH.EXPLAIN`` runs nothing and
   is relayed.

   Every other command is refused by its name (:data:`NOT_RELAYED`), and a
   command the lane judges by its subcommand by that too: ``CLIENT`` other
   than ``SETINFO`` or ``SETNAME`` (:data:`CLIENT_REFUSED`), ``INFO`` with
   no section or another than ``server`` (:data:`INFO_REFUSED`: it shows
   every db's keyspace and every client), ``GRAPH.CONFIG`` other than
   ``GET`` (:data:`GRAPH_CONFIG_REFUSED`). Some are named with their own
   reason (:data:`_REFUSED`): ``AUTH``, ``HELLO`` carrying ``AUTH``
   (another login), ``RESET`` (it logs the session out, to Redis's default
   user and db 0), ``CONFIG`` and ``ACL`` (they read the database's
   ``requirepass`` and users, the connection's own password among them, and
   change them), ``MIGRATE``, ``REPLICAOF``, ``SLAVEOF``, ``SENTINEL`` and
   ``MODULE`` (the database would connect to a host the lane never checked,
   or run code that can), ``SYNC``, ``PSYNC``, ``FLUSHALL``, ``MONITOR``,
   ``SLOWLOG`` and the pub/sub commands (they reach every db: a keyspace
   notification names the keys of all of them), ``DEBUG``, ``SAVE``,
   ``BGSAVE``, ``BGREWRITEAOF``, ``SHUTDOWN`` and ``SWAPDB`` (they act on
   the whole server), ``EVAL``, ``EVALSHA``, ``EVAL_RO``, ``EVALSHA_RO``,
   ``FCALL`` and ``FCALL_RO`` (they run commands inside the database that
   the lane never sees, ``CONFIG`` among them), and ``SCRIPT`` and
   ``FUNCTION`` (they load what those run). A ``SELECT``, ``MOVE`` or
   ``COPY ... DB`` naming a db the grant does not list is refused, as are
   an inline command and a malformed one.
9. A refusal ends the session. Pipelining leaves replies owed for the
   commands relayed before it, so the refusal is never put among them: the
   lane counts the database's replies (:class:`_Replies`) and writes
   ``-ERR <words>`` only once every reply owed has reached the node, then
   closes. Where replies cannot be counted (a reply the count cannot
   follow, or more replies than commands) or they do not arrive within
   :data:`REFUSAL_DRAIN`, the session closes without a word: an error read
   as the reply to an earlier command would say a command failed that ran.
10. A revoked engine, an ended hold or a changed keyring row cuts the
    session (:meth:`LoginLane.track`).

The db check is on the commands the node sends, which is why a command that
runs others inside the database is refused. Neither the token nor the
connection's password is ever logged or put in an error, and neither
outlives the login.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import ssl
from dataclasses import dataclass, field
from typing import Callable, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Sequence, Tuple, Union

from ..credential_types import LOGIN_BUDGETS
from ..identity import EngineRef
from .lane import PRE_PROOF_TIMEOUT, LoginLane, LoginRefused, Upstream, buffered, is_loopback, login_budget

_log = logging.getLogger(__name__)

# =============================================================================
# CONSTANTS
# =============================================================================

#: The protocol this terminator serves, as the lane names it
PROTOCOL = 'redis'

#: Seconds from the node's connection to its answer: the protocol's whole-login budget (LOGIN_BUDGETS)
LOGIN_TIMEOUT = LOGIN_BUDGETS['redis']

#: The database a login is authorized for: every Redis session starts in db 0
LOGIN_DATABASE = '0'

#: Redis's own limits for a client not yet authenticated: arguments in one command, bytes in one argument
MAX_PRE_AUTH_ARGS = 10
MAX_PRE_AUTH_BULK = 16 * 1024

#: Commands a connection may send before it logs in, each answered -NOAUTH; one more closes it
MAX_PRE_AUTH_COMMANDS = 16

#: The largest argument relayed (Redis's default proto-max-bulk-len)
MAX_BULK = 512 * 1024 * 1024

#: The most arguments in one command (Redis's own bound, INT_MAX)
MAX_ARGS = 0x7FFFFFFF

#: The longest command name the lane takes: no Redis command's name (a module's included) is this long
MAX_NAME = 64

#: The most arguments, and bytes, of a command the lane reads whole to check it (SELECT, HELLO ...)
MAX_CHECKED_ARGS = 64
MAX_CHECKED_BYTES = 64 * 1024

#: The most bytes of a graph query the lane reads whole to check it for LOAD CSV (when LOAD_CSV_REFUSED)
MAX_CHECKED_QUERY_BYTES = 1 << 20

#: Whether a graph query holding LOAD CSV is refused. Rod's decisions item 56: refusing it loses a capability
#: a model-written query had on develop (the database reads a file under its IMPORT_FOLDER, or fetches an
#: https URL); Rod decides, and his yes is this one line flipped to True. Off, LOAD CSV is relayed.
LOAD_CSV_REFUSED = False

#: The longest reply the database may give during the login (a HELLO map lists its modules)
MAX_LOGIN_REPLY = 1 << 20

#: Seconds a refused session waits for the replies owed to the node before its last error
REFUSAL_DRAIN = 5.0

#: The most characters of a database's error the server log keeps, cut only after the secrets are blanked
_MAX_LOGGED_ERROR = 512

#: Where a database's error starts to echo the command's arguments (an unknown command's): cut from the log,
#: since Redis cuts the arguments short, and a secret cut short escapes the blanking
_ARGS_ECHO = ', with args beginning with'

#: How deep a reply's aggregates may nest before the lane stops following them
_MAX_DEPTH = 64

#: The longest simple line (+, -, : ...) the reply count follows before it stops counting
_MAX_REPLY_LINE = 1 << 20

#: Bytes read per step while relaying
_CHUNK = 64 * 1024

#: A RESP length or count as Redis reads one (string2ll): no sign, no leading zero
_CANONICAL = re.compile(rb'0|[1-9][0-9]{0,18}')

#: A number in a database's reply, which the lane reads leniently
_REPLY_INT = re.compile(rb'-?[0-9]{1,19}')

#: An error code a database's error starts with
_ERROR_CODE = re.compile(rb'[A-Z]{1,32}')

#: Reply types (RESP2 and RESP3): a line alone, a line and a blob, a line and its elements
_SCALARS = frozenset({b'+', b'-', b':', b'_', b',', b'#', b'('})
_BLOBS = frozenset({b'$', b'!', b'='})
_AGGREGATES = frozenset({b'*', b'~', b'>', b'%', b'|'})

#: The end of a RESP line
_CRLF = b'\r\n'

# -----------------------------------------------------------------------------
# What the node is told
# -----------------------------------------------------------------------------

#: Why a connection from another machine is refused at accept: the password is the engine's token, in clear text
NOT_LOCAL = 'the login lane takes Redis logins from this machine only'

#: A command before the login, as Redis answers it
NOAUTH = 'Authentication required.'

#: HELLO without AUTH before the login, as Redis answers it
HELLO_NOAUTH = (
    'HELLO must be called with the client already authenticated, otherwise the HELLO <proto> AUTH <user> '
    '<pass> option can be used to authenticate the client and select the RESP protocol version at the same time'
)

#: AUTH with the password alone (-WRONGPASS): the user names the connection
NEEDS_USER = "the login lane needs a username: AUTH <type>/<label> <the engine's token>"

#: AUTH with another number of arguments
AUTH_FORM = 'the login lane takes AUTH <user> <password>'

#: HELLO with a version the lane does not speak (-NOPROTO), as Redis answers it
NOPROTO = 'unsupported protocol version'

#: HELLO with an option the lane does not take
HELLO_SYNTAX = 'the login lane takes HELLO <2|3> AUTH <user> <password> [SETNAME <name>]'

#: An inline command (not a RESP array), or a malformed one
INLINE = 'the login lane takes commands as RESP arrays of bulk strings only, never inline'
MALFORMED = 'the login lane takes commands as well-formed RESP arrays of bulk strings only'

#: A command before the login past Redis's limits for a client not yet authenticated
TOO_LARGE_BEFORE_AUTH = 'a command before AUTH is larger than Redis takes from a client not yet authenticated'

#: Too many commands before the login
TOO_MANY_BEFORE_AUTH = f'more than {MAX_PRE_AUTH_COMMANDS} commands came before AUTH'

#: A connection that has not proven its engine within PRE_PROOF_TIMEOUT
PRE_PROOF_CUT = 'the connection did not prove its engine in time'

#: A login whose timeout ran out while it waited for one of its engine's places: Redis's own words,
#: which redis-py reads as a connection error to retry
BUSY = 'max number of clients reached'

#: A database's refusal of the login under a code the lane does not name (-ERR)
LOGIN_FAILED = "the database refused the connection's login"

#: A database's refusal of the SELECT a login names (a grant without db 0, or a Test's, for a db other than 0)
SELECT_FAILED = 'the database refused to select the db index the login names'

#: A database's refusal of the login by its error code: the node gets the code and these words, never the database's
UPSTREAM_REFUSALS: Dict[str, str] = {
    'WRONGPASS': "the database refused the connection's user or password",
    'NOAUTH': 'the database asks for a password the connection does not have',
    'NOPERM': "the connection's user may not run the login's commands on the database",
    'NOPROTO': 'the database does not speak the RESP version the node asked for',
    'LOADING': 'the database is loading its dataset in memory; try again',
}

#: The lane's own refusals that are about the login itself (-WRONGPASS) or what it may reach (-NOPERM)
_WRONGPASS_CODES = frozenset({'unknown_engine', 'bad_password', 'bad_user', 'bad_label', 'unknown_type'})
_NOPERM_CODES = frozenset(
    {'not_held', 'revoked', 'database_not_allowed', 'tier_name_database', 'no_scope', 'scope_not_granted'}
)

#: After the login, why a command ends the session (-ERR), by the lane's code
AUTH_AFTER_LOGIN = 'the login lane takes no AUTH, and no HELLO with AUTH, after the login: the session ends'
RESET_REFUSED = (
    'RESET logs the session out, to the default user and db 0, which the login lane does not allow: the session ends'
)
SERVER_EGRESS = 'makes the database connect to a host the login lane never checked: the session ends'
EVERY_DATABASE = 'reaches every database, ones the connection does not allow too: the session ends'

#: A script or a function call (EVAL, FCALL ...): what it runs inside the database never passes the lane
SCRIPTS = 'runs commands inside the database that the login lane never sees: the session ends'
#: SCRIPT and FUNCTION: they load the scripts and functions those calls run
SCRIPT_LIBRARY = 'loads code that runs commands inside the database that the login lane never sees: the session ends'

#: A command name holding a NUL byte: Redis reads a name only up to its first one, so it is not the name the lane read
NAME_NUL = 'the login lane takes no command name holding a NUL byte: the session ends'
#: A command name longer than any Redis command's
NAME_TOO_LONG = f'the login lane takes no command name longer than {MAX_NAME} bytes: the session ends'

#: CONFIG and ACL: requirepass and masterauth are the connection's own password on a server without users
SERVER_SETTINGS = "reads or changes the database's own settings and users, their passwords among them: the session ends"
#: A command that acts on the whole server: every db, and every client's
SERVER_WIDE = 'acts on the whole database server, every database at once: the session ends'

#: A command the allow-list does not name, after the command's name (or "that command")
NOT_RELAYED = 'is not among the commands the login lane relays: the session ends'
#: CLIENT with a subcommand other than the handshake's
CLIENT_REFUSED = 'the login lane relays CLIENT SETINFO and CLIENT SETNAME alone: the session ends'
#: INFO with no section, or another than server
INFO_REFUSED = (
    'the login lane relays INFO server alone, since other sections show every database and every client: '
    'the session ends'
)
#: A graph query holding LOAD CSV, after the command's name (when LOAD_CSV_REFUSED)
LOAD_CSV = 'with LOAD CSV makes the database read a file or fetch a URL the login lane never sees: the session ends'
#: GRAPH.CONFIG with a subcommand other than GET
GRAPH_CONFIG_REFUSED = (
    'the login lane relays GRAPH.CONFIG GET alone, since SET changes the graph module for every client: '
    'the session ends'
)

#: Commands refused by their name alone, with their own reason: the code logged and the words the node is told
_REFUSED: Dict[bytes, Tuple[str, str]] = {
    b'AUTH': ('auth_after_login', AUTH_AFTER_LOGIN),
    b'RESET': ('reset', RESET_REFUSED),
    b'CONFIG': ('server_settings', f'CONFIG {SERVER_SETTINGS}'),
    b'ACL': ('server_settings', f'ACL {SERVER_SETTINGS}'),
    b'MIGRATE': ('server_egress', f'MIGRATE {SERVER_EGRESS}'),
    b'REPLICAOF': ('server_egress', f'REPLICAOF {SERVER_EGRESS}'),
    b'SLAVEOF': ('server_egress', f'SLAVEOF {SERVER_EGRESS}'),
    b'SENTINEL': ('server_egress', f'SENTINEL {SERVER_EGRESS}'),
    b'MODULE': ('server_egress', f'MODULE {SERVER_EGRESS}'),
    b'SYNC': ('every_database', f'SYNC {EVERY_DATABASE}'),
    b'PSYNC': ('every_database', f'PSYNC {EVERY_DATABASE}'),
    b'FLUSHALL': ('every_database', f'FLUSHALL {EVERY_DATABASE}'),
    b'MONITOR': ('every_database', f'MONITOR {EVERY_DATABASE}'),
    b'SLOWLOG': ('every_database', f'SLOWLOG {EVERY_DATABASE}'),
    b'PUBSUB': ('every_database', f'PUBSUB {EVERY_DATABASE}'),
    b'SUBSCRIBE': ('every_database', f'SUBSCRIBE {EVERY_DATABASE}'),
    b'PSUBSCRIBE': ('every_database', f'PSUBSCRIBE {EVERY_DATABASE}'),
    b'SSUBSCRIBE': ('every_database', f'SSUBSCRIBE {EVERY_DATABASE}'),
    b'PUBLISH': ('every_database', f'PUBLISH {EVERY_DATABASE}'),
    b'SPUBLISH': ('every_database', f'SPUBLISH {EVERY_DATABASE}'),
    b'DEBUG': ('server_wide', f'DEBUG {SERVER_WIDE}'),
    b'SAVE': ('server_wide', f'SAVE {SERVER_WIDE}'),
    b'BGSAVE': ('server_wide', f'BGSAVE {SERVER_WIDE}'),
    b'BGREWRITEAOF': ('server_wide', f'BGREWRITEAOF {SERVER_WIDE}'),
    b'SHUTDOWN': ('server_wide', f'SHUTDOWN {SERVER_WIDE}'),
    b'SWAPDB': ('server_wide', f'SWAPDB {SERVER_WIDE}'),
    b'EVAL': ('scripts', f'EVAL {SCRIPTS}'),
    b'EVALSHA': ('scripts', f'EVALSHA {SCRIPTS}'),
    b'EVAL_RO': ('scripts', f'EVAL_RO {SCRIPTS}'),
    b'EVALSHA_RO': ('scripts', f'EVALSHA_RO {SCRIPTS}'),
    b'FCALL': ('scripts', f'FCALL {SCRIPTS}'),
    b'FCALL_RO': ('scripts', f'FCALL_RO {SCRIPTS}'),
    b'SCRIPT': ('scripts', f'SCRIPT {SCRIPT_LIBRARY}'),
    b'FUNCTION': ('scripts', f'FUNCTION {SCRIPT_LIBRARY}'),
}

#: Commands read whole and checked before they are relayed: a db index, a login, or a subcommand
_CHECKED = frozenset({b'SELECT', b'MOVE', b'COPY', b'HELLO', b'CLIENT', b'INFO', b'GRAPH.CONFIG'})

#: The commands relayed after the login, by family: what the shipped nodes send (tool_redis,
#: memory_persistent, graph_falkordb, through redis-py and falkordb-py), and nothing else
_ALLOWED: FrozenSet[bytes] = _CHECKED | frozenset(
    {
        # the session (SELECT, HELLO, CLIENT and INFO are in _CHECKED)
        b'PING',
        b'QUIT',
        # transactions: redis-py's pipelines
        b'MULTI',
        b'EXEC',
        # keys, in the session's db (MOVE and COPY are in _CHECKED)
        b'DEL',
        b'EXISTS',
        b'EXPIRE',
        b'PEXPIRE',
        b'TTL',
        b'PTTL',
        b'SCAN',
        # strings
        b'GET',
        b'GETRANGE',
        b'SET',
        b'INCRBY',
        # hashes, lists, sets
        b'HGET',
        b'HSET',
        b'RPUSH',
        b'LRANGE',
        b'SADD',
        b'SREM',
        b'SMEMBERS',
        b'SISMEMBER',
        b'SCARD',
        # graphs: FalkorDB (GRAPH.CONFIG is in _CHECKED)
        b'GRAPH.QUERY',
        b'GRAPH.RO_QUERY',
        b'GRAPH.EXPLAIN',
        b'GRAPH.LIST',
    }
)

#: The subcommands of CLIENT relayed: redis-py's handshake
_CLIENT_SUBCOMMANDS = frozenset({b'SETINFO', b'SETNAME'})

#: The INFO sections relayed: falkordb-py's Sentinel and Cluster checks read the server section
_INFO_SECTIONS = frozenset({b'SERVER'})

#: The graph commands that run their query, whose text the LOAD CSV check reads (graph name first, then the query)
_GRAPH_QUERIES = frozenset({b'GRAPH.QUERY', b'GRAPH.RO_QUERY'})

#: Where a // comment ends: at the first character any Cypher reader could take as a line's end
_LINE_ENDS = '\n\r\x85  '

#: A command name the node's refusal may repeat: the shape of every Redis and module command's name
_SHOWN_NAME = re.compile(rb'[A-Z][A-Z0-9_.|-]{0,63}')

# =============================================================================
# FAILURES
# =============================================================================


class _Fail(Exception):
    """
    A login the terminator ends with an error to the node.

    Attributes:
        error: The error's code (``ERR``, ``WRONGPASS``, ``NOPERM`` ...).
        message: What the node is told; never a password, a token or the database's own text.
        code: The lane's code for the log.
    """

    def __init__(self, error: str, message: str, code: str) -> None:
        """
        Build a failure.

        Args:
            error: The error's code.
            message: What the node is told.
            code: The lane's code for the log.
        """
        super().__init__(f'{code}: {message}')
        self.error = error
        self.message = message
        self.code = code


class _Protocol(Exception):
    """
    A node's command the lane cannot read as Redis would, or too large for where it came.

    Attributes:
        code: ``protocol`` or ``too_large``.
        message: What the node is told.
    """

    def __init__(self, code: str, message: str) -> None:
        """
        Build one.

        Args:
            code: ``protocol`` or ``too_large``.
            message: What the node is told.
        """
        super().__init__(message)
        self.code = code
        self.message = message


class _Quit(Exception):
    """The node sent QUIT before its login: answered +OK and closed."""


class _Refused(NamedTuple):
    """
    A command refused after the login: the session ends.

    Attributes:
        code: The lane's code for the log.
        message: What the node is told, when it can be told in order.
    """

    code: str
    message: str


# =============================================================================
# THE TERMINATOR
# =============================================================================


@dataclass
class _Session:
    """
    One node connection, as far as its login has got: what its close has to undo.

    Attributes:
        reader: The node's stream, read side.
        writer: The node's stream, write side.
        peer: The address the node connects from.
        upstream: The upstream the lane named, once authorized.
        upstream_reader: The database's stream, read side, once open.
        upstream_writer: The database's stream, write side, once open.
        untrack: The lane's untrack for the session's sockets, once tracked.
        targets: The db indexes the grant lists, which a SELECT may name.
        secrets: The token and the upstream password, scrubbed from every
            message and log line while the login lasts, and dropped when it ends.
        waiting: True while the login waits for one of its engine's places.
    """

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    peer: Optional[str] = None
    upstream: Optional[Upstream] = None
    upstream_reader: Optional[asyncio.StreamReader] = None
    upstream_writer: Optional[asyncio.StreamWriter] = None
    untrack: Optional[Callable[[], None]] = None
    targets: FrozenSet[str] = frozenset()
    secrets: List[str] = field(default_factory=list, repr=False)
    waiting: bool = False


class _Proof(NamedTuple):
    """
    A login's first half, done: the engine it proved and how it logged in.

    Attributes:
        engine: The engine the token proved.
        user: The login user (``<type>/<label>``).
        hello: For a ``HELLO`` login, its version and its client name (None
            when it named none); None for ``AUTH``.
    """

    engine: EngineRef
    user: str
    hello: Optional[Tuple[bytes, Optional[bytes]]]


class RedisTerminator:
    """
    The ``redis`` listener's connection handler: logs a node in through the lane, then relays.

    Args:
        lane: The login lane: the engine, the grant, the upstream connection,
            the session table and the login slots.
        login_timeout: Seconds from the node's connection to its answer.
        pre_proof_timeout: Seconds from the node's connection to its engine's proof.
        refusal_drain: Seconds a refused session waits for the replies owed
            to the node before its last error.
    """

    def __init__(
        self,
        lane: LoginLane,
        *,
        login_timeout: float = LOGIN_TIMEOUT,
        pre_proof_timeout: float = PRE_PROOF_TIMEOUT,
        refusal_drain: float = REFUSAL_DRAIN,
    ) -> None:
        """Build the terminator; it holds no session until a node connects."""
        self._lane = lane
        self._login_timeout = login_timeout
        self._pre_proof_timeout = pre_proof_timeout
        self._refusal_drain = refusal_drain

    # -------------------------------------------------------------------------
    # One connection
    # -------------------------------------------------------------------------

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """
        Serve one node connection: its login, then the relay until either side closes or a command is refused.

        The shape ``asyncio.start_server`` (and ``ProxyCore.add_tcp_listener``)
        calls. It raises nothing: a refused login is an error to the node, a
        vanished peer a closed connection.

        Args:
            reader: The node's stream, read side.
            writer: The node's stream, write side.
        """
        peer = writer.get_extra_info('peername')
        session = _Session(reader, writer, peer=peer[0] if peer else None)

        # Step 1: loopback only, decided at accept: a remote peer takes no
        # pending place, has nothing read, and is never asked for its token
        if not is_loopback(session.peer):
            self._refuse(session, 'ERR', NOT_LOCAL, 'not_local')
            self._close(session)
            return
        try:
            # Step 2: the login, bounded in time as a whole
            try:
                with login_budget(self._login_timeout):
                    await asyncio.wait_for(self._login(session), self._login_timeout)
            except LoginRefused as refusal:
                if refusal.code == 'busy':
                    self._refuse(session, 'ERR', BUSY, 'busy')
                else:
                    self._refuse(session, _lane_error(refusal.code), refusal.message, refusal.code)
                return
            except _Fail as fail:
                self._refuse(session, fail.error, fail.message, fail.code)
                return
            except _Quit:
                return
            except asyncio.TimeoutError:
                # Out of time waiting for one of its engine's places: try
                # again; out of time anywhere else: closed without a word
                if session.waiting:
                    self._refuse(session, 'ERR', BUSY, 'busy')
                else:
                    _log.info('A redis login from %s ran out of time', session.peer)
                return
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                # The node went away during its login
                return

            # Step 3: the login is over, and no secret outlives it
            _forget_secrets(session)
            await self._relay(session)
        except Exception as error:
            # The last guard: a dropped session is logged without a secret, never raised
            _log.error(
                'The redis login lane dropped a session from %s: %s',
                session.peer,
                _scrub(f'{type(error).__name__}: {error}', session.secrets),
            )
        finally:
            _forget_secrets(session)
            self._close(session)

    async def _login(self, session: _Session) -> None:
        """
        Log a node in: its engine proven in a pending place, then the rest in one of the engine's places.

        Args:
            session: The connection, from loopback.

        Raises:
            LoginRefused: The lane refused the engine or the login (``revoked``
                when the engine, the control or the row was cut during it).
            _Fail: No proof in time, a login the lane does not take, or the database refused the login.
            _Quit: The node quit before its login.
        """
        # Step 1: the revocation epoch, BEFORE the engine is proven: a cut
        # from here on refuses the login when its sockets are tracked
        since = self._lane.epoch()

        # Step 2: a pending place while the connection proves its engine, for
        # the pre-proof window at most
        with self._lane.pending_login(session.writer):
            try:
                proof = await asyncio.wait_for(self._prove(session), self._pre_proof_timeout)
            except asyncio.TimeoutError:
                raise _Fail('ERR', PRE_PROOF_CUT, 'proof_timeout') from None

        # A connection the pending pool cut while its proof was in flight goes no further
        transport = session.writer.transport
        if transport is None or transport.is_closing():
            raise ConnectionError('the connection was cut while it proved its engine')

        # Step 3: the rest of the login in one of its engine's places, waiting
        # for one past the cap; given back before the session relays
        session.waiting = True
        async with self._lane.engine_login(proof.engine.engine_id):
            session.waiting = False
            await self._connect(session, proof, since)

    async def _prove(self, session: _Session) -> _Proof:
        """
        The login's first half: the node's AUTH (or HELLO with AUTH), and its engine's proof.

        Args:
            session: The connection, from loopback.

        Returns:
            The proof.

        Raises:
            LoginRefused: A token the lane does not know.
            _Fail: A login the lane does not take, a malformed or too large
                command, or too many commands before the login.
            _Quit: The node sent QUIT.
        """
        reader, writer = session.reader, session.writer
        for _ in range(MAX_PRE_AUTH_COMMANDS):
            # Step 1: the next command, read within Redis's own limits before authentication
            try:
                args = await _read_command(reader, MAX_PRE_AUTH_ARGS, MAX_PRE_AUTH_BULK, TOO_LARGE_BEFORE_AUTH)
            except _Protocol as error:
                raise _Fail('ERR', error.message, error.code) from None
            name = args[0].upper()

            # Step 2: a login, or the answer Redis gives anything else before one
            if name == b'AUTH':
                if len(args) == 2:
                    raise _Fail('WRONGPASS', NEEDS_USER, 'no_user')
                if len(args) != 3:
                    raise _Fail('ERR', AUTH_FORM, 'bad_auth')
                user, token, hello = args[1], args[2], None
            elif name == b'HELLO':
                parsed = _hello(args)
                if isinstance(parsed, bytes):
                    writer.write(parsed)
                    await writer.drain()
                    continue
                user, token, hello = parsed
            elif name == b'QUIT':
                writer.write(b'+OK\r\n')
                await writer.drain()
                raise _Quit()
            else:
                writer.write(_error_line('NOAUTH', NOAUTH))
                await writer.drain()
                continue

            # Step 3: the password is the engine's token (the peer is loopback)
            try:
                text = token.decode('utf-8')
                login_user = user.decode('utf-8')
            except UnicodeDecodeError:
                raise _Fail('WRONGPASS', 'the user and the password are UTF-8 text', 'bad_password') from None
            session.secrets.append(text)
            try:
                engine = await self._lane.engine_by_token(text, session.peer)
            except LoginRefused as refusal:
                raise _Fail('WRONGPASS', refusal.message, refusal.code) from None
            return _Proof(engine, login_user, hello)
        raise _Fail('ERR', TOO_MANY_BEFORE_AUTH, 'no_auth')

    async def _connect(self, session: _Session, proof: _Proof, since: int) -> None:
        """
        The login's second half: the grant, the database's own login, and the node's answer.

        Args:
            session: The connection, its engine proven.
            proof: The engine and how the node logged in.
            since: The revocation epoch taken before the engine was proven.

        Raises:
            LoginRefused: The lane refused the login (``revoked`` among its
                codes), or the database could not be reached as the policy says.
            _Fail: The database refused the login.
        """
        # Step 1: the grant names the upstream, the user to log in as, and the
        # dbs a SELECT may name; a grant without db 0 was admitted for its
        # first db index, which the database's login selects (upstream_login)
        grant, upstream = await self._lane.authorize(PROTOCOL, proof.user, LOGIN_DATABASE, proof.engine)
        session.secrets.append(upstream.password)
        session.targets = frozenset(grant.targets)
        session.upstream = upstream

        # Step 2: the database, tracked at once so a revocation cuts the login
        # too; one that came after the epoch refuses it here
        up_reader, up_writer = await open_upstream(self._lane, upstream)
        session.upstream_reader, session.upstream_writer = up_reader, up_writer
        session.untrack = self._lane.track(
            upstream.engine_id, upstream.control_id, session.writer, up_writer, since=since, row_id=upstream.row_id
        )

        # Step 3: TLS as the policy says, then the database's login as its client
        await _start_tls(up_reader, up_writer, upstream)
        answer = await upstream_login(up_reader, up_writer, upstream, proof.hello, session.secrets)

        # Step 4: the node is in: +OK, or the database's own HELLO reply
        session.writer.write(answer)
        await session.writer.drain()

    # -------------------------------------------------------------------------
    # The relay
    # -------------------------------------------------------------------------

    async def _relay(self, session: _Session) -> None:
        """
        Relay both ways until either side closes or a command is refused.

        A refusal is written to the node only once every reply owed for the
        commands relayed before it has reached the node (:class:`_Replies`),
        within :data:`REFUSAL_DRAIN`; otherwise the session closes without one.

        Args:
            session: The connection, logged in.
        """
        replies = _Replies()
        commands = asyncio.ensure_future(self._pump_commands(session, replies))
        answers = asyncio.ensure_future(self._pump_replies(session, replies))
        try:
            await asyncio.wait([commands, answers], return_when=asyncio.FIRST_COMPLETED)
            refused = commands.result() if commands.done() else None
            if refused is None:
                return
            _log.warning(
                'The redis login lane ended a session from %s: a command it refuses (%s)', session.peer, refused.code
            )
            line = _error_line('ERR', refused.message)
            if answers.done() or not replies.counted:
                return
            if replies.settled():
                session.writer.write(line)
                return
            # Replies are owed: the last of them goes first, then the refusal (_pump_replies)
            replies.sealed = line
            try:
                await asyncio.wait_for(answers, self._refusal_drain)
            except asyncio.TimeoutError:
                _log.info('A refused redis session from %s closed before its replies came', session.peer)
        finally:
            for task in (commands, answers):
                task.cancel()
            await asyncio.gather(commands, answers, return_exceptions=True)

    async def _pump_commands(self, session: _Session, replies: '_Replies') -> Optional[_Refused]:
        """
        Read the node's commands one by one and relay each unchanged, until the node closes or one is refused.

        Args:
            session: The connection, logged in.
            replies: The count of commands relayed and replies seen.

        Returns:
            The refusal that ends the session; None when the node closed.
        """
        reader, writer = session.reader, session.upstream_writer
        assert writer is not None
        try:
            while True:
                # Step 1: an array of bulk strings, never inline; its name read
                # whole, and no longer than any Redis command's
                if await reader.readexactly(1) != b'*':
                    return _Refused('inline', INLINE)
                count_line, count = await _count(reader, MAX_ARGS, MALFORMED)
                head = bytearray(b'*' + count_line)
                size_line, size = await _bulk_header(reader, MAX_BULK, MALFORMED)
                head += size_line
                if size > MAX_NAME:
                    return _Refused('bad_name', NAME_TOO_LONG)
                name_bytes = await _bulk_data(reader, size)
                head += name_bytes + _CRLF
                name = name_bytes.upper()

                # Step 2: a name Redis would read only up to a NUL byte is not
                # the name the lane read; then refused by its name alone, with
                # its own reason or as one the allow-list does not name
                if b'\x00' in name:
                    return _Refused('bad_name', NAME_NUL)
                if name in _REFUSED:
                    return _Refused(*_REFUSED[name])
                if name not in _ALLOWED:
                    return _not_relayed(name)

                # Step 3: read whole and checked, or relayed as it streams; a
                # graph query is read whole only while LOAD CSV is refused
                graph_query = LOAD_CSV_REFUSED and name in _GRAPH_QUERIES
                if name in _CHECKED or graph_query:
                    most = MAX_CHECKED_QUERY_BYTES if graph_query else MAX_CHECKED_BYTES
                    if count > MAX_CHECKED_ARGS:
                        return _Refused('too_large', _too_large(name))
                    args = [name_bytes]
                    for _ in range(count - 1):
                        line, value = await _bulk_header(reader, most, _too_large(name))
                        data = await _bulk_data(reader, value)
                        head += line + data + _CRLF
                        if len(head) > most:
                            return _Refused('too_large', _too_large(name))
                        args.append(data)
                    refused = _check(name, args, session.targets)
                    if refused is not None:
                        return refused
                    replies.sent += 1
                    writer.write(bytes(head))
                else:
                    replies.sent += 1
                    writer.write(bytes(head))
                    await _stream_args(reader, writer, count - 1)
                await writer.drain()
        except _Protocol as error:
            return _Refused(error.code, error.message)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            return None

    async def _pump_replies(self, session: _Session, replies: '_Replies') -> None:
        """
        Copy the database's bytes to the node unchanged, counting its replies; after a refusal, write it once they are all through.

        Args:
            session: The connection, logged in.
            replies: The count of commands relayed and replies seen.
        """
        reader, writer = session.upstream_reader, session.writer
        assert reader is not None
        try:
            while True:
                chunk = await reader.read(_CHUNK)
                if not chunk:
                    return
                writer.write(chunk)
                replies.feed(chunk)
                if replies.sealed is not None:
                    if replies.settled():
                        writer.write(replies.sealed)
                        return
                    if not replies.counted:
                        return
                await writer.drain()
        except (ConnectionError, OSError):
            return

    def _refuse(self, session: _Session, error: str, message: str, code: str) -> None:
        """
        Tell the node its login is refused; the connection closes after.

        Args:
            session: The connection.
            error: The error's code (``ERR``, ``WRONGPASS`` ...).
            message: What the node is told (scrubbed again here).
            code: The lane's code, for the log.
        """
        text = _scrub(message, session.secrets)
        _log.info('The redis login lane refused a login from %s (%s): %s', session.peer, code, text)
        try:
            session.writer.write(_error_line(error, text))
        except (ConnectionError, OSError, RuntimeError):
            pass

    def _close(self, session: _Session) -> None:
        """
        End a connection: its sockets untracked and closed.

        Args:
            session: The connection.
        """
        if session.untrack is not None:
            session.untrack()
            session.untrack = None
        for stream in (session.upstream_writer, session.writer):
            if stream is not None:
                stream.close()


def _check(name: bytes, args: List[bytes], targets: FrozenSet[str]) -> Optional[_Refused]:
    """
    Whether a command the lane reads whole may be relayed.

    Every subcommand, section and option word is read as Redis reads it
    (:func:`_word`: up to its first NUL byte, any case), so ``DB\\x00`` is
    checked as ``DB``.

    Args:
        name: Its name, upper case.
        args: Its arguments, the name first.
        targets: The db indexes the grant lists.

    Returns:
        The refusal; None to relay it. ``SELECT``, ``MOVE`` or ``COPY`` of the
        wrong shape is relayed: Redis refuses it itself, and it reaches no db.
        ``CLIENT``, ``INFO`` and ``GRAPH.CONFIG`` are relayed only with a
        subcommand or section the allow-list names, so one with none is refused.
        While :data:`LOAD_CSV_REFUSED` is on, ``GRAPH.QUERY`` and
        ``GRAPH.RO_QUERY`` are refused when their query holds LOAD CSV
        (:func:`_loads_csv`); off, they never reach this check.
    """
    if name == b'SELECT' and len(args) == 2:
        return _database(args[1], targets)
    if name == b'MOVE' and len(args) == 3:
        return _database(args[2], targets)
    if name == b'COPY':
        # COPY source destination [DB destination-db] [REPLACE]
        for index in range(3, len(args) - 1):
            if _word(args[index]) == b'DB':
                refused = _database(args[index + 1], targets)
                if refused is not None:
                    return refused
        return None
    if name == b'HELLO' and any(_word(arg) == b'AUTH' for arg in args[1:]):
        return _Refused('auth_after_login', AUTH_AFTER_LOGIN)
    if name == b'CLIENT' and (len(args) < 2 or _word(args[1]) not in _CLIENT_SUBCOMMANDS):
        # CLIENT LIST, KILL, TRACKING, REPLY ...: other clients, or the reply count
        return _Refused('not_relayed', CLIENT_REFUSED)
    if name == b'INFO' and (len(args) < 2 or any(_word(arg) not in _INFO_SECTIONS for arg in args[1:])):
        # INFO alone, keyspace, clients, all ...: every db's keys, every client
        return _Refused('not_relayed', INFO_REFUSED)
    if name == b'GRAPH.CONFIG' and (len(args) < 2 or _word(args[1]) != b'GET'):
        return _Refused('not_relayed', GRAPH_CONFIG_REFUSED)
    if LOAD_CSV_REFUSED and name in _GRAPH_QUERIES and len(args) >= 3 and _loads_csv(args[2]):
        # GRAPH.QUERY <graph> <query> ...: falkordb-py puts its CYPHER k=v parameters at the query's head
        return _Refused('load_csv', f'{name.decode("ascii")} {LOAD_CSV}')
    return None


def _loads_csv(query: bytes) -> bool:
    """
    Whether a graph query's text holds the clause LOAD CSV, read as Cypher reads it, failing closed.

    The keyword ``LOAD`` and then ``CSV``, any case, with only whitespace and
    comments between them, outside string literals (``'...'`` and ``"..."``,
    a backslash escaping the character after it), backtick names and
    comments (``//`` to the end of the line, ``/* ... */``). ``LOAD`` after a
    ``.`` is a property's name, not the keyword. Wherever a reading could
    differ, the check reads more as code than Cypher would: an unterminated
    string, backtick name or block comment holds it; a ``//`` comment ends at
    the first character any reader could take as a line's end; every
    character that is neither a word's nor ASCII punctuation counts as
    whitespace; and a word's leading digits are dropped (``1LOAD`` is read
    as ``LOAD``).

    Args:
        query: The query argument, as the node sent it (bytes not UTF-8 read as U+FFFD, whitespace here).

    Returns:
        True when the query holds LOAD CSV, or may.
    """
    text = query.decode('utf-8', 'replace')
    end = len(text)
    at = 0
    # The last word or ASCII punctuation mark read, whitespace and comments skipped
    previous = ''
    while at < end:
        char = text[at]

        # A string literal, a backtick name or a block comment: skipped whole, or the query holds it
        if char in '\'"':
            at = _string_end(text, at)
            if at < 0:
                return True
            previous = 'a string'
            continue
        if char == '`':
            close = text.find('`', at + 1)
            if close < 0:
                return True
            previous, at = 'a name', close + 1
            continue
        if text.startswith('/*', at):
            close = text.find('*/', at + 2)
            if close < 0:
                return True
            at = close + 2
            continue

        # A line comment: whitespace to the first line end
        if text.startswith('//', at):
            at += 2
            while at < end and text[at] not in _LINE_ENDS:
                at += 1
            continue

        # A word: LOAD (not a property's) then CSV is the clause
        if char.isalnum() or char == '_':
            start = at
            while at < end and (text[at].isalnum() or text[at] == '_'):
                at += 1
            word = text[start:at].lstrip('0123456789').upper()
            if word == 'CSV' and previous == 'LOAD':
                return True
            previous = 'a property' if word == 'LOAD' and previous == '.' else word
            continue

        # ASCII punctuation is a token of its own; anything else is whitespace
        if char.isascii() and char.isprintable() and not char.isspace():
            previous = char
        at += 1
    return False


def _string_end(text: str, start: int) -> int:
    """
    Where a string literal ends: the index after its closing quote, a backslash escaping the character after it.

    Args:
        text: The query.
        start: The index of its opening quote.

    Returns:
        The index after the closing quote; -1 when the string never closes.
    """
    quote = text[start]
    at = start + 1
    while at < len(text):
        if text[at] == '\\':
            at += 2
            continue
        if text[at] == quote:
            return at + 1
        at += 1
    return -1


def _not_relayed(name: bytes) -> _Refused:
    """
    The refusal of a command the allow-list does not name, repeating its name only when it has a command name's shape.

    Args:
        name: Its name, upper case, holding no NUL byte.

    Returns:
        The refusal: ``<NAME> is not among ...``, or ``that command`` for a
        name that is not one Redis or a module could have.
    """
    shown = name.decode('ascii') if _SHOWN_NAME.fullmatch(name) else 'that command'
    return _Refused('not_relayed', f'{shown} {NOT_RELAYED}')


def _word(arg: bytes) -> bytes:
    """
    A subcommand or option word as Redis compares it: up to its first NUL byte (C ``strcasecmp``), upper case.

    Args:
        arg: The argument, as the node sent it.

    Returns:
        The word.
    """
    return arg.split(b'\x00', 1)[0].upper()


def _database(value: bytes, targets: FrozenSet[str]) -> Optional[_Refused]:
    """
    A refusal for a db index the grant does not list; None for one it does.

    Only a db index Redis reads as written (no sign, no leading zero) can
    match a target, so ``SELECT 03`` never stands for ``"3"``.

    Args:
        value: The index, as the node sent it.
        targets: The db indexes the grant lists.

    Returns:
        The refusal, naming the index when it is one; None when it is listed.
    """
    text = value.decode('ascii') if _CANONICAL.fullmatch(value) else None
    if text is not None and text in targets:
        return None
    which = f'database {text}' if text is not None else 'that database'
    return _Refused('database_not_allowed', f'the connection does not allow {which}: the session ends')


def _too_large(name: bytes) -> str:
    """What the node is told of a checked command larger than the lane reads."""
    return f'a {name.decode("ascii", "replace")} command larger than the login lane checks: the session ends'


def _hello(args: List[bytes]) -> Union[bytes, Tuple[bytes, bytes, Tuple[bytes, Optional[bytes]]]]:
    """
    Read a HELLO before the login: its AUTH and its client name, or the answer Redis gives it.

    Args:
        args: The command, its name first.

    Returns:
        ``(user, password, (version, name))`` for ``HELLO <2|3> AUTH <user>
        <password> [SETNAME <name>]``; else the error line the node is
        answered with, the login still awaited: ``-NOPROTO`` for another
        version, ``-ERR`` for another option, ``-NOAUTH`` without AUTH.
    """
    if len(args) < 2:
        return _error_line('NOAUTH', HELLO_NOAUTH)
    version = args[1]
    if version not in (b'2', b'3'):
        return _error_line('NOPROTO', NOPROTO)
    login: Optional[Tuple[bytes, bytes]] = None
    name: Optional[bytes] = None
    index = 2
    while index < len(args):
        option = args[index].upper()
        if option == b'AUTH' and index + 2 < len(args) and login is None:
            login = (args[index + 1], args[index + 2])
            index += 3
        elif option == b'SETNAME' and index + 1 < len(args) and name is None:
            name = args[index + 1]
            index += 2
        else:
            return _error_line('ERR', HELLO_SYNTAX)
    if login is None:
        return _error_line('NOAUTH', HELLO_NOAUTH)
    return login[0], login[1], (version, name)


# =============================================================================
# THE DATABASE SIDE
# =============================================================================


async def open_upstream(lane: LoginLane, upstream: Upstream) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """
    The connection to the database a login reaches: the one node's, through the lane's checked addresses.

    The one place the upstream is chosen: Redis Cluster (a slot's node) and
    Sentinel (the master a sentinel names) will replace it, every address they
    reach going through the lane's destination check as this one's does.

    Args:
        lane: The login lane (its ``open``: the checked addresses, each address's bound, the login's budget).
        upstream: The upstream :meth:`LoginLane.authorize` named.

    Returns:
        ``(reader, writer)``, plain TCP; TLS is the caller's (:func:`_start_tls`).

    Raises:
        LoginRefused: ``upstream_unreachable`` when no address answers in time.
    """
    return await lane.open(upstream)


async def _start_tls(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, upstream: Upstream) -> None:
    """
    Wrap the hop to the database in TLS right after the connect, before any byte, as the upstream's policy says (rediss).

    Args:
        reader: The database's stream, read side.
        writer: The database's stream, write side; upgraded in place.
        upstream: The upstream, whose policy holds.

    Raises:
        LoginRefused: ``tls_failed`` when the context is missing, the database
            sent bytes before the handshake, or the handshake or the
            certificate check failed.
    """
    tls = upstream.tls
    if not tls.wants:
        return
    if tls.context is None:
        raise LoginRefused('tls_failed', 'The TLS to the database could not be set up')
    # Nothing may come before the handshake: asyncio keeps the buffer across
    # start_tls, so it would be read as if TLS had protected it
    if buffered(reader):
        _log.warning('The redis database at %s:%s sent bytes before its TLS handshake', upstream.host, upstream.port)
        raise LoginRefused('tls_failed', 'The database sent data before its TLS handshake')
    try:
        await writer.start_tls(tls.context, server_hostname=tls.server_hostname)
    except (ssl.SSLError, ConnectionError, OSError, ValueError) as error:
        _log.warning('TLS to the redis database at %s:%s failed: %s', upstream.host, upstream.port, error)
        raise LoginRefused('tls_failed', 'The TLS to the database failed or its certificate was not accepted') from None


async def upstream_login(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    upstream: Upstream,
    hello: Optional[Tuple[bytes, Optional[bytes]]],
    scrubbed: Iterable[str],
) -> bytes:
    """
    Log in to the database as its client, with the connection's user and password; then its db when it is not 0.

    Args:
        reader: The database's stream, read side (TLS already, when the policy wants it).
        writer: The database's stream, write side.
        upstream: The upstream: its user, password and database.
        hello: The node's HELLO version and client name, or None for AUTH.
        scrubbed: The secrets to keep out of the log.

    Returns:
        What the node is answered: ``+OK``, or the database's own HELLO reply.

    Raises:
        _Fail: The database refused the login (its code where the lane names
            it, the lane's words, never its text).
        LoginRefused: ``upstream_protocol`` for a reply the lane cannot read
            or does not expect, ``upstream_lost`` when the database closed.
    """
    user = upstream.user.encode('utf-8')
    password = upstream.password.encode('utf-8')
    secrets = list(scrubbed)

    # Step 1: HELLO with AUTH, its map relayed so RESP3 is negotiated end to
    # end (HELLO exists from Redis 6, whose user is "default" when none is named)
    if hello is not None:
        version, name = hello
        args = [b'HELLO', version]
        if user or password:
            args += [b'AUTH', user or b'default', password]
        if name is not None:
            args += [b'SETNAME', name]
        kind, answer = await _call(reader, writer, args)
        if kind in (b'-', b'!'):
            raise _upstream_refusal(answer, upstream, secrets)
        if kind not in (b'%', b'*'):
            raise LoginRefused('upstream_protocol', 'The database answered HELLO with no map')

    # Step 2: AUTH, the user and the password, or the password alone; a server
    # before 6.0 refuses two arguments and is asked again with the password, as redis-py does
    else:
        answer = b'+OK\r\n'
        if user or password:
            kind, reply = await _call(reader, writer, [b'AUTH', user, password] if user else [b'AUTH', password])
            if user and kind == b'-' and reply.lower().startswith(b'-err wrong number of arguments'):
                kind, reply = await _call(reader, writer, [b'AUTH', password])
            if kind in (b'-', b'!'):
                raise _upstream_refusal(reply, upstream, secrets)
            if reply != b'+OK\r\n':
                raise LoginRefused('upstream_protocol', 'The database answered AUTH with something other than OK')

    # Step 3: the db, when the login names another than 0 (a grant without db
    # 0, or a connection's Test, per db): a refused SELECT refuses the login,
    # so a session never sits in a db the grant does not list
    if upstream.database not in ('', LOGIN_DATABASE):
        kind, reply = await _call(reader, writer, [b'SELECT', upstream.database.encode('utf-8')])
        if kind in (b'-', b'!'):
            refused = _upstream_refusal(reply, upstream, secrets)
            raise _Fail('ERR', SELECT_FAILED, 'select_refused') if refused.error == 'ERR' else refused
        if reply != b'+OK\r\n':
            raise LoginRefused('upstream_protocol', 'The database answered SELECT with something other than OK')
    return answer


def _upstream_refusal(reply: bytes, upstream: Upstream, scrubbed: Iterable[str]) -> _Fail:
    """
    What the node is told of a database's error during the login, its text logged only.

    Args:
        reply: The error reply, as read (``-CODE text`` or a blob error).
        upstream: The upstream that refused.
        scrubbed: The secrets to keep out of the log line.

    Returns:
        The failure to raise: the error's code with the lane's words where
        :data:`UPSTREAM_REFUSALS` names it, ``ERR`` with :data:`BUSY` for a
        server out of clients, else ``ERR`` with :data:`LOGIN_FAILED`.
    """
    # Step 1: the code, checked before anything is logged
    text = _error_text(reply)
    word = text.split(b' ', 1)[0]
    code = word.decode('ascii') if _ERROR_CODE.fullmatch(word) else 'ERR'

    # Step 2: the error, to the server log only: the secrets blanked in the
    # whole text first, then the arguments it echoes (an "unknown command"
    # error's, cut short by Redis, so a secret among them may be cut too)
    # cut off, then the rest cut to its length
    logged = _scrub(text.decode('utf-8', 'replace'), scrubbed).split(_ARGS_ECHO, 1)[0]
    _log.warning(
        'The redis database at %s:%s refused a login lane login (%s): %s',
        upstream.host,
        upstream.port,
        code,
        logged[:_MAX_LOGGED_ERROR],
    )

    # Step 3: what the node may see: the code and the lane's words
    if code == 'ERR' and text[4:].lower().startswith(BUSY.encode('ascii')):
        return _Fail('ERR', BUSY, 'upstream_busy')
    words = UPSTREAM_REFUSALS.get(code)
    if words is None:
        return _Fail('ERR', LOGIN_FAILED, 'upstream_refused')
    return _Fail(code, words, 'upstream_refused')


def _error_text(reply: bytes) -> bytes:
    """An error reply's text: a simple error's line, or a blob error's payload."""
    if reply.startswith(b'!'):
        return reply.split(_CRLF, 1)[1][:-2] if _CRLF in reply else b''
    return reply[1:].split(_CRLF, 1)[0]


async def _call(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, args: Sequence[bytes]
) -> Tuple[bytes, bytes]:
    """
    Send one command to the database and read its one reply, during the login or a Test.

    Args:
        reader: The database's stream, read side.
        writer: The database's stream, write side.
        args: The command, its name first.

    Returns:
        ``(kind, raw)`` of the reply (:func:`_read_reply`).
    """
    writer.write(_command(args))
    await writer.drain()
    return await _read_reply(reader)


async def _read_reply(reader: asyncio.StreamReader, limit: int = MAX_LOGIN_REPLY) -> Tuple[bytes, bytes]:
    """
    One whole reply of the database during the login, RESP2 or RESP3, bounded.

    An attribute (``|``) before it is kept with it, as it came; a push
    (``>``) before it is read and dropped (it answers no command of the
    login), and one inside it is kept as it came but is no element of it.

    Args:
        reader: The database's stream, read side.
        limit: The most bytes it may take.

    Returns:
        ``(kind, raw)``: the reply's type byte and its bytes as they came.

    Raises:
        LoginRefused: ``upstream_protocol`` for a reply that is not RESP or
            is too large or too deep, ``upstream_lost`` when the database closed.
    """
    raw = bytearray()
    unreadable = LoginRefused('upstream_protocol', 'The database sent a reply the login lane cannot read')

    async def frame(depth: int) -> bytes:
        # One frame and every element it holds, appended to raw; its type byte returned
        if depth > _MAX_DEPTH:
            raise unreadable
        try:
            line = await reader.readuntil(_CRLF)
        except asyncio.LimitOverrunError:
            raise unreadable from None
        raw.extend(line)
        if len(raw) > limit or len(line) < 3:
            raise unreadable
        kind, body = line[:1], line[1:-2]
        if kind in _SCALARS:
            return kind
        if not _REPLY_INT.fullmatch(body):
            raise unreadable
        count = int(body)
        if kind in _BLOBS:
            if count == -1 and kind == b'$':
                return kind
            if count < 0 or len(raw) + count + 2 > limit:
                raise unreadable
            data = await reader.readexactly(count + 2)
            if data[-2:] != _CRLF:
                raise unreadable
            raw.extend(data)
            return kind
        if kind in _AGGREGATES:
            if count == -1 and kind == b'*':
                return kind
            if count < 0:
                raise unreadable
            elements = count * 2 if kind in (b'%', b'|') else count
            got = 0
            while got < elements:
                # an attribute annotates the element after it, and a push
                # answers no command: neither is an element itself
                if await frame(depth + 1) not in (b'|', b'>'):
                    got += 1
            return kind
        raise unreadable

    try:
        while True:
            start = len(raw)
            kind = await frame(0)
            if kind == b'|':
                continue
            if kind == b'>':
                del raw[start:]
                continue
            return kind, bytes(raw)
    except (asyncio.IncompleteReadError, ConnectionError):
        raise LoginRefused('upstream_lost', 'The database closed the connection during the login') from None


# =============================================================================
# THE NODE'S COMMANDS
# =============================================================================


async def _line(reader: asyncio.StreamReader, message: str) -> bytes:
    """
    One RESP header line from the node, its CRLF included.

    Args:
        reader: The node's stream.
        message: What the node is told for a line that is not one.

    Returns:
        The line.

    Raises:
        _Protocol: No CRLF within the stream's limit.
        asyncio.IncompleteReadError: The node went away.
    """
    try:
        return await reader.readuntil(_CRLF)
    except asyncio.LimitOverrunError:
        raise _Protocol('protocol', message) from None


def _number(digits: bytes, most: int, message: str, too_large: str) -> int:
    """
    A count or length as Redis reads it (no sign, no leading zero), at most ``most``.

    A line holding anything else (a CR before its CRLF among it) is refused,
    so the lane and Redis always split the node's bytes alike.

    Raises:
        _Protocol: ``protocol`` for a malformed number, ``too_large`` past ``most``.
    """
    if not _CANONICAL.fullmatch(digits):
        raise _Protocol('protocol', message)
    value = int(digits)
    if value > most:
        raise _Protocol('too_large', too_large)
    return value


async def _count(reader: asyncio.StreamReader, most: int, too_large: str) -> Tuple[bytes, int]:
    """
    A command's argument count, its ``*`` already read: one or more, at most ``most``.

    Returns:
        ``(line, count)``, the line with its CRLF.

    Raises:
        _Protocol: Malformed, zero, or past ``most``.
    """
    line = await _line(reader, MALFORMED)
    count = _number(line[:-2], most, MALFORMED, too_large)
    if count < 1:
        raise _Protocol('protocol', MALFORMED)
    return line, count


async def _bulk_header(reader: asyncio.StreamReader, most: int, too_large: str) -> Tuple[bytes, int]:
    """
    A bulk string's header, ``$<length>``, its length at most ``most``.

    Returns:
        ``(line, length)``, the line with its CRLF.

    Raises:
        _Protocol: Not a bulk string, malformed, or past ``most``.
    """
    line = await _line(reader, MALFORMED)
    if line[:1] != b'$':
        raise _Protocol('protocol', MALFORMED)
    return line, _number(line[1:-2], most, MALFORMED, too_large)


async def _bulk_data(reader: asyncio.StreamReader, size: int) -> bytes:
    """
    A bulk string's bytes and the CRLF after them, which must be one.

    Returns:
        The bytes, without the CRLF.

    Raises:
        _Protocol: The two bytes after them are not CRLF.
    """
    data = await reader.readexactly(size + 2)
    if data[-2:] != _CRLF:
        raise _Protocol('protocol', MALFORMED)
    return data[:-2]


async def _read_command(reader: asyncio.StreamReader, most_args: int, most_bulk: int, too_large: str) -> List[bytes]:
    """
    One whole command from the node, before its login: an array of bulk strings within the limits.

    Returns:
        Its arguments, the name first.

    Raises:
        _Protocol: Inline, malformed or past the limits.
        asyncio.IncompleteReadError: The node went away.
    """
    if await reader.readexactly(1) != b'*':
        raise _Protocol('inline', INLINE)
    _, count = await _count(reader, most_args, too_large)
    args: List[bytes] = []
    for _ in range(count):
        _, size = await _bulk_header(reader, most_bulk, too_large)
        args.append(await _bulk_data(reader, size))
    return args


async def _stream_bulk(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, size: int) -> None:
    """
    Relay one bulk string's bytes as they come, then its CRLF, which must be one.

    Raises:
        _Protocol: The two bytes after it are not CRLF (some of it already relayed: the session ends).
        asyncio.IncompleteReadError: The node went away.
    """
    left = size
    while left:
        chunk = await reader.read(min(left, _CHUNK))
        if not chunk:
            raise asyncio.IncompleteReadError(b'', left)
        writer.write(chunk)
        left -= len(chunk)
        if left:
            await writer.drain()
    if await reader.readexactly(2) != _CRLF:
        raise _Protocol('protocol', MALFORMED)
    writer.write(_CRLF)

    # Drained whatever its size: a stream of empty arguments waits on a slow
    # database as a large one does, so the relay never buffers without bound
    await writer.drain()


async def _stream_args(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, count: int) -> None:
    """
    Relay a command's remaining arguments, each header checked, each bulk streamed, the database waited on after each.

    Raises:
        _Protocol: A malformed argument (the session ends).
        asyncio.IncompleteReadError: The node went away.
    """
    for _ in range(count):
        line, size = await _bulk_header(reader, MAX_BULK, MALFORMED)
        writer.write(line)
        await _stream_bulk(reader, writer, size)


# =============================================================================
# THE REPLY COUNT
# =============================================================================


class _Replies:
    """
    The commands relayed and the database's replies seen, so a refusal is written only once every reply owed is through.

    The database's bytes are followed as RESP2 or RESP3 frames as they pass
    (never changed or held): a top-level frame is one reply; a push (``>``)
    and an attribute (``|``) are no reply, and no element of an aggregate
    they come inside. Anything the count cannot follow (a malformed or too
    deep frame, more replies than commands) stops it for good, and a refusal
    then closes the session without a word. No command the lane relays
    answers other than once (a subscription, ``MONITOR`` and ``CLIENT
    REPLY`` are refused).

    Attributes:
        sent: The commands relayed.
        replies: The replies seen.
        counted: False once the count can no longer be trusted.
        sealed: The refusal's line, to write once every reply is through; None while none is pending.
    """

    def __init__(self) -> None:
        """Start at nothing relayed, nothing seen."""
        self.sent = 0
        self.replies = 0
        self.counted = True
        self.sealed: Optional[bytes] = None
        self._line = bytearray()
        self._skip = 0
        self._skip_kind = b''
        self._stack: List[List] = []

    def settled(self) -> bool:
        """True when every command relayed has its reply through and no frame is part-way."""
        return self.counted and self.replies == self.sent and not self._stack and not self._skip and not self._line

    def feed(self, data: bytes) -> None:
        """
        Follow the database's next bytes.

        Args:
            data: The bytes, as relayed.
        """
        if not self.counted:
            return
        try:
            self._feed(data)
        except ValueError:
            self.counted = False
        if self.replies > self.sent:
            self.counted = False

    def _feed(self, data: bytes) -> None:
        """Follow bytes frame by frame; ValueError for any the count cannot follow."""
        at, end = 0, len(data)
        while at < end:
            if self._skip:
                take = min(self._skip, end - at)
                self._skip -= take
                at += take
                if not self._skip:
                    self._done(self._skip_kind)
                continue
            newline = data.find(b'\n', at)
            if newline < 0:
                self._line += data[at:]
                if len(self._line) > _MAX_REPLY_LINE:
                    raise ValueError('a reply line too long')
                return
            self._line += data[at : newline + 1]
            at = newline + 1
            line = bytes(self._line)
            self._line.clear()
            if len(line) < 3 or not line.endswith(_CRLF):
                raise ValueError('not a RESP line')
            self._frame(line[:1], line[1:-2])

    def _frame(self, kind: bytes, body: bytes) -> None:
        """One frame's line: a scalar done, a blob's bytes to pass, or an aggregate's elements to come."""
        if kind in _SCALARS:
            self._done(kind)
            return
        if not _REPLY_INT.fullmatch(body):
            raise ValueError('not a RESP length')
        count = int(body)
        if kind in _BLOBS:
            if count == -1 and kind == b'$':
                self._done(kind)
                return
            if count < 0:
                raise ValueError('a negative length')
            self._skip, self._skip_kind = count + 2, kind
            return
        if kind in _AGGREGATES:
            if count == -1 and kind == b'*':
                self._done(kind)
                return
            if count < 0:
                raise ValueError('a negative count')
            elements = count * 2 if kind in (b'%', b'|') else count
            if not elements:
                self._done(kind)
                return
            if len(self._stack) >= _MAX_DEPTH:
                raise ValueError('a reply too deep')
            self._stack.append([elements, kind])
            return
        raise ValueError('not a RESP type')

    def _done(self, kind: bytes) -> None:
        """A frame of this type is complete: an element of the aggregate around it, or a reply."""
        while True:
            if kind in (b'|', b'>'):
                # an attribute annotates what follows, and a push (Redis 6 may
                # send one between an EXEC array's elements) answers no
                # command: neither is an element of what holds it, nor a reply
                return
            if not self._stack:
                self.replies += 1
                return
            top = self._stack[-1]
            top[0] -= 1
            if top[0]:
                return
            self._stack.pop()
            kind = top[1]


# =============================================================================
# HELPERS
# =============================================================================


def _lane_error(code: str) -> str:
    """
    The error code a lane refusal reaches the node with.

    Args:
        code: The refusal's code.

    Returns:
        ``WRONGPASS`` for the login itself (the engine, the user, the label,
        the type), ``NOPERM`` for what the grant does not allow, else ``ERR``.
    """
    if code in _WRONGPASS_CODES:
        return 'WRONGPASS'
    if code in _NOPERM_CODES:
        return 'NOPERM'
    return 'ERR'


def _error_line(error: str, message: str) -> bytes:
    """
    A RESP simple error: ``-<code> <message>``, with no line break in the message.

    Args:
        error: The code.
        message: The words.

    Returns:
        The line's bytes.
    """
    text = message.replace('\r', ' ').replace('\n', ' ')
    return f'-{error} {text}\r\n'.encode('utf-8')


def _command(args: Sequence[bytes]) -> bytes:
    """A command as a RESP array of bulk strings."""
    return b'*%d\r\n' % len(args) + b''.join(b'$%d\r\n%s\r\n' % (len(arg), arg) for arg in args)


def _forget_secrets(session: _Session) -> None:
    """
    Drop a session's token and upstream password: its login is over.

    Args:
        session: The connection.
    """
    session.secrets.clear()
    if session.upstream is not None and session.upstream.password:
        session.upstream = dataclasses.replace(session.upstream, password='')


def _scrub(text: str, scrubbed: Iterable[str]) -> str:
    """
    A message with every secret in it blanked: the last guard before a log line or an error.

    Args:
        text: The message.
        scrubbed: The secrets (the token, the upstream password).

    Returns:
        The message.
    """
    for secret in scrubbed:
        if secret:
            text = text.replace(secret, '[redacted]')
    return text


__all__: List[str] = [
    'AUTH_AFTER_LOGIN',
    'BUSY',
    'CLIENT_REFUSED',
    'EVERY_DATABASE',
    'GRAPH_CONFIG_REFUSED',
    'HELLO_NOAUTH',
    'INFO_REFUSED',
    'INLINE',
    'LOAD_CSV',
    'LOAD_CSV_REFUSED',
    'LOGIN_DATABASE',
    'LOGIN_FAILED',
    'LOGIN_TIMEOUT',
    'MAX_CHECKED_QUERY_BYTES',
    'MAX_NAME',
    'MAX_PRE_AUTH_ARGS',
    'MAX_PRE_AUTH_BULK',
    'MAX_PRE_AUTH_COMMANDS',
    'NAME_NUL',
    'NAME_TOO_LONG',
    'NEEDS_USER',
    'NOAUTH',
    'NOT_LOCAL',
    'NOT_RELAYED',
    'PRE_PROOF_CUT',
    'PROTOCOL',
    'REFUSAL_DRAIN',
    'RESET_REFUSED',
    'SCRIPTS',
    'SCRIPT_LIBRARY',
    'SELECT_FAILED',
    'SERVER_EGRESS',
    'SERVER_SETTINGS',
    'SERVER_WIDE',
    'UPSTREAM_REFUSALS',
    'RedisTerminator',
    'open_upstream',
    'probe',
    'upstream_login',
]


# =============================================================================
# A CONNECTION'S TEST
# =============================================================================


async def probe(
    lane: LoginLane,
    upstream: Upstream,
    statements: Sequence[bytes],
    *,
    tried: Optional[List[Tuple[str, Optional[str]]]] = None,
) -> List[Optional[str]]:
    """
    Log in to a database exactly as a run does, run each command, and quit (a connection's Test).

    The lane's own steps: :func:`open_upstream` (the checked addresses, the
    type's connect timeout), :func:`_start_tls` as the policy says, then
    :func:`upstream_login` (``AUTH``, then ``SELECT`` for a db other than 0:
    the Test logs in to each db the connection lists), each command, then
    ``QUIT``.

    Args:
        lane: The login lane (its ``open``).
        upstream: Where and as whom (``LoginLane.upstream_for``); its database a db index.
        statements: The commands to run, each its words separated by spaces (``b'PING'``).
        tried: As postgres's probe takes it; a Redis connection names one
            node, so nothing is skipped and it is left as given.

    Returns:
        Per command, None when it ran, else the error code it failed with
        (``NOPERM`` ...); never the database's message.

    Raises:
        LoginRefused: The lane's own codes (``upstream_unreachable``,
            ``tls_failed``), ``login_refused`` with the lane's words and the
            error code when the database refused the login,
            ``upstream_protocol``, ``upstream_lost`` when it broke off.
    """
    reader, writer = await open_upstream(lane, upstream)
    try:
        await _start_tls(reader, writer, upstream)
        try:
            await upstream_login(reader, writer, upstream, None, [upstream.password])
        except _Fail as fail:
            raise LoginRefused('login_refused', f'{fail.message} ({fail.error})') from None
        states: List[Optional[str]] = []
        for statement in statements:
            kind, reply = await _call(reader, writer, statement.split())
            if kind in (b'-', b'!'):
                word = _error_text(reply).split(b' ', 1)[0]
                states.append(word.decode('ascii') if _ERROR_CODE.fullmatch(word) else 'ERR')
            else:
                states.append(None)
        writer.write(_command([b'QUIT']))
        await writer.drain()
        return states
    except (asyncio.IncompleteReadError, ConnectionError, OSError):
        raise LoginRefused('upstream_lost', 'The database closed the connection during the test') from None
    finally:
        writer.close()
