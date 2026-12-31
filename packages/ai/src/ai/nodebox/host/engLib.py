"""
The part of the engine's ``engLib`` a node needs, in plain Python, for the light host.

Numbers are the engine's own (packages/server/engine-lib/engLib/store/python/bindings.cpp binds them), read from a
built engine. What only an engine can do raises NotForwarded, never a made-up answer.
"""

import enum
import sys
import threading

from ai.nodebox.wire import ENTRY_FIELDS, ENTRY_FLAGS, FORWARDED, PATH, READS, NotForwarded

#: ``serving.channel``: the connection whose call this thread runs. One request may have several, for calls made at
#: the same time, and what the node calls on the engine goes back on its own. A thread the node made has none
serving = threading.local()


def _channel(first, joined=()):
    """
    The connection a call on the engine goes back on: this thread's own.

    A thread the node made has none. It takes one of its request's on which the engine is in a call, since only
    there is a call back answered: the call that made the thread may have come on any of them.
    """
    return getattr(serving, 'channel', None) or next((one for one in (first, *joined) if one.serving()), first)


class _Enum(enum.Enum):
    """Like a pybind11 enum: it converts to an int and never equals one."""

    def __int__(self):
        return self.value

    __index__ = __int__


def _enum(name, members):
    made = _Enum(name, members, module='engLib')
    if len(made) != len(members):
        raise AssertionError(f'{name}: two names with one value')
    return made


# fmt: off
AVI_ACTION = _enum('AVI_ACTION', {'BEGIN': 0, 'WRITE': 1, 'END': 2})
Lvl = _enum('Lvl', {'Python': 91, 'Remoting': 95, 'DebugOut': 78, 'DebugProtocol': 77})
OPEN_MODE = _enum(
    'OPEN_MODE',
    {
        'NONE': 0, 'TARGET': 1, 'SOURCE': 2, 'SOURCE_INDEX': 3, 'SCAN': 4, 'CONFIG': 5, 'INDEX': 6,
        'CLASSIFY': 7, 'INSTANCE': 8, 'CLASSIFY_FILE': 9, 'HASH': 10, 'STAT': 11, 'REMOVE': 12, 'TRANSFORM':
        13, 'PIPELINE': 14, 'PIPELINE_CONFIG': 15,
    },
)
ENDPOINT_MODE = _enum('ENDPOINT_MODE', {'NONE': 0, 'SOURCE': 1, 'TARGET': 2})
SERVICE_MODE = _enum('SERVICE_MODE', {'NONE': 0, 'SOURCE': 1, 'TARGET': 2, 'NEITHER': 3})
TAG_ID = _enum(
    'TAG_ID',
    {
        'INVALID': 0, 'OBEG': 1195721295, 'OMET': 1413827919, 'OENC': 1129203023, 'SBGN': 1313292883, 'SDAT':
        1413563475, 'SEND': 1145980243, 'OSIG': 1195987791, 'OEND': 1145980239, 'ENCK': 1262702149, 'ENCR':
        1380142661, 'CMPR': 1380994371, 'HASH': 1213415752,
    },
)
Ec = _enum(
    'Ec',
    {
        'NoErr': 0, 'AccessDenied': 1, 'AlreadyOpened': 2, 'BatchExceeded': 3, 'BatchThreshold': 4,
        'BlobImmutable': 5, 'Bug': 6, 'Cancelled': 7, 'Cipher': 8, 'Classify': 9, 'ClassifyContent': 10,
        'CoInit': 13, 'Completed': 14, 'ElevationRequired': 15, 'Empty': 16, 'End': 17, 'Error': 18,
        'Exception': 19, 'Excluded': 20, 'Exists': 21, 'ExpiredAuthentication': 22, 'FactoryNotFound': 23,
        'Failed': 24, 'Fatality': 25, 'FileChanged': 26, 'FileNotChanged': 27, 'Fuse': 28, 'Icu': 29,
        'InvalidAuthentication': 30, 'InvalidCipher': 31, 'InvalidCommand': 32, 'InvalidDocument': 33,
        'InvalidFormat': 34, 'InvalidJson': 35, 'InvalidKeyToken': 37, 'InvalidName': 39, 'InvalidParam': 40,
        'InvalidRpc': 41, 'InvalidSchema': 42, 'InvalidSelection': 43, 'InvalidState': 44, 'InvalidSyntax':
        45, 'InvalidUrl': 46, 'InvalidXml': 47, 'Java': 48, 'Json': 49, 'Locked': 50, 'MaxWords': 51,
        'NoMatch': 52, 'NoPermissions': 53, 'NotFound': 54, 'NotOpen': 55, 'NotSupported': 56, 'OutOfMemory':
        57, 'OutOfRange': 58, 'Overflow': 59, 'Read': 61, 'Recursion': 62, 'RemoteException': 63,
        'RequestFailed': 64, 'ResultBufferTooSmall': 65, 'Retry': 66, 'SQLite': 67, 'ShortRead': 68,
        'Skipped': 69, 'PreventDefault': 70, 'StringParse': 71, 'TestFailure': 72, 'Timeout': 73,
        'Unexpected': 74, 'Warning': 75, 'Write': 76, 'HandleInvalid': 77, 'HandleInvalidSeq': 78,
        'HandleInvalidState': 79, 'HandleOutOfSlots': 80, 'TagInvalidClass': 81, 'TagInvalidFileSig': 82,
        'TagInvalidHdr': 83, 'TagInvalidSig': 84, 'TagInvalidSize': 85, 'TagInvalidType': 86,
        'PackInvalidSig': 87, 'PackInvalid': 88, 'Lz4Inflate': 89, 'Lz4Deflate': 90, 'LicenseLimit': 91,
        'InvalidFilename': 92, 'Crash': 93,
    },
)
# fmt: on


