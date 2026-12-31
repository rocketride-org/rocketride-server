"""
The light host: plain Python that runs one custom node for a pipeline in another process.

    nodehost.py               take a node over the link and serve it, on RR_NODEHOST_PORT (9000)
    nodehost.py --describe    print the hooks the node's class has, as a JSON list, and exit
    nodehost.py --check       print why the node cannot run in a container of its own, as a JSON list; exit 3 if any

The last two look at a node on this machine's disk: a bundle folder (RR_NODEHOST_BUNDLE, bundled.py) or a module on
the import path (RR_NODEHOST_MODULE).

It starts empty, the same for everyone. Whoever starts it writes one line on its stdin, the link (``take_link``): this
container's own key, and the certificate of the one side that may connect. Every connection is TLS under it, and one
without it is closed. The first connection brings the node (``bundle``), or asks for a build (``build``).

Then one thread per connection: the first ``hello`` imports the node and makes its IGlobal, each ``beginInstance`` one
IInstance, and ``attach`` joins a connection to an IInstance that exists, for calls the engine makes on it at the same
time. None of the node's code runs before ``hello``, when the server has already hung up.

What the node prints goes to its pipeline over the link (``Output``), never to the container's own output, which the
runtime may keep: a node may print the key it was given.

It takes one node and one IGlobal in its life and exits when that IGlobal's connection closes, or when the next step
does not come in time. Exit codes: 0 after ``endGlobal``, wire.CUT when the connection closed without it, 3 in all other
cases. Other arguments stay on the command line, where the node's libraries look.
"""

import codecs
import importlib
import importlib.util
import itertools
import json
import os
import re
import signal
import socket
import sys
import tempfile
import threading
import time
import traceback
from types import SimpleNamespace

import bundled
import engLib
from ai.nodebox import wire

HOOK_NAMES = wire.HOOK_NAMES

#: The hooks whose return value the engine reads; it drops the others', so they need no form on the wire
ANSWERS = ('control invoke checkChanged getPermissions getPermissionsBulk outputPermissions getThreadCount').split()

#: The calls that bring the node, before ``hello``
BRINGS = ('bundle', 'build', 'piece', 'fetch')

#: What a node's code may not use here, by the name it is read as, with the words for its author
UNFIT_NAMES = {
    **dict.fromkeys(('state', 'files', 'database', 'vector', 'graph'), 'the storage of self.{0}'),
    **dict.fromkeys(('getPipe', 'putPipe'), 'a pipe of its own (self.{0})'),
    'validateConfig': 'validateConfig, which the engine would never call',
    'writeTag': 'the tags lane (writeTag), which does not cross to a container',
    'GetTokenCounter': "the model's token counter (GetTokenCounter), a function that does not cross to a container",
    'response': "the answer's own fields (currentObject.response)",
    'isRequestCancelled': "the caller's cancel (isRequestCancelled), which does not cross to a container yet",
}

#: How long the host waits for each next step before it ends, in seconds. No closed connection ever tells of a server
#: or an engine that died before its turn came
READY_SECONDS = 600  # with no node, unless the link line says otherwise
BRING_SECONDS = 600  # while a bundle arrives or is built; the server gives up sooner
HELLO_SECONDS = 150  # for the link, and for the engine once the node is here
IMPORT_SECONDS = 900  # for the node's own imports; the engine gives up sooner
BUSY_SECONDS = 600  # for a handshake while calls are in the node (standin.LIMITS, quiet)


#: rocketlib's command for a node's connection, the only one of its channel that is answered here
CREDENTIAL_GET = 'credential.get'

#: The binding the node's IGlobal names while its beginGlobal runs. rocketlib clears it when beginGlobal leaves and
#: then refuses an ask on the IGlobal, as in the engine. It never leaves this process
BUILD = 'build'

#: The codes of an ask that never reached the server (rocketlib.credentials.CredentialUnavailable)
UNASKED = ('no_node', 'no_channel')

#: The pipeline's answer for the node's connection, held for the length of beginGlobal and no longer: after it the
#: node has what it kept, and this process has nothing but the type's name
_granted = _kind = None

