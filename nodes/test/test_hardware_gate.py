# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the dynamic-test gate (framework.gate), warmup selection, and conftest marks."""

from types import SimpleNamespace

import pytest

from ai.common.utils.hardware import CudaMemory, HardwareSnapshot

from . import conftest
from .framework import gate, warmup
from .framework.discovery import NodeTestConfig

HEAVY = {'cuda': {'vramGb': 11}, 'mps': {'ramGb': 32, 'timeout': 1800}}


def _config(name='node', profiles=('p',), capabilities=(), requires=(), libs=(), hardware=None, timeout=60, **kw):
    return NodeTestConfig(
        node_name=name,
        provider=name,
        service_file=f'{name}/services.json',
        requires=list(requires),
        requires_libs=list(libs),
        requires_hardware=hardware,
        profiles=list(profiles),
        capabilities=list(capabilities),
        timeout=timeout,
        config_id=f'{name}:services',
        **kw,
    )


CUDA_8 = HardwareSnapshot('cuda', 'RTX 8G', 8.0, 7.0, 32.0, 20.0, ['engine.exe[1]'])
CUDA_80 = HardwareSnapshot('cuda', 'H100', 80.0, 78.0, 256.0, 200.0)
MAC_36 = HardwareSnapshot('mps', 'Apple Silicon', ram_total_gb=36.0, ram_available_gb=30.0)


# --- build_specs -------------------------------------------------------------


def test_hardware_met_carries_need_and_timeout():
    [spec] = gate.build_specs([_config(hardware=HEAVY, timeout=600)], 'fulltest', MAC_36, strict=False)
    assert spec.runnable and spec.heavy
    assert (spec.device, spec.need_gb, spec.timeout) == ('mps', 32.0, 1800)


def test_strict_turns_hardware_skip_into_failure():
    [spec] = gate.build_specs([_config(hardware=HEAVY)], 'fulltest', CUDA_8, strict=True)
    assert spec.skip is None
    assert spec.fail == '[hardware] node:p: needs 11 GB VRAM; RTX 8G has 8.0 GB'
    assert spec.fail_strict


def test_invalid_requirement_fails_even_when_not_strict():
    [spec] = gate.build_specs([_config(hardware={'cuda': {'vramGB': 1}})], 'fulltest', CUDA_80, strict=False)
    assert spec.fail.startswith('[hardware] node:p: invalid requiresHardware in node/services.json: cuda: unknown key')
    assert spec.heavy and not spec.fail_strict


def test_exclusions_and_profileless_configs():
    configs = [
        _config(name='dbg', capabilities=['debug']),
        _config(name='skipped'),
        _config(name='optin'),
        _config(name='plain', profiles=()),
    ]
    specs = gate.build_specs(configs, 'test', CUDA_8, False, skip_nodes={'skipped', 'optin'}, include_skip={'optin'})
    assert [s.id for s in specs] == ['optin:services:p', 'plain:services']
    assert specs[1].profile is None


# --- snapshot resolution -----------------------------------------------------


def test_env_override(monkeypatch):
    env = {gate.ENV_DEVICE: 'CUDA', gate.ENV_VRAM_GB: '24', gate.ENV_RAM_GB: '64'}
    snap = gate.resolve_snapshot(env, 'http://gpu-box:5565')
    assert (snap.device, snap.vram_total_gb, snap.vram_free_gb, snap.ram_total_gb, snap.source) == (
        'cuda',
        24.0,
        24.0,
        64.0,
        'env',
    )


def test_remote_uri_is_unknown():
    snap = gate.resolve_snapshot({}, 'wss://model.example.com:443')
    assert snap.device is None and snap.source == 'unknown'
    assert 'model.example.com is remote' in snap.note


@pytest.mark.parametrize('uri', ['http://localhost:40001', 'http://127.0.0.1:5565', 'ws://[::1]:5565'])
def test_loopback_uri_probes(monkeypatch, uri):
    monkeypatch.setattr(gate, 'probe_hardware', lambda: CUDA_8)
    assert gate.resolve_snapshot({}, uri) is CUDA_8


# --- lanes -------------------------------------------------------------------


