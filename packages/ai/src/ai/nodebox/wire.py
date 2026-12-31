"""
The wire between a custom node's stand-in and the light host that runs the real node (protocol 1).

Used by both sides, and by the server, which sends a box its bundle before it lends the box. Frames are
``u32 header length | u32 blob length | UTF-8 JSON header | blob``. A connection carries one call stack: whoever
waits for an answer serves the other side's calls until it comes, strictly last in, first out.

The connection itself is TLS 1.3 (``link``, ``secure``): each side holds a key made for this one container and
answers only the holder of the other.

Before ``hello`` a host takes the node it will run, on a connection that brings nothing else: ``bundle`` with the
archive's ``sha256``, ``size`` and ``format``, then ``piece`` with up to PIECE bytes, until it answers True. A build box
takes ``build`` and ``piece`` instead, and hands the archive back by ``fetch`` (host/bundled.py).
"""

import builtins
import collections
import datetime
import decimal
import json
import re
import select
import socket
import ssl
import struct
import tempfile
import threading
import time
from enum import Enum

PROTO = 1
MAX_FRAME = 1 << 30
MAX_HEAD = 256 << 20  #: the JSON part of a frame
MAX_DEPTH = 200  #: how deep a frame's JSON may nest
MAX_VALUES = 2_000_000  #: how many values a frame's JSON may hold: each costs its reader far more than its bytes
SAME_HASH = 16  #: how many members of one set, or keys of one dict, may share one hash
MAX_TEXT = 1 << 20  #: an error's text, and the file and function it names
CUT = 4  #: the host's exit code when its engine was gone without having ended the node
PIECE = 1 << 20  #: the most of a file one ``piece`` carries, and one read of a socket
_SIZES = struct.Struct('>II')

#: What the engine looks for on a node's class (python-instance.cpp, bindMethod). The stand-in defines no other hook.
HOOK_NAMES = (
    'beginInstance endInstance checkChanged control open flush closing close writeTag writeText writeTable writeWords '
    'writeJson writeAudio writeVideo writeImage writeQuestions writeAnswers writeClassifications '
    'writeClassificationContext writeDocuments getPermissions getPermissionsBulk outputPermissions getThreadCount'
).split()

#: What a node may call on ``self.instance``. The stand-in runs nothing else for the host.
FORWARDED = frozenset(
    ['write' + lane for lane in ('Tag', 'TagBeginObject', 'TagBeginStream', 'TagData', 'TagEndStream', 'TagEndObject')]
    + ['send' + lane for lane in ('Open', 'Close', 'SSE', 'TagMetadata', 'TagBeginObject', 'TagBeginStream')]
    + ['send' + lane for lane in ('TagData', 'TagEndStream', 'TagEndObject')]
    + [
        way + lane
        for way in ('write', 'send')
        for lane in ('Text', 'Table', 'Json', 'Audio', 'Video', 'Image', 'Questions', 'Answers', 'Documents')
        + ('Classifications', 'ClassificationContext')
    ]
    + ['control', 'hasListener', 'getListeners', 'getControllerNodeIds']
)

#: What a node may read from ``self.instance``, when it reads it
READS = frozenset(['pipeId', 'traceId'])

#: The node's lines for the job log; the stand-in writes them with the engine's own functions
LOGS = frozenset(['engLib.warning', 'engLib.error'])

#: Asks for the current object's path when the node reads it, never before: the stand-in answers '' for an object
#: whose protocol has no path form.
PATH = 'currentObject.path'

#: Asks the pipeline for the node's connection again, from an IInstance (a sign-in token near its expiry). It takes no
#: argument: the stand-in asks for the one type the node declares, and the engine names the node and the caller
CREDENTIALS = 'server.credentials'

#: The hooks whose value a node may change in place and let pass: the engine sends the same object on, so what the
#: node changed goes back onto it (a call marked ``back``)
IN_PLACE = frozenset(['writeQuestions', 'writeDocuments', 'writeAnswers'])

#: What an Entry's copy carries
ENTRY_FIELDS = ('objectId', 'name', 'fileName', 'url', 'size', 'mimeType', 'flags', 'createTime', 'modifyTime')
ENTRY_FIELDS += ('permissionId', 'componentId')  # what DocMetadata(self) reads
ENTRY_FLAGS = ('objectFailed', 'objectSkipped')