#: A connection of each open request, by its ``correlationId``
_requests = {}

#: The calls under way in the node, and when the last one ended
_busy, _quiet = [], [0.0]


def _held():
    """Whether the node may have kept this process's other threads from running in the last moments."""
    return bool(_busy) or time.monotonic() - _quiet[0] < wire.LINK_SECONDS


def _door(command, arguments, data):
    """
    The channel rocketlib sends on, as far as a container has one: the node's own connection, and no storage.

    ``self.server.credentials(type)`` ends here. In beginGlobal the answer is the one the stand-in sent with it. From
    an IInstance the stand-in is asked again, without a word of the node's: it asks the server for the type the
    node declares, for the caller of that request. Either answer is the server's own, a refusal included, so the
    node reads what it would read in the engine. Nothing here logs or keeps an answer.
    """
    from rocketlib import DoorError

    if command != CREDENTIAL_GET:
        raise DoorError(
            f'{command}: storage (self.state, self.files, self.database, self.vector, self.graph) does not reach a '
            'node that runs in a container of its own. Publish it to run with the whole pipeline'
        )
    if not _kind or arguments.get('type') != _kind:  # the server's own refusal of it, and the pipeline is not asked
        raise DoorError(f'{command}: not_declared: the node does not declare this credential type')
    if arguments.get('correlationId') == BUILD:
        answer = _granted
    else:
        # A thread the node made serves no call: it asks on a connection of the request it names
        channel = getattr(engLib.serving, 'channel', None) or _requests.get(arguments.get('correlationId'))
        if channel is None:
            raise DoorError(f'{command}: a thread the node made has no request to ask for')
        answer = channel.call(wire.CREDENTIALS, nested=True)
    if not isinstance(answer, dict) or answer.get('type') != _kind:
        raise DoorError(f'{command}: the pipeline did not answer for this connection')
    if 'refused' in answer:
        code, sentence = answer['refused']
        raise DoorError(sentence if code in UNASKED else f'{command}: {code}: {sentence}')
    return answer['body'], None


#: The longest line the link may be
LINK_BYTES = 65536


def take_link(line):
    """
    This container's side of the link, from the one line on stdin, before any of the node's code is imported.

    The line is JSON: ``certificate`` and ``key`` (this container's own) and ``pipeline`` (the certificate its
    pipeline will prove). It is in no environment variable, argument, image or log, and stdin is closed once it is
    read. What stays is in this process's memory, where the node's code could find it: it lets that code be this
    container, which it already is, and nothing else.

    Returns:
        The TLS context every connection is accepted under, and how many seconds to wait for a node (``seconds`` of
        the line). Without a link the host ends: it never listens.
    """
    try:
        said = json.loads(line)
        link = wire.link(said['certificate'], said['key'], said['pipeline'], True)
        return link, float(said.get('seconds') or READY_SECONDS)
    except Exception:  # never the line itself, which may hold the key
        sys.exit('nodehost: no link was given on stdin, so nothing may connect')


def load(module):
    """
    Import the node as the engine does: IGlobal.py is optional, IInstance.py is not.

    Returns:
        The IGlobal class, the IInstance class and the hooks the engine would find on the latter.
    """
    from rocketlib import IGlobalBase, IInstanceBase, setNodeChannel

    setNodeChannel(_door)
    global_class = IGlobalBase
    if importlib.util.find_spec(f'{module}.IGlobal'):
        global_class = importlib.import_module(f'{module}.IGlobal').IGlobal
    instance_class = importlib.import_module(f'{module}.IInstance').IInstance
    absent = object()
    hooks = [
        name for name in HOOK_NAMES if getattr(instance_class, name, absent) is not getattr(IInstanceBase, name, absent)
    ]
    return global_class, instance_class, hooks


