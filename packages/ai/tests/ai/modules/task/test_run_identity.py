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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Where a run lives, as every task event, running-snapshot row and task-list row tells it.

``TaskControl.run_identity`` is the one source of the four facts a client
matches a run by: the full address (project and source are not unique across
developers), the rung that serves it, the registry version a publication's
run serves, and whether that version was pinned by the caller. The lists
that carry these facts stub the method in their own tests, so the method
itself is pinned here on a real control.

``version`` is the version SERVED, not "the pinned version": the version to
open a pinned run's own monitor key or log stream with is ``version`` only
where ``pinned`` is true.
"""

from __future__ import annotations

from ai.modules.task.task_control import TaskControl

ADDRESS = 'acme.myPipe.dropper_1'


def test_a_spec_run_names_its_address_and_rung_and_no_version():
    """The caller's own Play run serves through no publication: no version, no pinned."""
    assert TaskControl(rung='spec', address=ADDRESS).run_identity() == {'address': ADDRESS, 'rung': 'spec'}
    # Whatever the control carries, a spec run reports none
    assert TaskControl(rung='spec', address=ADDRESS, version=3, pinned=True).run_identity() == {
        'address': ADDRESS,
        'rung': 'spec',
    }


def test_a_publications_run_adds_the_version_it_serves():
    """Every rung but spec: the registry version the run serves, and no pinned unless the caller pinned it."""
    for rung in ('me', 'team', 'org', 'public'):
        assert TaskControl(rung=rung, address=ADDRESS, version=3).run_identity() == {
            'address': ADDRESS,
            'rung': rung,
            'version': 3,
        }


def test_a_pinned_run_says_so_beside_its_version():
    """A ``:N`` call: the same version field, with pinned True, which is what tells it from the rung's own run."""
    assert TaskControl(rung='team', address=ADDRESS, version=3, pinned=True).run_identity() == {
        'address': ADDRESS,
        'rung': 'team',
        'version': 3,
        'pinned': True,
    }


def test_a_run_with_no_version_is_never_pinned():
    """Pinned is a fact about a version: with none there is nothing to pin."""
    assert TaskControl(rung='me', address=ADDRESS, pinned=True).run_identity() == {'address': ADDRESS, 'rung': 'me'}


def test_a_control_with_no_address_or_rung_reports_them_empty():
    """The keys are always there, so a client reads them without a guard."""
    assert TaskControl(rung='', address='').run_identity() == {'address': '', 'rung': ''}