class Lost(RuntimeError):
    """The other side is gone."""

    def __init__(self, why='the connection to the custom node was lost'):
        super().__init__(why)


class Stuck(RuntimeError):
    """A call went over its time limit and its connection was closed; the node's process may be well."""


class Refused(RuntimeError):
    """The other side did not prove it holds the key made for this container. Never tried again."""


class NotForwarded(RuntimeError):
    """Part of the engine's API this version does not carry."""


class Unencodable(TypeError):
    """A value the wire has no form for."""


class Malformed(ValueError):
    """What the other side sent is not this protocol. It fails the call that read it, never the container."""

    def __init__(self, why):
        self.why = why
        super().__init__(f'not a valid message between a custom node and its pipeline: {why}'[:500])


class TooMuch(Malformed):
    """One request took more out of its container than it may. It ends the connection as a Malformed frame does."""

    def __init__(self, why):
        self.why = why
        ValueError.__init__(self, why)


#: Plain values with a form of their own: the type's name and its text
_TEXT_KINDS = {
    'datetime': (datetime.datetime, datetime.datetime.fromisoformat),
    'date': (datetime.date, datetime.date.fromisoformat),
    'time': (datetime.time, datetime.time.fromisoformat),
    'Decimal': (decimal.Decimal, decimal.Decimal),
}
_SET_KINDS = {'set': set, 'frozenset': frozenset}


# =============================================================================
# Values
# =============================================================================


def _fields(model):
    """Every field of a rocketlib model as it is now, the extra ones included."""
    return {**model.__dict__, **(model.__pydantic_extra__ or {})}


def _schema_type(name, found=None):
    """``found``, else the type of that name in the client's schema."""
    from rocketride import schema

    return found or getattr(schema, name, None) or getattr(schema.question, name, None)


def _named(name):
    """A type's name from the wire: dotted plain words, none of them private."""
    if not isinstance(name, str) or not all(part.isidentifier() and part[0] != '_' for part in name.split('.')):
        raise Unencodable(f'unknown type {str(name)[:80]}')
    return name


def _ours(found):
    """Whether a class is one of the engine's or the client schema's own, the only ones a name may reach."""
    return isinstance(found, type) and (
        found.__module__ in ('engLib', 'rocketlib.types') or found.__module__.startswith('rocketride.schema')
    )


def _model_class(qualname):
    """The rocketlib or schema model of that name; it came over the wire, so no other class is answered."""
    from pydantic import BaseModel
    from rocketlib import types

    found = types
    for part in _named(qualname).split('.'):
        found = getattr(found, part, None)
        if not isinstance(found, type):  # classes inside classes only: never through a module or an object
            found = None
            break
    found = _schema_type(qualname, found)
    if not (_ours(found) and issubclass(found, BaseModel)):
        raise Unencodable(f'unknown type {qualname}')
    return found