@pytest.mark.parametrize(
    'needs,budget,workers,setting,expected',
    [
        ([10, 10, 10], 100, 1, 'auto', 1),
        ([10, 10, 10], 100, 8, 'auto', 3),
        ([10, 10, 10], 25, 8, 'auto', 2),
        ([30, 2, 2, 2], 31, 8, 'auto', 1),
        ([10, 10, 10], 5, 8, 'auto', 1),
        ([10, None], 100, 8, 'auto', 1),
        ([10, 10], None, 8, 'auto', 1),
        ([10, 10, 10], 1, 8, '2', 2),
        ([10], 100, 8, '4', 1),
        ([], 100, 8, 'auto', 1),
    ],
)
def test_lane_count(needs, budget, workers, setting, expected):
    assert gate.lane_count(needs, budget, workers, setting) == expected


def test_assign_lanes_keeps_peak_within_budget():
    configs = [_config(name=f'n{i}', hardware={'cuda': {'vramGb': gb}}) for i, gb in enumerate([20, 4, 10, 4, 2, 30])]
    configs.append(_config(name='light', hardware=False))
    specs = gate.build_specs(configs, 'fulltest', CUDA_80, False)
    lanes, count = gate.assign_lanes(specs, CUDA_80, workers=4, setting='auto')
    assert count == 4
    assert 'fulltest/light:services:p' not in lanes
    by_lane = {lane: [s.need_gb for s in specs if lanes.get(s.key) == lane] for lane in range(count)}
    assert by_lane == {0: [4.0, 30.0], 1: [20.0, 2.0], 2: [10.0], 3: [4.0]}
    assert sum(max(needs) for needs in by_lane.values()) == 64.0 <= gate.lane_budget_gb(CUDA_80)


# --- preflight ---------------------------------------------------------------


def _clock():
    now = [0.0]
    return (lambda: now[0]), (lambda seconds: now.__setitem__(0, now[0] + seconds))


def test_wait_for_free_vram_times_out():
    clock, sleep = _clock()
    ok, mem = gate.wait_for_free_vram(
        11,
        timeout_s=5,
        poll_s=2,
        probe=lambda: CudaMemory('RTX', 24.0, 3.0, ['engine.exe[9] 20.0 GB']),
        clock=clock,
        sleep=sleep,
    )
    assert not ok and mem.residents == ['engine.exe[9] 20.0 GB']


def test_wait_for_free_vram_fails_closed_without_a_reading():
    # The snapshot came from a working probe, so losing it now is an anomaly: don't
    # start a heavy test on an unverified GPU.
    clock, sleep = _clock()
    for probe in (lambda: None, lambda: CudaMemory('MIG-abc', None, None)):
        ok, _ = gate.wait_for_free_vram(11, timeout_s=5, poll_s=2, probe=probe, clock=clock, sleep=sleep)
        assert not ok


# --- reporting ---------------------------------------------------------------


def test_heavy_nodeids_matches_file_and_param():
    keys = {'fulltest/caption:services:fulltest2:qwen3-vl-4b', 'test/detect:services:rfdetr'}
    ids = [
        'test/test_dynamic_full.py::TestDynamicNodesFull::test_node_cases[caption:services:fulltest2:qwen3-vl-4b]',
        'test/test_dynamic.py::TestDynamicNodes::test_node_cases[caption:services:fulltest2:qwen3-vl-4b]',
        'test\\test_dynamic.py::TestDynamicNodes::test_node_cases[detect:services:rfdetr]',
        'test/test_other.py::test_x[detect:services:rfdetr]',
        'test/test_dynamic.py::TestDynamicNodes::test_plain',
    ]
    assert gate.heavy_nodeids(ids, keys) == [ids[0], ids[2]]


# --- conftest marks ----------------------------------------------------------


class _FakeConfig:
    def __init__(self, snapshot, workers=1, timeout='600'):
        self.stash = pytest.Stash()
        self.stash[conftest._SNAPSHOT] = snapshot
        self.option = SimpleNamespace(dist='loadgroup' if workers > 1 else 'no', tx=['popen'] * workers)
        self._timeout = timeout

    def getoption(self, name, default=None):
        return default

    def getini(self, name):
        return self._timeout


def _marks(param):
    return {mark.name: mark for mark in param.marks}