def unfit(module):
    """
    Why a node cannot run in a container of its own, read from its files without running them.

    A name match can be wrong (``request.files``); then the node only runs with the whole pipeline, which is right.

    Returns:
        Sentences for the author, none when the node fits.
    """
    import ast

    # The node's own folder, whether its IInstance is a file or a package in it
    folder = next(iter(importlib.util.find_spec(module).submodule_search_locations))
    found, engine_only = {}, set()
    for at, _, files in os.walk(folder):
        # Every services file an upload may hold: services*.json, in any case
        for name in sorted(n for n in files if n.endswith('.py') or re.fullmatch(r'services.*\.json', n.casefold())):
            with open(os.path.join(at, name), 'rb') as file:
                source = file.read()
            if not name.endswith('.py'):
                text = source.decode('utf-8', errors='replace')
                # As JSON5 writes it too: the key bare or quoted, the value in either quote
                if re.search(r"""["']?capabilities["']?\s*:\s*\[[^\]]*["']gpu["']""", text):
                    found['gpu'] = 'GPU work, which does not reach a container of its own'
                continue
            try:
                # The bytes, read as the import reads them: a byte order mark and a coding line count
                tree = ast.parse(source)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                # No Python the node could import (a template, a sample, a table too deep or too large to
                # compile): it uses none of those names
                continue
            nodes = list(ast.walk(tree))
            held = {  # the names the object is kept under: ``obj = self.instance.currentObject``
                target.id
                for n in nodes
                if isinstance(n, ast.Assign) and getattr(n.value, 'attr', '') == 'currentObject'
                for target in n.targets
                if isinstance(target, ast.Name)
            }
            # Class by class, and the file outside its classes: what one class makes is its own and its
            # subclasses', and no other's
            scopes, todo_scopes = [], [tree]
            while todo_scopes:
                scope = todo_scopes.pop()
                inside, todo = [], list(ast.iter_child_nodes(scope))
                while todo:
                    n = todo.pop()
                    inside.append(n)
                    if isinstance(n, ast.ClassDef):
                        todo_scopes.append(n)
                    else:
                        todo.extend(ast.iter_child_nodes(n))
                names = {getattr(n, 'attr', None) or getattr(n, 'name', None) for n in inside} - {'response'}
                # Only the object's own, never a web client's ``reply.response``
                names |= {
                    n.attr
                    for n in inside
                    if isinstance(n, ast.Attribute)
                    and n.attr == 'response'
                    and (getattr(n.value, 'attr', '') == 'currentObject' or getattr(n.value, 'id', None) in held)
                }
                # Not a name the class makes itself: ``self.state = ...``, ``def graph`` and ``async def files``
                # are its own, and so is ``state = {}`` in the class's own body. A hook is the engine's name
                defs = (ast.FunctionDef, ast.AsyncFunctionDef)
                own = {n.name for n in inside if isinstance(n, defs)}
                if isinstance(scope, ast.ClassDef):
                    own |= {
                        target.id
                        for n in scope.body
                        if isinstance(n, (ast.Assign, ast.AnnAssign))
                        for target in (n.targets if isinstance(n, ast.Assign) else [n.target])
                        if isinstance(target, ast.Name)
                    }
                own -= {'validateConfig', 'writeTag'}
                own |= {
                    n.attr
                    for n in inside
                    if isinstance(n, ast.Attribute)
                    and isinstance(n.ctx, ast.Store)
                    and getattr(n.value, 'id', '') == 'self'
                }
                scopes.append((scope, names, own))
            made = {scope.name: (scope, own) for scope, _, own in scopes if isinstance(scope, ast.ClassDef)}
            for scope, names, own in scopes:
                parents, seen = list(getattr(scope, 'bases', ())), set()
                while parents:  # the classes of this file it extends, and theirs
                    parent = getattr(parents.pop(), 'id', None)
                    if parent in made and parent not in seen:
                        seen.add(parent)
                        own = own | made[parent][1]
                        parents.extend(made[parent][0].bases)
                found.update({name: UNFIT_NAMES[name].format(name) for name in (names - own) & set(UNFIT_NAMES)})
            # What the engine's instance alone answers: ``self.instance.open``, never a file's ``open``
            engine_only |= {
                n.attr
                for n in nodes
                if isinstance(n, ast.Attribute)
                and n.attr in engLib._ENGINE_ONLY
                and getattr(n.value, 'attr', '') == 'instance'
            }
    if engine_only:
        found['instance'] = "the engine's own {0}, which does not cross to a container".format(
            ', '.join(f'self.instance.{name}' for name in sorted(engine_only))
        )
    whole = 'it runs with the whole pipeline, not in a container of its own'
    return [f'this node uses {why}: {whole}' for why in dict.fromkeys(found.values())]


