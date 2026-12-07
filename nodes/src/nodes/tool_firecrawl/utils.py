# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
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
# =============================================================================

from typing import Callable, Any
import time

from rocketlib import debug

from .firecrawl_api import FirecrawlError


#: Attempts at a rate-limited call (429), the first included; then the 429 is raised.
RATE_LIMIT_ATTEMPTS = 5

#: The longest wait a 429's Retry-After may ask for; a longer one is clamped to it.
RATE_LIMIT_MAX_WAIT_SEC = 60.0


def firecrawl_wrapper(fn: Callable[..., Any]) -> Any:
    """Wrap the FireCrawl functionality: retry a rate limit (429) and a server error (5xx), each a bounded number of times.

    A 429 is tried at most ``RATE_LIMIT_ATTEMPTS`` times, waiting what its
    Retry-After asks (at most ``RATE_LIMIT_MAX_WAIT_SEC``) or 5 seconds without
    one, then raised. A 5xx other than a 502 is retried at most five times, 5
    seconds apart, then raised. A 502 is raised at once: ``firecrawl_api._post``
    has already given it firecrawl-py's three tries, and retrying it here as
    well sent up to 18 requests per call (R331). The status is the failed
    answer's (``FirecrawlError.status_code``); any other error is raised at once.

    Args:
        fn (Callable[..., Any]): lambda function to be wrapped.

    """
    retry_count = 0
    max_retries = 5
    rate_limited = 0
    base_delay = 5

    while True:
        try:
            return fn()
        except FirecrawlError as e:
            msg = str(e)
            if e.status_code == 429:
                rate_limited += 1
                if rate_limited >= RATE_LIMIT_ATTEMPTS:
                    debug(f'Rate limit exceeded on {rate_limited} attempts, giving up')
                    raise
                delay = base_delay if e.retry_after is None else min(e.retry_after, RATE_LIMIT_MAX_WAIT_SEC)
                debug(
                    f'Rate limit exceeded (attempt {rate_limited} of {RATE_LIMIT_ATTEMPTS}), retrying after {delay} s'
                )
                time.sleep(delay)
                continue
            if e.status_code == 502:
                # One retry layer for a 502: the transport retry closest to the
                # request, which already made firecrawl-py's three attempts
                debug(f'Error `{msg}` encountered after the transport retry, not retried again')
                raise
            if 500 <= e.status_code <= 599:
                retry_count += 1
                if retry_count <= max_retries:
                    debug(f'Error `{msg}` encountered (attempt {retry_count} from {max_retries}), retrying after sleep')
                    time.sleep(base_delay)
                    continue
                debug(f'Error `{msg}` encountered, max retries ({max_retries}) exceeded')
                raise
            debug(f'Error of type {type(e)} caught while executing FireCrawl: {e}')
            raise
        except Exception as e:
            debug(f'Error of type {type(e)} caught while executing FireCrawl: {e}')
            raise