def encode(value, blobs, ref=None):
    """
    The JSON form of a value.

    Args:
        value: The value.
        blobs: Gets the frame's one ``bytes`` value.
        ref: The call's param: a value that IS this object is sent as a mark, so it comes back as the same object.

    Raises:
        Unencodable: The value has no form here.
    """
    if value is None or (isinstance(value, (str, int, float)) and not isinstance(value, Enum)):
        return value
    if isinstance(value, Enum) and isinstance(value, (str, int)) and not _ours(type(value)):
        return value.value  # an author's StrEnum or IntEnum: what JSON makes of it in the engine
    if ref is not None and value is ref:
        return {'$t': 'param'}
    kind = type(value)
    if kind is bytes:
        if blobs:
            raise Unencodable('one call carries at most one bytes value')
        blobs.append(value)
        return {'$blob': 1}
    if kind is list:
        return [encode(item, blobs, ref) for item in value]
    if kind is dict:
        # Keys that are not text, or that look like one of our own marks: as pairs
        if '$t' in value or '$blob' in value or not all(isinstance(key, str) for key in value):
            pairs = [[encode(key, blobs, ref), encode(item, blobs, ref)] for key, item in value.items()]
            return {'$t': 'dict', 'd': pairs}
        return {key: encode(item, blobs, ref) for key, item in value.items()}
    if kind is tuple:
        return {'$t': 'tuple', 'd': [encode(item, blobs, ref) for item in value]}
    if kind in _SET_KINDS.values():
        return {'$t': kind.__name__, 'd': [encode(item, blobs, ref) for item in value]}
    if _TEXT_KINDS.get(kind.__name__, (None,))[0] is kind:
        return {'$t': kind.__name__, 'd': str(value) if kind is decimal.Decimal else value.isoformat()}
    if isinstance(value, (datetime.date, datetime.time)):
        # A kind of date or time (a pandas Timestamp) goes as the plain one, and one that stands for none as None
        if value != value:
            return None
        if isinstance(value, datetime.datetime):
            zone = value.utcoffset()
            zone = None if zone is None else datetime.timezone(zone)
            clock = (value.hour, value.minute, value.second, value.microsecond, zone)
            plain = datetime.datetime(value.year, value.month, value.day, *clock, fold=value.fold)
        elif isinstance(value, datetime.date):
            plain = datetime.date(value.year, value.month, value.day)
        else:
            clock = (value.hour, value.minute, value.second, value.microsecond, value.tzinfo)
            plain = datetime.time(*clock, fold=value.fold)
        return encode(plain, blobs, ref)

    module, name = kind.__module__, kind.__name__
    if name == 'Entry' and module == 'engLib':
        return encode_entry(value)
    if name == 'IJson' and module in ('engLib', 'rocketlib.types'):
        import engLib

        return {'$t': 'IJson', 'd': encode(engLib.IJson.toDict(value), blobs, ref)}
    if hasattr(kind, '__members__') and (module == 'engLib' or module.startswith('rocketride.schema')):
        return {'$t': 'enum', 'd': [name, value.name]}
    if module.startswith('rocketride.schema'):
        return {'$t': name, 'd': {key: encode(item, blobs, ref) for key, item in _fields(value).items()}}

    from rocketlib.types import IControl, IInvokeOp

    if isinstance(value, (IControl, IInvokeOp)):
        known = module == 'rocketlib.types'
        name = kind.__qualname__ if known else ('IInvokeOp' if isinstance(value, IInvokeOp) else 'IControl')
        return {'$t': name, 'd': {key: encode(item, blobs, ref) for key, item in _fields(value).items()}}
    # A kind of dict, list or tuple (an OrderedDict, a named tuple) goes as the plain one, a numpy value as Python's
    for plain in (dict, list, tuple):
        if isinstance(value, plain):
            return encode(plain(value), blobs, ref)
    if module == 'numpy' and hasattr(value, 'tolist'):
        # A date finer than Python's would come out of tolist() as a bare number
        if value.dtype.kind == 'M' and str(value.dtype)[-3:-1] in ('ns', 'ps', 'fs', 'as'):
            value = value.astype('datetime64[us]')
        return encode(value.tolist(), blobs, ref)
    raise Unencodable(
        f'a value of type {module}.{kind.__qualname__} cannot cross between a custom node and the pipeline. Send '
        'None, bool, int, float, str, bytes, list, dict, tuple, set, date, time or Decimal; str(value) often does'
    )


def encode_entry(entry):
    """A read-only copy of the engine's object record."""
    # The component's id as the engine answers it, set or not: it signs the documents made of the object
    sent = [
        name for name in ENTRY_FIELDS if name == 'componentId' or getattr(entry, 'has' + name[0].upper() + name[1:])
    ]
    fields = {name: getattr(entry, name) for name in sent}
    return {'$t': 'Entry', 'd': {**fields, **{name: getattr(entry, name) for name in ENTRY_FLAGS}}}


def _apart(members):
    """
    The members of a set, or the keys of a dict, when they do not fall on a few places of its table.

    The other side chose them. Whole numbers that share one hash make each insert walk all those before it, and a
    frame of them would hold its reader for hours.

    Raises:
        Unencodable: More than a few of them share a hash.
    """
    # The largest group, not all the repeats: -1 and -2 share a hash, so a grid of small numbers repeats often
    if members and max(collections.Counter(map(hash, members)).values()) > SAME_HASH:
        raise Unencodable('a set or a dict whose members share one hash')
    return members


