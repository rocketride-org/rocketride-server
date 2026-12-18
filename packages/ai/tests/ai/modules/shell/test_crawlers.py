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

"""The crawler roster: one constant drives UA classification and the robots.txt named groups."""

from __future__ import annotations

import pytest

import ai.modules.shell.crawlers as crawlers
from ai.modules.shell.crawlers import CRAWLER, HUMAN, classify

REAL_UAS = [
    'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)',
    # Bing sends its token lowercase: matching is case-insensitive.
    'Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)',
]

BROWSER = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
)


@pytest.mark.parametrize('ua', REAL_UAS)
def test_rostered_crawlers_classify_as_crawler(ua):
    assert classify(ua) == CRAWLER


@pytest.mark.parametrize('ua', [BROWSER, 'SomeNewBot/1.0'])
def test_everything_else_is_human(ua):
    assert classify(ua) == HUMAN


def test_unknown_non_browser_uas_are_logged_once_and_bounded(monkeypatch):
    logged = []
    monkeypatch.setattr(crawlers, '_seen_unknown', set())
    # A warning, not debug: production runs without debug tracing, and this log is how the roster grows.
    monkeypatch.setattr(crawlers, 'warning', lambda msg: logged.append(msg))
    classify('SomeNewBot/1.0')
    classify('SomeNewBot/1.0')
    classify(BROWSER)
    assert len(logged) == 1 and 'somenewbot' in logged[0]
    monkeypatch.setattr(crawlers, '_MAX_SEEN', 1)
    classify('OtherBot/2.0')
    assert len(logged) == 1
