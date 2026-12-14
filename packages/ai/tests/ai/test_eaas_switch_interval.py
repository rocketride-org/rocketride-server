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

"""The server's interpreter switch interval, RR_SWITCH_INTERVAL_MS: 1 ms unless the operator says otherwise."""

import sys

import pytest

from ai import eaas


def test_unset_or_empty_is_one_millisecond():
    assert eaas.switch_interval_seconds({}) == 0.001
    assert eaas.switch_interval_seconds({'RR_SWITCH_INTERVAL_MS': '  '}) == 0.001


@pytest.mark.parametrize(('text', 'seconds'), [('0.5', 0.0005), ('1', 0.001), (' 2.5 ', 0.0025), ('5', 0.005)])
def test_a_value_from_half_a_millisecond_to_five_is_taken(text, seconds):
    assert eaas.switch_interval_seconds({'RR_SWITCH_INTERVAL_MS': text}) == pytest.approx(seconds)


@pytest.mark.parametrize('text', ['0', '0.4', '5.1', '100', '-1', 'fast', 'nan', 'inf'])
def test_any_other_value_stops_the_start_naming_the_range(text):
    with pytest.raises(SystemExit) as refused:
        eaas.switch_interval_seconds({'RR_SWITCH_INTERVAL_MS': text})
    assert 'from 0.5 to 5' in str(refused.value) and repr(text) in str(refused.value)


def test_the_start_sets_the_interpreters_interval_and_says_so(monkeypatch, capsys):
    before = sys.getswitchinterval()
    monkeypatch.setenv('RR_SWITCH_INTERVAL_MS', '2')
    try:
        eaas._set_switch_interval()
        assert sys.getswitchinterval() == pytest.approx(0.002)
        assert 'Switch interval: 2 ms' in capsys.readouterr().out
    finally:
        sys.setswitchinterval(before)
