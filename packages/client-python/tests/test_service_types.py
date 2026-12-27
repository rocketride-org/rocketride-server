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

"""The service description types: a credentials block's ``when`` and ``credentialModes``, and ``deprecated`` on a property."""

from rocketride import types
from rocketride.types import service


def test_a_credentials_block_types_its_optional_when():
    assert 'when' in service.SERVICE_CREDENTIALS.__optional_keys__


def test_a_credentials_block_types_its_optional_credential_modes():
    assert 'credentialModes' in service.SERVICE_CREDENTIALS.__optional_keys__


def test_a_property_types_its_optional_deprecated_flag():
    prop = getattr(service, 'SERVICE_PROPERTY', None)

    assert prop is not None and {'name', 'path', 'deprecated'} <= prop.__optional_keys__
    assert getattr(types, 'SERVICE_PROPERTY', None) is prop


def test_a_full_definition_types_its_properties():
    assert 'properties' in service.SERVICE_DEFINITION.__optional_keys__