class Output:
    """
    What this process and its children write on stdout and stderr from here on, for the pipeline to fetch.

    Both descriptors become a pipe that a thread empties, so nothing the node writes reaches the container's own
    output, and a node that writes without a reader never blocks. The last ``KEPT`` bytes are held.
    """

    KEPT = 256 << 10

    def __init__(self):
        self._held, self._more = bytearray(), threading.Condition()
        self._read, write = os.pipe()
        os.dup2(write, 1)
        os.dup2(write, 2)
        os.close(write)
        threading.Thread(target=self._empty, daemon=True).start()

    def _empty(self):
        while True:
            data = os.read(self._read, 65536)
            with self._more:
                self._held += data
                del self._held[: -self.KEPT]
                self._more.notify_all()

    def send(self, channel):
        """Pass it on as it comes, as text, until the connection ends. Served for the stand-in's ``output``."""
        text = codecs.getincrementaldecoder('utf-8')('replace')
        while True:
            with self._more:
                while not self._held:
                    self._more.wait()
                data, self._held = bytes(self._held), bytearray()
            try:
                channel.call('output', [text.decode(data)], nested=True)
            except (wire.Lost, wire.Malformed):
                return


class Host:
    """
    The one node this process runs.

    Args:
        load_node: Imports the node and answers as ``load`` does; None until a bundle has arrived.
    """

    def __init__(self, load_node=None):
        self.load, self.arrived = load_node, load_node is not None
        self.node = self.node_global = None
        self.ended = False  # endGlobal was called
        self.sends = wire.MAX_FRAME  # the most bytes of one frame to the engine
        self.instances, self.numbers = {}, itertools.count(1)  # the IInstances that a second connection may join
        self.piped, self.output = False, None  # in a container: what the node prints, from its arrival on
        self._lock, self._timer = threading.Lock(), None
        self._arriving = self._builder = self._folder = None

    def within(self, seconds):
        """End the process unless this is called again within ``seconds``; None: no limit from here on."""
        if self._timer:
            self._timer.cancel()
        self._timer = seconds and threading.Timer(seconds, os._exit, (3,))
        if self._timer:
            self._timer.daemon = True
            self._timer.start()

    def bring(self, method, args):
        """
        Take the node, before ``hello``: the pieces of its bundle, or of a package to build one from.

        Returns:
            For a bundle, True once all of it is here and unpacked. For a build, what bundled.Builder answers.
        """
        if method in ('bundle', 'build'):
            with self._lock:
                if self._folder or self.arrived:
                    raise RuntimeError('this node host already has a node')
                self._folder = tempfile.mkdtemp(prefix='node-')
            self.within(BRING_SECONDS)
            if method == 'build':
                self._builder = bundled.Builder(self._folder)
            elif args[0]['format'] != bundled.FORMAT:
                raise RuntimeError(f'the bundle has format {args[0]["format"]}, this host reads {bundled.FORMAT}')
            else:
                self.output = Output() if self.piped else None
                archive = os.path.join(self._folder, 'archive')
                self._arriving = bundled.Incoming(archive, args[0]['size'], args[0]['sha256'])
                return None
        if self._builder:
            return self._builder.serve(method, args)
        if method != 'piece' or not self._arriving:
            raise RuntimeError(f'{method}: this node host was announced no bundle')
        if not self._arriving.piece(args[0]):
            return False
        archive, folder, self._arriving = self._arriving.path, os.path.join(self._folder, 'bundle'), None
        bundled.unpack(archive, folder)
        os.remove(archive)
        self.load = lambda: load(bundled.attach(folder))
        self.arrived = True
        self.within(HELLO_SECONDS)
        return True

    def hello(self, proto, glb, most=None, outbound=None):
        """
        Import the node and make its IGlobal, once.

        Args:
            proto: The stand-in's version of the wire.
            glb: The engine's facts of the node, its resolved schema among them.
            most: The most bytes of one frame the stand-in takes.
            outbound: The operator's outbound proxy and certificates, as the engine holds them (``Outbound``).
        """
        if proto != wire.PROTO:
            raise RuntimeError(f'the stand-in speaks protocol {proto} and this host {wire.PROTO}')
        with self._lock:
            load_node, self.load = self.load, None
        if not load_node:
            raise RuntimeError('this node host already serves a pipeline' if self.arrived else 'no node is here yet')
        self.within(IMPORT_SECONDS)
        self.sends = most or self.sends
        if outbound:  # before the node is imported: every client it builds takes them from here
            from ai.common.utils import outbound as setting

            setting.set_current(setting.Outbound(**outbound))
        self.node = load_node()
        from rocketlib import IEndpointBase

        engLib.schemas[glb['logicalType']] = glb.pop('schema')
        endpoint = IEndpointBase()
        endpoint.endpoint = engLib.IFilterEndpoint(glb.get('nodeId') or '')
        made = self.node[0]()
        made.IEndpoint, made.glb, made._rr_node = endpoint, SimpleNamespace(**glb), glb['id']
        self.node_global = made
        self.within(None)
        return {'hooks': self.node[2]}

    def begin(self, granted=None):
        """
        Run the node's beginGlobal, where it asks for its connection.

        Args:
            granted: The server's answer for the connection the node declares; None when it declares none.
        """
        global _granted, _kind
        self.node_global._rr_binding = BUILD
        _granted, _kind = granted, granted and granted.get('type')
        try:
            return self.node_global.beginGlobal()
        finally:
            _granted = None


