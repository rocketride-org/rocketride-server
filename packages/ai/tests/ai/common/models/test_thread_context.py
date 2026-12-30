"""The request a model call works for rides into every thread ``ai.common.models`` starts for it.

GPU time is billed to the request whose context booked it (``metrics._add_engine_time``
reads the current trace from a context variable). A thread started without a
copy of the context books onto no request: its GPU reaches the engine totals
only, and the caller is never charged. These tests pin the caption watchdog's
fix and sweep the package for any thread or executor started without it.
"""

import ast
import contextvars
import pathlib
import threading

import ai.common.models
from ai.common.models.vision.caption import Captioner
from ai.web.metrics import metrics

#: The package swept, as a directory
_PACKAGE = pathlib.Path(ai.common.models.__file__).parent

#: Calls that start work on another thread: a thread, a timer, an executor
_THREAD_CALLS = {'Thread', 'Timer'}
_EXECUTOR_CALLS = {'ThreadPoolExecutor', 'ProcessPoolExecutor', 'run_in_executor'}

#: Threads that do no request's work, by (file under the package, function that starts them), and why they
#: must not carry a request's context: each would bind every request after the first to that first one's trace
_EXEMPT = {
    (
        'device_budget.py',
        '_release_when_idle',
    ): 'one long-lived thread per device that frees the torch cache; it books no metrics',
    ('shared.py', '_hold_if_unused'): 'the idle-hold timer that drops an unused model; it books no metrics',
}


def _call_name(call: ast.Call) -> str:
    """The called name: ``threading.Thread(...)`` and ``Thread(...)`` are both ``Thread``."""
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ''


def _runs_in_a_copied_context(call: ast.Call, function: ast.AST) -> bool:
    """Whether a thread's target is ``contextvars.copy_context().run``, or ``ctx.run`` of a ``ctx`` copied in the same function."""
    target = next((keyword.value for keyword in call.keywords if keyword.arg == 'target'), None)
    if target is None and len(call.args) >= 2:
        target = call.args[1]  # Thread(group, target, ...)
    if not isinstance(target, ast.Attribute) or target.attr != 'run':
        return False
    value = target.value
    if isinstance(value, ast.Call) and _call_name(value) == 'copy_context':
        return True
    if isinstance(value, ast.Name):
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Assign)
                and any(isinstance(name, ast.Name) and name.id == value.id for name in node.targets)
                and isinstance(node.value, ast.Call)
                and _call_name(node.value) == 'copy_context'
            ):
                return True
    return False


def _thread_starts():
    """Every thread, timer or executor call in the package: ``(file, enclosing function, call name, in a copied context)``."""
    starts = []
    for path in sorted(_PACKAGE.rglob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                name = _call_name(node)
                if name in _THREAD_CALLS:
                    copied = _runs_in_a_copied_context(node, function)
                elif name in _EXECUTOR_CALLS:
                    copied = False
                else:
                    continue
                starts.append((path.relative_to(_PACKAGE).as_posix(), function.name, name, copied))
    return starts


def test_every_thread_or_executor_in_the_models_package_carries_the_callers_context():
    """A thread or executor started without the context drops the request: its GPU would be billed to nobody."""
    starts = _thread_starts()
    dropped = [
        (path, function, name)
        for path, function, name, copied in starts
        if not copied and (path, function) not in _EXEMPT
    ]
    assert dropped == [], f'started without contextvars.copy_context().run (or add a reasoned exemption): {dropped}'


def test_every_exemption_still_names_a_thread_start():
    """An exemption whose thread is gone (or now copies the context) is stale: it would hide a new one."""
    unexempted = {(path, function) for path, function, _name, copied in _thread_starts() if not copied}
    assert set(_EXEMPT) <= unexempted


def test_the_caption_watchdog_runs_inference_in_the_callers_context(monkeypatch):
    """The watchdog thread sees the caller's request, so the GPU time ``_infer_local`` books lands on it."""
    seen = []
    captioner = Captioner.__new__(Captioner)
    captioner._worker_lock = threading.BoundedSemaphore(1)
    monkeypatch.setattr(
        captioner, '_infer_local', lambda image, task: seen.append(metrics.current_trace()) or 'a cat', raising=False
    )
    previous = metrics._set_current_trace(42)
    try:
        assert captioner._caption_local(object(), 'caption') == 'a cat'
    finally:
        metrics._set_current_trace(previous)

    assert seen == [42]


def test_the_caption_watchdog_books_to_the_step_in_a_context_captured_under_another_request(monkeypatch):
    """Node code runs caption() in request B's captured context during A's step: the GPU time is A's, never B's."""
    seen = []
    captioner = Captioner.__new__(Captioner)
    captioner._worker_lock = threading.BoundedSemaphore(1)
    monkeypatch.setattr(
        captioner, '_infer_local', lambda image, task: seen.append(metrics.current_trace()) or 'a cat', raising=False
    )
    previous = metrics._set_current_trace(43)  # request B's binding, captured by node code
    captured = contextvars.copy_context()
    metrics._set_current_trace(previous)
    step = metrics._begin_step(44)  # request A's step on this thread
    try:
        assert captured.run(captioner._caption_local, object(), 'caption') == 'a cat'
    finally:
        metrics._end_step(step)

    assert seen == [44]