def decode(value, blob, ref=None):
    """The value a JSON form stands for; the reverse of ``encode``."""
    if isinstance(value, list):
        return [decode(item, blob, ref) for item in value]
    if not isinstance(value, dict):
        return value
    if '$blob' in value:
        return blob
    if '$t' not in value:
        return {key: decode(item, blob, ref) for key, item in value.items()}

    name, data = value['$t'], value.get('d')
    if name == 'param':
        return ref
    if name == 'dict':
        return dict(
            zip(_apart([decode(key, blob, ref) for key, _ in data]), (decode(item, blob, ref) for _, item in data))
        )
    if name == 'tuple':
        return tuple(decode(item, blob, ref) for item in data)
    if name in _SET_KINDS:
        return _SET_KINDS[name](_apart([decode(item, blob, ref) for item in data]))
    if name in _TEXT_KINDS:
        return _TEXT_KINDS[name][1](data)
    if name in ('enum', 'Entry', 'IJson'):
        import engLib

        if name == 'enum':
            kind = _schema_type(_named(data[0]), getattr(engLib, data[0], None))
            if not (_ours(kind) and hasattr(kind, '__members__')):
                raise Unencodable(f'unknown type {data[0]}')
            return kind.__members__[data[1]]
        if name == 'IJson':
            return engLib.IJson(decode(data, blob, ref))
        if not hasattr(engLib.Entry, 'from_wire'):
            raise Unencodable('an Entry goes to the node only')
        return engLib.Entry.from_wire(data)
    # As it was, not validated again: a Doc's own defaults do not pass its validation
    return _model_class(name).model_construct(**{key: decode(item, blob, ref) for key, item in data.items()})


# =============================================================================
# The param of invoke and control, and what passes a hook: changed in place by the callee
# =============================================================================


def _param_of(method, args, back=False):
    """The argument whose changes go back to the caller, or None."""
    if method == 'invoke' or (back and method in IN_PLACE):
        return next(iter(args), None)  # None too when the call has a None param
    if method == 'control':
        return next((arg for arg in args if hasattr(arg, 'control')), None)
    return None


def _encode_param(param, blobs):
    if isinstance(param, list):  # the documents of a lane
        return {'items': encode(param, blobs)}
    fields = param if isinstance(param, dict) else _fields(param)
    inner = fields.get('param')
    return {key: encode(item, blobs, None if key == 'param' else inner) for key, item in fields.items()}


def _put(target, name, value):
    """Set one field of a param; on an object only a public one, since the name came over the wire."""
    from rocketlib import IInstanceBase

    if not isinstance(target, dict) and name[:1] == '_':
        raise Malformed(f'a change to {name[:80]!r} of the param of a call')
    IInstanceBase._set_param_field(target, name, value)


def _write_back(param, coded, blob):
    """Put every field of the callee's param on the caller's own object, which others may hold."""
    if isinstance(param, list):
        param[:] = decode(coded['items'], blob)
        return
    held = param.get('param') if isinstance(param, dict) else getattr(param, 'param', None)
    for key, item in coded.items():
        new = decode(item, blob, held)
        if key == 'param' and held is not None and new is not None:  # the operation inside a control envelope
            for name, field in (new if isinstance(new, dict) else _fields(new)).items():
                _put(held, name, field)
        else:
            _put(param, key, new)


# =============================================================================
# Errors
# =============================================================================


#: What the engine reads from an exception marked ``__formatted`` (call.hpp) instead of looking at its traceback. With
#: it, an error names the file and line of the node's own code, not of this file.
ENGINE_FIELDS = ('code', 'message', 'filename', 'function', 'line')


def encode_error(error):
    """The fields of an ``err`` frame: the type and text Python sees, and the code, text and place the engine reads."""
    from rocketlib import Ec

    code = getattr(error, 'ec', None)
    if type(code) is not type(Ec.Exception):  # an attribute of the author's own that only has the name
        code = None
    try:
        text = str(error)[:MAX_TEXT]
        message = text if code is None else str(getattr(error, 'msg', text))[:MAX_TEXT]
    except Exception:  # the author's own __str__ fails; the engine's words for it
        text = message = f'The Python exception {type(error).__name__} could not be read'
    if hasattr(error, '__formatted'):  # it already crossed the engine or this wire, and keeps its first place
        engine = {name: getattr(error, name) for name in ENGINE_FIELDS}
    else:
        frame, line, function = error.__traceback__, -1, '<Unknown>'
        filename = function
        while frame:
            filename, function, line = frame.tb_frame.f_code.co_filename, frame.tb_frame.f_code.co_name, frame.tb_lineno
            frame = frame.tb_next
        number = int(Ec.Exception if code is None else code)
        engine = dict(zip(ENGINE_FIELDS, (number, message, filename, function, line)))
    if code is not None:  # APERR
        text, code = message, next((n for n, ec in Ec.__members__.items() if int(ec) == int(code)), 'Exception')
    return {'ec': code, 'type': type(error).__name__, 'msg': text, 'engine': engine}