class Connection:
    """One connection from the stand-in, and the node object it stands for; or the one that brings the node."""

    def __init__(self, host, sock, link):
        self.host, self.instance, self.is_global, self.number = host, None, False, None
        self.brings = False
        self._sock, self._link = sock, link

    def run(self):
        try:  # on this thread: one that never finishes its handshake holds up no other
            # A node busy in one long call lets no other thread run, this one's handshake included: it goes on while
            # calls are in the node. With none, a connection that proves nothing is closed soon
            end = time.monotonic() + BUSY_SECONDS
            sock = wire.secure(
                self._sock, self._link, True, wire.LINK_SECONDS, lambda: _held() and time.monotonic() < end
            )
        except (wire.Refused, OSError) as e:
            print(f'nodehost: a connection was closed: {e}', file=sys.stderr)
            return
        self.channel = wire.Channel(sock, self.serve)
        self.channel.sends = self.host.sends
        engLib.serving.channel = self.channel
        self.channel.serve_forever()
        self.host.instances.pop(self.number, None)
        joined = getattr(getattr(self.instance, 'instance', None), 'joined', ())
        if self.channel in joined:
            joined.remove(self.channel)
        for request in [request for request, channel in _requests.items() if channel is self.channel]:
            del _requests[request]
        if self.is_global or (self.brings and not self.host.arrived):
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit((0 if self.host.ended else wire.CUT) if self.is_global else 3)

    def serve(self, method, args, kwargs, frame):
        if method == 'output' or method in BRINGS:  # none of the node's code
            return self._serve(method, args, kwargs, frame)
        _busy.append(method)
        try:
            return self._serve(method, args, kwargs, frame)
        except Exception as e:
            if not hasattr(e, 'ec'):  # not one the node raised to steer the engine
                traceback.print_exc()
            raise
        finally:
            _busy.pop()
            _quiet[0] = time.monotonic()

    def _serve(self, method, args, kwargs, frame):
        if method in BRINGS:
            self.brings = True
            return self.host.bring(method, args)
        if method == 'output':
            return self.host.output and self.host.output.send(self.channel)
        if method == 'hello':
            self.is_global = True  # from here on: a node whose import fails ends with this connection too
            hooks = self.host.hello(**args[0])
            self.channel.sends = self.host.sends
            return hooks
        if self.is_global:
            if method not in ('beginGlobal', 'endGlobal'):
                raise RuntimeError(f'{method} on the global connection')
            if method == 'beginGlobal':
                return self.host.begin(*args)
            self.host.ended = True
            return self.host.node_global.endGlobal()

        if method == 'beginInstance':
            return self._begin(args[0], frame)
        if method == 'attach':
            self.instance = self.host.instances[args[0]]
            self.instance.instance.joined.append(self.channel)
            return None
        if self.instance is None or method not in (*self.host.node[2], 'invoke'):
            raise RuntimeError(f'{method}: not a hook of this node')
        self._see(frame)
        current = self.instance.instance.currentObject
        if method == 'open' and current and current.objectId == args[0].objectId:
            args = [current]  # one object, as in the engine
        value = getattr(self.instance, method)(*args, **kwargs)
        return value if method in ANSWERS else None

    def _begin(self, caller, frame):
        node_global = self.host.node_global
        if node_global is None:
            raise RuntimeError('beginInstance before hello')
        made = self.host.node[1]()
        # What the engine sets, in its order (python-instance.cpp, beginBinding)
        made.IEndpoint = made.endpoint = node_global.IEndpoint
        made._rr_node = node_global._rr_node
        made.IGlobal = node_global
        made.instance = engLib.IFilterInstance(self.channel)
        if caller is not None:
            made._caller = caller
            _requests[caller.get('correlationId')] = self.channel
        self.instance = made
        self._see(frame)
        if 'beginInstance' in self.host.node[2]:
            made.beginInstance()
        self.number = next(self.host.numbers)
        self.host.instances[self.number] = made
        return self.number

    def _see(self, frame):
        if 'obj' in frame:
            entry = self.instance.instance.currentObject = wire.decode(frame['obj'], b'')
            if entry:
                entry.__dict__['_channel'] = self.channel


