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

"""The suite's failure reports carry no credential (conftest's report hook)."""

import pytest

from tests import conftest
from tests.credential_mask import mask_credentials, mask_report

#: A live test's DSN as an assertion printed it, password and all.
DSN = 'postgresql://doors_audit_t1_rw:s3cr3t-Pa55@127.0.0.1:5432/doors_audit_t1'


@pytest.mark.parametrize(
    ('text', 'masked'),
    [
        (DSN, 'postgresql://doors_audit_t1_rw:***@127.0.0.1:5432/doors_audit_t1'),
        ('mysql+pymysql://root:pw@db:3306/x', 'mysql+pymysql://root:***@db:3306/x'),
        (
            "_idle('postgresql://u:p@h/d', 'postgresql://a:b@h/d')",
            "_idle('postgresql://u:***@h/d', 'postgresql://a:***@h/d')",
        ),
        ('host=db user=u password=hunter2 dbname=x', 'host=db user=u password=*** dbname=x'),
        ('Server=x;PWD=hunter2;Database=y', 'Server=x;PWD=***;Database=y'),
    ],
)
def test_a_password_in_a_url_or_a_key_value_dsn_is_masked(text, masked):
    assert mask_credentials(text) == masked


@pytest.mark.parametrize(
    'text',
    [
        'postgresql://u@127.0.0.1:5432/d',  # no password
        'https://example.com:8443/path',  # a port, not a password
        'assert 4 == 0',
    ],
)
def test_text_with_no_credential_is_left_as_it_is(text):
    assert mask_credentials(text) == text


def _report(longrepr, sections=()):
    return pytest.TestReport(
        nodeid='t.py::t',
        location=('t.py', 1, 't'),
        keywords={},
        outcome='failed',
        longrepr=longrepr,
        when='call',
        sections=list(sections),
    )


def test_a_failure_report_and_its_captured_output_are_masked():
    report = _report(f'E   assert 4 == 0\nE    +  where 4 = _idle({DSN!r})', [('Captured stdout call', f'dsn={DSN}\n')])
    mask_report(report)
    assert 's3cr3t-Pa55' not in str(report.longrepr) and 's3cr3t-Pa55' not in report.sections[0][1]
    assert 'doors_audit_t1_rw:***@' in str(report.longrepr)


def test_a_skip_keeps_its_path_line_reason_tuple_with_the_reason_masked():
    # pytest's -rs summary reads a skip's longrepr as (path, line, reason): a string there crashes the whole summary
    report = _report(('t.py', 3, f'Skipped: set the DSN (e.g. {DSN})'))
    mask_report(report)
    path, line, reason = report.longrepr
    assert (path, line) == ('t.py', 3)
    assert 's3cr3t-Pa55' not in reason and 'doors_audit_t1_rw:***@' in reason


def test_a_report_with_no_credential_keeps_its_own_representation():
    class _Repr:
        def __str__(self):
            return 'E   assert 4 == 0'

    longrepr = _Repr()
    report = _report(longrepr)
    mask_report(report)
    assert report.longrepr is longrepr


def test_the_suite_masks_every_report_through_its_conftest_hook():
    # The hook every test's report passes through (a hookwrapper around pytest_runtest_makereport)
    hook = conftest.pytest_runtest_makereport
    report = _report(f'E   where 4 = _idle({DSN!r})')

    class _Outcome:
        def get_result(self):
            return report

    wrapper = hook(None, None)
    next(wrapper)
    with pytest.raises(StopIteration):
        wrapper.send(_Outcome())
    assert 's3cr3t-Pa55' not in str(report.longrepr)