def test_params_marks(monkeypatch):
    configs = {
        'test': [],
        'fulltest': [
            _config(name='big', hardware={'cuda': {'vramGb': 30, 'timeout': 1200}}),
            _config(name='small', hardware={'cuda': {'vramGb': 2}}),
            _config(name='huge', hardware={'cuda': {'vramGb': 200}}),
            _config(name='light', hardware=False),
        ],
    }
    monkeypatch.setattr(conftest, 'discover_testable_nodes', lambda test_key='test': configs[test_key])
    monkeypatch.delenv(gate.ENV_STRICT, raising=False)
    monkeypatch.setenv(gate.ENV_LANES, 'auto')
    params = {p.id: _marks(p) for p in conftest._params(_FakeConfig(CUDA_80, workers=4), 'fulltest')}

    big = params['big:services:p']
    assert big['xdist_group'].args == ('hw0',)
    assert big['requires_hardware'].kwargs == {'device': 'cuda', 'need_gb': 30.0}
    assert big['timeout'].args == (1200,)
    assert params['small:services:p']['xdist_group'].args == ('hw1',)
    assert 'timeout' not in params['small:services:p']

    huge = params['huge:services:p']
    assert huge['skip'].kwargs['reason'].startswith('[hardware] huge:p: needs 200 GB VRAM')
    assert 'requires_hardware' not in huge and huge['xdist_group'].args == ('hw0',)

    assert params['light:services:p'] == {}


class _FakeItem:
    def __init__(self, snapshot, *marks):
        self._marks = {mark.mark.name: mark.mark for mark in marks}
        self.config = SimpleNamespace(stash=pytest.Stash())
        self.config.stash[conftest._SNAPSHOT] = snapshot

    def get_closest_marker(self, name):
        return self._marks.get(name)


def _no_wait(*args, **kwargs):
    raise AssertionError('VRAM preflight should not run')


def test_setup_fails_strict_hardware_miss(monkeypatch):
    monkeypatch.setattr(gate, 'wait_for_free_vram', _no_wait)
    item = _FakeItem(CUDA_8, pytest.mark.hardware_unmet(reason='[hardware] x:p: needs 11 GB VRAM', strict=True))
    with pytest.raises(
        pytest.fail.Exception, match=r'needs 11 GB VRAM \(strict mode: ROCKETRIDE_TEST_HARDWARE_STRICT is set\)$'
    ):
        conftest.pytest_runtest_setup(item)


def test_setup_fails_when_vram_stays_busy(monkeypatch):
    calls = []

    def short(need):
        calls.append(need)
        return False, CudaMemory('RTX', 8.0, 2.0, ['python.exe[42] 5.5 GB'])

    monkeypatch.setattr(gate, 'wait_for_free_vram', short)
    item = _FakeItem(CUDA_8, pytest.mark.requires_hardware(device='cuda', need_gb=6.0))
    with pytest.raises(pytest.fail.Exception) as excinfo:
        conftest.pytest_runtest_setup(item)
    assert calls == [6.0]
    message = str(excinfo.value)
    assert 'needs 6 GB free VRAM but only 2.0 GB of 8.0 GB is free' in message
    assert '(held by: python.exe[42] 5.5 GB)' in message


@pytest.mark.parametrize(
    'snapshot,device,need',
    [
        (HardwareSnapshot('cuda', 'remote', 80.0, 80.0, source='env'), 'cuda', 6.0),  # override: nothing to probe
        (MAC_36, 'mps', 16.0),  # only CUDA is checked
        (CUDA_8, 'cuda', None),  # no declared need
    ],
)
def test_setup_skips_vram_preflight(monkeypatch, snapshot, device, need):
    monkeypatch.setattr(gate, 'wait_for_free_vram', _no_wait)
    conftest.pytest_runtest_setup(_FakeItem(snapshot, pytest.mark.requires_hardware(device=device, need_gb=need)))


def test_setup_ignores_light_tests(monkeypatch):
    monkeypatch.setattr(gate, 'wait_for_free_vram', _no_wait)
    conftest.pytest_runtest_setup(_FakeItem(CUDA_8))


# --- warmup selection --------------------------------------------------------


FILES = [
    ('config.json', 1),
    ('model.safetensors', 900),
    ('pytorch_model.bin', 900),
    ('onnx/model.onnx', 500),
    ('onnx/model_quantized.onnx', 200),
    ('openvino/openvino_model.bin', 400),
    ('tf_model.h5', 900),
    ('flax_model.msgpack', 900),
    ('tokenizer.json', 2),
]


def test_select_files_prefers_safetensors_and_drops_foreign_formats():
    chosen = warmup.select_files(warmup.ModelRef('a/b'), FILES)
    assert [p for p, _ in chosen] == ['config.json', 'model.safetensors', 'tokenizer.json']