def serve(sock, host, link):
    """Accept connections for ever, one thread each."""
    while True:
        accepted = None
        try:
            accepted, _ = sock.accept()
            threading.Thread(target=Connection(host, accepted, link).run, daemon=True).start()
        except (OSError, RuntimeError):
            # The node has used up this process's files or threads: that connection fails, the others go on
            if accepted is not None:
                accepted.close()
            time.sleep(0.1)


def look(option):
    """``--check`` and ``--describe``: print what they say of the node on this machine's disk."""
    folder = os.environ.get('RR_NODEHOST_BUNDLE')
    out, sys.stdout = sys.stdout, sys.stderr  # an import that prints must not reach the answer
    module = bundled.attach(folder) if folder else os.environ['RR_NODEHOST_MODULE']
    said = unfit(module) if option == '--check' else load(module)[2]
    print(json.dumps(said), file=out)
    return 3 if said and option == '--check' else 0


def main():
    for option in ('--check', '--describe'):
        if option in sys.argv:
            sys.exit(look(option))
    signal.signal(signal.SIGTERM, lambda *_: os._exit(143))  # the first process of a container ignores it otherwise
    host = Host()
    host.within(HELLO_SECONDS)
    link, ready = take_link(sys.stdin.buffer.readline(LINK_BYTES))
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)  # the node's code finds an empty stdin
    os.dup2(2, 1)
    host.piped = True  # and what it prints goes to its pipeline, not to the container's output
    host.within(ready)
    # Listening means ready: the server tries again until something answers. A port of its own means a plain process on
    # this machine, which only this machine may reach; in a container its runtime decides who does
    port = os.environ.get('RR_NODEHOST_PORT')
    sock = socket.create_server(('127.0.0.1' if port else '', int(port or 9000)), backlog=128)
    serve(sock, host, link)


if __name__ == '__main__':
    main()