def decode_error(frame):
    """The exception an ``err`` frame stands for: caught and read like the first one, a class of the author's included."""
    from rocketlib import APERR, Ec

    name, text = frame['type'], frame['msg'][:MAX_TEXT]
    name = name if name.isidentifier() else 'Exception'
    if frame['ec']:
        error = APERR(Ec.__members__.get(frame['ec'], Ec.Exception), text)
    else:
        kind = getattr(builtins, name, None)
        known = isinstance(kind, type) and issubclass(kind, Exception)
        told = {'__str__': lambda _: text}
        try:
            error = type(name, (kind if known else RuntimeError,), told)(text)
        except TypeError:  # one that needs more than a message
            error = type(name, (RuntimeError,), told)(text)
    # Only the five the engine reads, each of the type it casts to: the frame came over the wire
    for field, usual in zip(ENGINE_FIELDS, (int(Ec.Exception), text, '<Unknown>', '<Unknown>', -1)):
        value = frame['engine'].get(field)
        value = value if type(value) is type(usual) else usual
        setattr(error, field, value[:MAX_TEXT] if isinstance(value, str) else value)
    setattr(error, '__formatted', True)
    return error


# =============================================================================
# The link: who may be at the other end
# =============================================================================

#: A side's handshake; a pod that only holds the port open gets no longer
LINK_SECONDS = 10