class PROTOCOL_CAPS:
    SECURITY = 1
    FILESYSTEM = 2
    SUBSTREAM = 4
    NETWORK = 8
    DATANET = 16
    SYNC = 32
    INTERNAL = 64
    CATALOG = 128
    NOMONITOR = 256
    NOINCLUDE = 512
    INVOKE = 1024
    REMOTING = 2048
    GPU = 4096
    DEPRECATED = 32768
    EXPERIMENTAL = 65536


class FLAGS:
    NONE = 0
    INDEX = 1
    CLASSIFY = 2
    OCR = 4
    MAGICK = 8
    SIGNING = 64
    OCR_DONE = 128
    PERMISSIONS = 256
    VECTORIZE = 512


class Filters:
    CLASSIFY = 'classify'


class TAG:
    """The type's name only: tags do not cross the wire."""


class Entry:
    """An object record. The engine's own arrives as a read-only copy; one a node makes for itself can be written."""

    def __init__(self, url=''):
        self.__dict__['_values'] = {'url': url} if url else {}
        self.__dict__['_copy'] = False
        self.__dict__['_channel'] = None

    @classmethod
    def from_wire(cls, values):
        entry = cls()
        entry._values.update(values)
        entry.__dict__['_copy'] = True
        return entry

    def __getattr__(self, name):
        values = self._values
        if name in values:
            return values[name]
        if name == 'path' and self._channel:
            return _channel(self._channel).call(PATH, nested=True)
        if name == 'hasPath':  # the engine's own test
            return 'url' in values
        if name in ENTRY_FLAGS:
            return False
        if name in ENTRY_FIELDS:  # unset: what the engine answers
            return 0 if name in ('size', 'flags', 'createTime', 'modifyTime', 'permissionId') else ''
        if name[:3] == 'has' and name[3:4].lower() + name[4:] in ENTRY_FIELDS:
            return name[3].lower() + name[4:] in values
        if name.startswith('__'):
            raise AttributeError(name)
        raise NotForwarded(f'Entry.{name}')

    def __setattr__(self, name, value):
        if self._copy:
            raise NotForwarded(f'Entry.{name} = ...')
        self._values[name] = value

    def toDict(self):
        return dict(self._values)


class IJson:
    """The engine's JSON value: a dict or list whose members are also read as attributes."""

    def __init__(self, value=None):
        self._value = value._value if isinstance(value, IJson) else ({} if value is None else value)

    @staticmethod
    def _wrap(value):
        return IJson(value) if isinstance(value, (dict, list)) else value

    def toDict(self):
        return self._value

    def __getattr__(self, name):
        if name.startswith('_') or not isinstance(self._value, dict) or name not in self._value:
            raise AttributeError(name)
        return self._wrap(self._value[name])

    def __getitem__(self, key):
        return self._wrap(self._value[key])

    def __setitem__(self, key, value):
        self._value[key] = value._value if isinstance(value, IJson) else value

    def __delitem__(self, key):
        del self._value[key]

    def __contains__(self, key):
        return key in self._value

    def __len__(self):
        return len(self._value)

    def __iter__(self):
        return iter(self._value) if isinstance(self._value, dict) else map(self._wrap, self._value)

    def __repr__(self):
        return repr(self._value)

    def keys(self):
        return list(self._value.keys())

    def values(self):
        return [self._wrap(value) for value in self._value.values()]

    def items(self):
        return [(key, self._wrap(value)) for key, value in self._value.items()]

    def get(self, key, default=None):
        return self._wrap(self._value.get(key, default))

    def len(self):
        return len(self._value)

    def clear(self):
        self._value.clear()

    def append(self, value):
        if isinstance(self._value, dict):  # as in the engine: an object becomes the array
            self._value = []
        self._value.append(value._value if isinstance(value, IJson) else value)

    def insert(self, index, value):
        self._at(index, 'insert', len(self._value))
        self._value.insert(index, value._value if isinstance(value, IJson) else value)

    def remove(self, index):
        """Remove the member at an index, as the engine's does: not the first that equals a value."""
        self._at(index, 'remove by index', len(self._value) - 1)
        del self._value[index]

    def _at(self, index, what, last):
        if not isinstance(self._value, list):
            raise ValueError(f'Value must be an array to {what}')
        if not 0 <= index <= last:
            raise ValueError('list index out of range')


#: The engine's instance API that this version leaves out; ``control`` and the rest of FORWARDED go over the wire
_ENGINE_ONLY = frozenset(
    'open close closing cancel emitTrace addPermissions addUserGroupInfo addUserInfo addGroupInfo '
    'traceLevel pipeType bound caller pyInstance next pipe targetObjectUrl '
    'targetObjectPath'.split()
)


class IBindingStamp:
    """
    What ``captureBinding`` answers, for ``self.logger()``: the request's ids as they are now, and its ``sendSSE``.

    An event goes over the request's own connection, from any thread, for as long as the engine's call is under way.
    """

    def __init__(self, channel):
        self._channel = channel
        self.pipeId, self.traceId = (channel.call(name, nested=True) for name in ('pipeId', 'traceId'))

    def sendSSE(self, type, /, **data):  # noqa: A002 - the engine's word
        self._channel.call('sendSSE', [type], data, nested=True)


class IFilterInstance:
    """What a node holds as ``self.instance``: a call on it runs on the engine's own, in the pipeline's process."""

    def __init__(self, channel):
        self._channel = channel
        self.joined = []  #: the request's further connections, for calls the engine makes at the same time
        self.currentObject = None

    def __getattr__(self, name):
        if name in FORWARDED:
            return lambda *args, **kwargs: _channel(self._channel, self.joined).call(name, args, kwargs, nested=True)
        if name in READS:
            return _channel(self._channel, self.joined).call(name, nested=True)
        if name == 'captureBinding':
            return lambda: IBindingStamp(_channel(self._channel, self.joined))
        if name in _ENGINE_ONLY:
            raise NotForwarded(f'self.instance.{name}')
        raise AttributeError(name)


class IFilterEndpoint:
    """
    What a node holds as ``self.IEndpoint.endpoint``: the job's ``nodeId``, and a ``bag`` that only this node fills.

    Nothing else of it is forwarded.
    """

    def __init__(self, node_id=''):
        self.jobConfig, self.bag = IJson({'nodeId': node_id}), {}

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        raise NotForwarded(f'endpoint.{name}')


# ---- module functions ----

#: logical type -> the node's resolved schema, from the stand-in's hello
schemas = {}


def getServiceSchema(name):
    return schemas.get(name)


def args():
    return list(sys.argv)


def isLevelEnabled(*_):
    return False


def isCancelled():
    return False


def isAppMonitor():
    return False


def busyCpuMs():
    return 0.0


def _log(kind):
    """A line for the job log: through the stand-in when this thread serves the engine, else to stderr."""

    def log(*parts):
        text = ' '.join(str(part) for part in parts)
        try:
            serving.channel.call(kind, [text], nested=True)
        except Exception:  # no engine call under way on this thread, or the engine is gone
            print(text, file=sys.stderr, flush=True)

    return log


warning, error = _log('engLib.warning'), _log('engLib.error')


def _nothing(*_, **__):
    """Reports to the engine's monitor, which this version does not carry."""


debug = monitorStatus = monitorCompleted = monitorFailed = monitorMetrics = monitorOther = monitorUser = _nothing
monitorDependencyDownload = _bindMetrics = _nothing


def _absent(name):
    def call(*_, **__):
        raise NotForwarded(f'engLib.{name}')

    return call


expand = _absent('expand')  # the engine's variables are not here, and the text unchanged would be a wrong answer
getCredentialTypes = _absent('getCredentialTypes')
getServiceDefinition = _absent('getServiceDefinition')
getServiceDefinitions = _absent('getServiceDefinitions')
getTask = _absent('getTask')
getVersion = _absent('getVersion')
loadInstalledNodes = _absent('loadInstalledNodes')
nodesSourceDir = _absent('nodesSourceDir')
processArguments = _absent('processArguments')
readLine = _absent('readLine')
releaseGlobals = _absent('releaseGlobals')
validatePipeline = _absent('validatePipeline')