def identity():
    """
    A new key and its certificate, for one side of one container's link. Made by the pipeline's side only.

    The certificate is signed by its own key and names nobody: the other side is given exactly this certificate and
    trusts nothing else, so holding the key is the proof. It ends with the container, not on its date.

    Returns:
        The certificate and the key, as PEM text.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    serial = x509.random_serial_number()
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, f'rr-node-link-{serial:x}')])
    now = datetime.datetime.now(datetime.timezone.utc)
    made = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
    made = made.serial_number(serial).not_valid_before(now - datetime.timedelta(days=1))
    made = made.not_valid_after(now + datetime.timedelta(days=3650)).sign(key, hashes.SHA256())
    pem = serialization.Encoding.PEM
    plain = key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return made.public_bytes(pem).decode(), plain.decode()


def link(certificate, key, theirs, server):
    """
    One side's rules for the connection: TLS 1.3, this side's key, and the one certificate the other must prove.

    Args:
        certificate: This side's certificate, PEM.
        key: Its key, PEM. On disk only inside this call, in a file no other user can read: ssl loads keys from files.
        theirs: The other side's certificate, PEM: the only one trusted.
        server: True for the host, which listens.
    """
    # Never the class the ssl module names: once a process trusts the operating system's store, that one trusts it
    # beside whatever is loaded, and this link trusts the other side's one certificate alone
    from ai.common.ssl import PinnedContext

    context = PinnedContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = False  # a pod has no name to check; the certificate itself is pinned
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cadata=theirs)
    with tempfile.NamedTemporaryFile('w') as file:
        file.write(certificate + key)
        file.flush()
        context.load_cert_chain(file.name)
    if server:
        context.num_tickets = 0  # nothing arrives outside a call, so an idle connection that turns readable has ended
    return context


def secure(sock, context, server, seconds=LINK_SECONDS, held=None):
    """
    Put a new connection under the link before a byte of the protocol crosses it.

    Args:
        sock: The connected socket.
        context: This side's ``link``.
        server: True for the host.
        seconds: How long the other side's handshake may take.
        held: Asked when that is over: True while this process could not run, so the wait begins again.

    Returns:
        The socket to give a Channel. ``sock`` is closed when this raises.

    Raises:
        Refused: The other side showed another certificate, or none.
        OSError: The connection ended first: nothing listens yet, or the other side refused this one.
    """
    sock.settimeout(seconds)
    try:
        sock = context.wrap_socket(sock, server_side=server, do_handshake_on_connect=False)
        while True:
            try:
                sock.do_handshake()
                return sock
            except TimeoutError:
                if not (held and held()):
                    raise
    except ssl.SSLError as e:
        sock.close()
        # The host refuses whatever fails: another key, no certificate, no TLS. The pipeline's side only another key:
        # its other failures are a container that is not up yet, and are tried again
        if server or isinstance(e, ssl.SSLCertVerificationError):
            raise Refused(f'the other end did not prove the key made for this container: {e.reason}') from e
        raise
    except BaseException:
        sock.close()
        raise


# =============================================================================
# The connection
# =============================================================================

#: The members each kind of frame must have, and their types
_NEEDS = {
    'call': {'id': int, 'm': str, 'a': list},
    'ret': {'id': int, 'v': object},
    'err': {'id': int, 'type': str, 'msg': str, 'engine': dict},
}


def _check(frame):
    """
    Refuse a frame of the wrong shape, before anything reads a member of it.

    Raises:
        Malformed: A member is missing or of the wrong type, or the frame nests deeper than MAX_DEPTH.
    """
    kind = frame.get('t') if isinstance(frame, dict) else None
    needs = _NEEDS.get(kind) if isinstance(kind, str) else None
    if needs is None or not all(key in frame and isinstance(frame[key], kind) for key, kind in needs.items()):
        raise Malformed('a frame of the wrong shape')
    if not (isinstance(frame.get('k', {}), dict) and isinstance(frame.get('param', {}), dict)):
        raise Malformed('a frame of the wrong shape')
    if not isinstance(frame.get('ec'), (str, type(None))):
        raise Malformed('a frame of the wrong shape')
    if _deep(frame):
        raise Malformed(f'a frame nested deeper than {MAX_DEPTH}')


def _deep(frame):
    """Whether a frame nests deeper than MAX_DEPTH."""
    level = [frame]
    for _ in range(MAX_DEPTH):  # level by level, so a deep frame costs no deep recursion here
        level = [
            item
            for value in level
            if isinstance(value, (dict, list))
            for item in (value.values() if isinstance(value, dict) else value)
        ]
        if not level:
            return False
    return True


_TEXTS = re.compile(rb'"[^"]*"')
_PIECE = 1 << 20  #: how much of a frame is counted at a time, so that counting costs no more than the frame


def _values(head):
    """
    How many values a frame's JSON holds at most, counted in its bytes before any of them is made.

    With each text taken as one value, every value but the first follows a comma or opens a list or dict that is not
    empty. Counted a piece at a time, each cut between two texts, and no further than the limit.
    """
    head = head.replace(b'\\\\', b'').replace(b'\\"', b'')  # every quote left opens or closes a text
    count, at = 1, 0
    while at < len(head) and count <= MAX_VALUES:
        end = head.find(b'"', at + _PIECE)
        end = len(head) if end < 0 else end + head.count(b'"', at, end) % 2  # with the quote that closes a text
        bare = _TEXTS.sub(b'0', head[at:end])
        count += sum(bare.count(mark) for mark in (b',', b'[', b'{')) - bare.count(b'[]') - bare.count(b'{}')
        at = end
    return count


class Channel:
    """
    One connection, either side.

    Args:
        sock: The connected socket, owned from here on.
        serve: ``serve(method, args, kwargs, frame)`` runs a call from the other side and returns its value.
        timeout: Seconds to wait for each read. None: no limit, as in the engine, where a slow node is only slow. A
            node that ended closes the connection, and a machine that is gone stops answering TCP's keep-alive, which
            the kernel answers however busy the node is. The stand-in sets one with ``limit``; the host has none.
    """

    def __init__(self, sock, serve, timeout=None):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            idle = socket.TCP_KEEPIDLE if hasattr(socket, 'TCP_KEEPIDLE') else socket.TCP_KEEPALIVE  # Linux, macOS
            sock.setsockopt(socket.IPPROTO_TCP, idle, 15)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(timeout)
        self._sock, self._serve = sock, serve
        self._lock = threading.RLock()
        self._next = 0
        self._serving = 0
        self._longest = None
        self._broken = None
        self.closed = False
        #: The most bytes of a frame's JSON, and of its blob, that this side sends and takes
        self.sends = self.takes = MAX_FRAME
        #: Bytes sent and taken; several connections to one box may share a list
        self.tally = [0, 0]
        #: The bytes this side still takes, in a list the connections of one request share; None for no such limit
        self.left = None

    def limit(self, quiet, longest=None):
        """
        Limit every call made from here on.

        Args:
            quiet: Seconds the other side may neither answer nor call back; an answer or a call back counts once
                all of it has come. Time this side spends running a call back does not count, so a node that
                streams, or waits for the rest of the pipeline, is never cut.
            longest: Seconds a whole call may take, looked at after each call back; None for no such limit.
        """
        self._sock.settimeout(quiet)
        self._longest = longest

    def alive(self, wait=0):
        """
        False once the other side has closed. Reads nothing; only asked while no call is under way.

        Args:
            wait: Seconds to wait for its end, when another connection to the same process has just ended.
        """
        if self.closed:
            return False
        try:
            if not select.select([self._sock], [], [], wait)[0]:
                return True
            if isinstance(self._sock, ssl.SSLSocket):  # TLS has no peek, and nothing but the end comes unasked
                return False
            return bool(self._sock.recv(1, socket.MSG_PEEK))
        except (OSError, ValueError):
            return False

    def serving(self):
        """Whether a call from the other side is under way on it: only then is a call back answered (``nested``)."""
        return bool(self._serving)

    def claim(self):
        """Take the connection for this thread if no other thread is in a call on it; ``release`` gives it back."""
        return self._lock.acquire(blocking=False)

    def release(self):
        self._lock.release()

    def close(self):
        self.closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)  # wakes a thread that is reading
        except OSError:
            pass
        self._sock.close()

    # ---- frames ----

    def _send(self, header, blobs):
        # What the other side would refuse is refused here, before a byte: the connection stays good
        if _deep(header):
            raise Unencodable(f'a value nested deeper than one call may carry (about {MAX_DEPTH} levels)')
        try:
            head = json.dumps(header, ensure_ascii=False, separators=(',', ':')).encode('utf-8', 'surrogatepass')
        except ValueError as e:  # a number of thousands of digits
            raise Unencodable(f'a value JSON has no form for: {e}') from e
        if _values(head) > MAX_VALUES:
            raise Unencodable(f'more than {MAX_VALUES} values in one call: send them in several')
        blob = blobs[0] if blobs else b''
        if len(head) > min(MAX_HEAD, self.sends) or len(blob) > self.sends:  # before a byte: the connection stays good
            raise Unencodable(f'a value over the limit of one call ({min(MAX_HEAD, self.sends) / 2**20:g} MB)')
        self.tally[0] += _SIZES.size + len(head) + len(blob)
        start = _SIZES.pack(len(head), len(blob)) + head
        if len(blob) < 65536:
            self._sock.sendall(start + blob)
        else:  # no copy of a large file
            self._sock.sendall(start)
            self._sock.sendall(blob)

    def _exactly(self, size, until=None):
        # Memory grows with what arrived, never with the size the other side announced
        data = bytearray()
        while len(data) < size:
            piece = self._sock.recv(min(size - len(data), PIECE))
            if not piece:
                raise EOFError
            data += piece
            if until and len(data) < size and time.monotonic() > until:
                raise TimeoutError
        return bytes(data)

    def _receive(self):
        # A frame is one answer or one call back, however many pieces it comes in: the time the other side may be
        # quiet is counted to its last byte, not from each piece
        quiet = self._sock.gettimeout()
        until = quiet and time.monotonic() + quiet
        head, blob = _SIZES.unpack(self._exactly(_SIZES.size, until))
        if head > min(MAX_HEAD, self.takes) or blob > self.takes:
            raise Malformed(f'a frame of {head} and {blob} bytes, over the limit')
        self.tally[1] += _SIZES.size + head + blob
        if self.left is not None:
            self.left[0] -= head + blob
            if self.left[0] < 0:  # before it is read: this connection is over, the container is not
                raise TooMuch(
                    'the custom node sent its pipeline more than one request may take out of it '
                    '(RR_NODE_BOX_MAX_REQUEST_OUTPUT, 32 MB unless the server says otherwise)'
                )
        head, blob = self._exactly(head, until), self._exactly(blob, until)
        if _values(head) > MAX_VALUES:  # before it is parsed: each value costs its reader far more than its bytes
            raise Malformed(f'a frame of more than {MAX_VALUES} values')
        try:
            frame = json.loads(head)
        except (ValueError, RecursionError) as e:
            raise Malformed('a frame that is not JSON') from e
        _check(frame)
        return frame, blob

    # ---- calls ----

    def call(self, method, args=(), kwargs=None, *, nested=False, **more):
        """
        Call the other side and return its value; its calls back are served meanwhile, on this thread.

        Args:
            method: The method's name.
            args: Its arguments.
            kwargs: Its named arguments.
            nested: The host's calls back: refused outside a call from the engine, when nobody would answer.
            **more: Further header fields.

        Raises:
            Lost: The connection ended.
            Exception: What the other side raised.
        """
        with self._lock:
            if self._broken:
                raise type(self._broken)(self._broken.why)
            if self.closed:
                raise Lost()
            if nested and not self._serving:
                raise RuntimeError(f'{method}: the engine call this node was serving has finished')
            blobs, param = [], _param_of(method, args, more.get('back'))
            self._next += 1
            number = self._next
            header = {'t': 'call', 'id': number, 'm': method, 'a': [encode(arg, blobs) for arg in args], **more}
            if kwargs:
                header['k'] = {key: encode(item, blobs) for key, item in kwargs.items()}
            try:
                frame, blob = self._answer(header, blobs, number)
            except (TimeoutError, Stuck) as e:  # the stream is cut mid-call, so this connection is over
                quiet = self._sock.gettimeout()
                self.close()
                if isinstance(e, Stuck):
                    raise
                raise Stuck(f'the custom node neither answered nor called the engine for {quiet:g} s') from e
            except Malformed as e:  # this connection is of no more use; the container and its other requests are
                self._broken = e
                self.close()
                raise
            except (OSError, EOFError, ValueError, KeyError) as e:
                self.close()
                raise Lost() from e
        try:
            if param is not None and 'param' in frame:
                _write_back(param, frame['param'], blob)
            if frame['t'] == 'ret':
                return decode(frame['v'], blob, param)
            error = decode_error(frame)
        except Malformed:
            raise
        except Exception as e:  # a well-framed answer with a value that is not one of ours
            raise Malformed(f'{method}: {type(e).__name__}: {e}') from e
        try:
            raise error
        finally:
            del error  # its traceback holds this frame: a cycle would keep the caller's objects until a collection

    def _answer(self, header, blobs, number):
        end = self._longest and time.monotonic() + self._longest
        self._send(header, blobs)
        while True:
            frame, blob = self._receive()
            if frame['t'] != 'call':
                if frame['id'] != number:
                    raise Malformed('an answer out of order')
                return frame, blob
            self._run(frame, blob)
            if end and time.monotonic() > end:
                raise Stuck(f'the custom node took over {self._longest:g} s for one call')

    def _run(self, frame, blob):
        """Serve one call and send its answer."""
        param = None
        with self._lock:
            self._serving += 1
        # The lock is free while the node's code runs, so a thread the node waits for can call back too
        try:
            args = decode(frame['a'], blob)
            param = _param_of(frame['m'], args, frame.get('back'))
            value = self._serve(frame['m'], args, decode(frame.get('k', {}), blob), frame)
            answer, blobs = self._reply(frame, param, value=value)
        except BaseException as e:
            if self.closed:
                with self._lock:
                    self._serving -= 1
                if isinstance(e, Stuck):  # a call made from inside this one closed it: say that, not "lost"
                    raise
                raise Lost() from e
            try:
                answer, blobs = self._reply(frame, param, error=e)
            except Exception as second:  # the param cannot go back: never lose that silently
                answer, blobs = self._reply(frame, None, error=second)
        with self._lock:
            self._serving -= 1
            try:
                self._send(answer, blobs)
            except Unencodable as large:  # said to the caller, instead of an end of the connection
                self._send(*self._reply(frame, None, error=large))

    @staticmethod
    def _reply(frame, param, value=None, error=None):
        blobs = []
        if error is None:
            answer = {'t': 'ret', 'id': frame['id'], 'v': encode(value, blobs, param)}
        else:
            answer = {'t': 'err', 'id': frame['id'], **encode_error(error)}
        # What passed a hook goes back only when the node changed it
        if param is not None and not (frame.get('back') and encode(param, []) == frame['a'][0]):
            answer['param'] = _encode_param(param, blobs)
        return answer, blobs

    def serve_forever(self):
        """Serve calls until the other side closes the connection (the host's side of it)."""
        try:
            while True:
                self._run(*self._receive())
        except (OSError, EOFError, ValueError, Lost):
            pass
        finally:
            self.close()
