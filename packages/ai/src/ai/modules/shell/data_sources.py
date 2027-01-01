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

"""
The page data sources: server data a public page binds by name.

A page's ``data`` entries (``contract.DATA_FORMS``) name them. Each entry binds
the template context key of its source name, whatever its argument, with a
documented, append-only shape (fields are only ever added):

    plans           [{id, name, price, currency, period, features[]}]: the
                    declaring app's public plans (``AccountBase.get_public_plans``)
    plans:<appId>   the same, for the named app
    app:<appId>     {name, description, url}: the named app

A named app is checked each time it is bound, the way anonymous store callers
see it: its public binding serves (enabled, approved, built), it requires no
permissions, and neither the binding nor the app's own manifest says
``public: false``. An app that fails the check binds nothing: ``plans`` is
empty and ``app`` is None. One part of the check does not apply to ``plans``:
required permissions. They say who may open an app; the prices of a publicly
listed app are on sale to everyone, so its plans bind while ``app`` stays None
(``_sells_publicly``).

Store text (names, descriptions) is text only. The one URL a source exposes,
``app.url``, is the app's subdomain URL; '' until subdomain routing ships
(plan section 4.5). The key is always present, so a template renders its
anchor only when the URL is (``{{#url}}...{{/url}}``).

``jsonld`` turns a bound context into the page's structured data:
SoftwareApplication for ``app``, a Product with an Offer for each plan whose
price is a plain decimal number and whose currency is an ISO 4217 code.

Freshness: ``invalidate(name)`` tells listeners (the render cache drops every
response bound to that source). The plan layer calls ``invalidate('plans')``
after a price change; a deployment change of an app some page names calls
``invalidate('app')`` (``public_pages.app_changed``), which also covers
``plans`` (a named app's plans depend on its visibility).
Those events are in-process, so bound responses also expire after
``TTL_SECONDS`` on pods that miss one, and are sent ``public`` with a
``max-age`` of what is left of that time, so no cache keeps them longer.

``public_apps`` keeps the anonymous app list the public probe answers with, for
``PUBLIC_APPS_SECONDS``. Every ``invalidate`` and every app deployment change
(``public_pages.app_changed``) drops it; a pod that misses the event answers
with the old list until the time is up, or until a version it names is refused.
"""

import asyncio
import copy
import re
from time import monotonic
from decimal import Decimal
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from rocketlib import warning

from ai.account.app_rows import public_artifact, public_sellers, public_winners, resolve_account

from .contract import Page

# How long a response bound to a source may be served from cache.
TTL_SECONDS = 300.0

# How long the anonymous app list is answered from memory.
PUBLIC_APPS_SECONDS = 60.0

# A list younger than this survives a refused version: the refusal can also mean "not subscribed", and
# requests anyone can repeat must not cost a registry walk each.
REFUSAL_SECONDS = 5.0

# (account layer, when the walk started, the walk), or None. The task is the
# value: callers that arrive while it runs wait for the same walk.
_public_apps: Optional[Tuple[Any, float, asyncio.Task]] = None

_listeners: List[Callable[[str], None]] = []

# What an Offer carries: a price schema.org consumers read as a number (ASCII
# digits, optional decimals) and an ISO 4217 currency code.
_PRICE = re.compile(r'[0-9]+(?:\.[0-9]+)?')
_CURRENCY = re.compile(r'[A-Z]{3}')


def source_name(entry: str) -> str:
    """The source a ``data`` entry binds: ``plans:x`` binds ``plans``.

    Args:
        entry: A page's ``data`` entry, ``name`` or ``name:app_id``.

    Returns:
        The source name, before the first colon.
    """
    return entry.partition(':')[0]


def on_invalidate(callback: Callable[[str], None]) -> None:
    """Register ``callback(source_name)``, run when a source's data changes.

    Args:
        callback: Called with the changed source's name. A raising callback is
            logged and does not stop the others.
    """
    _listeners.append(callback)


def invalidate(name: str) -> None:
    """Announce that a source's data changed; ``app`` also announces ``plans``.

    Args:
        name: The changed source, ``plans`` or ``app``.
    """
    # The app list carries prices, so either source changes it.
    drop_public_apps()
    names = [name]
    if name == 'app':
        # A named app's plans show only while the app is visible.
        names = ['app', 'plans']
    for changed in names:
        for callback in list(_listeners):
            try:
                callback(changed)
            except Exception as exc:
                # The render cache's listener is what drops a now-private app's data.
                warning(f'[public_pages] data-source listener failed on {changed!r}: {exc}')


def drop_public_apps() -> None:
    """Forget the anonymous app list: the next ``public_apps`` reads it again.

    A walk still running answers the callers already waiting for it and is not kept.
    """
    global _public_apps
    _public_apps = None


def drop_public_apps_naming(app_id: str, version: int) -> None:
    """Forget the held list if it names a version just refused: another process may have moved the app on."""
    held = _public_apps[2] if _public_apps else None
    if (
        held is None
        or monotonic() - _public_apps[1] < REFUSAL_SECONDS
        or not held.done()
        or held.cancelled()
        or held.exception()
    ):
        return
    if any(entry.get('id') == app_id and entry.get('registryVersion') == version for entry in held.result()):
        drop_public_apps()


def _forget_unusable(task: asyncio.Task) -> None:
    """Drop a finished walk that failed or found nothing (a registry that did not answer reads as an empty list)."""
    if (task.cancelled() or task.exception() or not task.result()) and _public_apps and _public_apps[2] is task:
        drop_public_apps()


async def public_apps(acct: Any) -> List[Dict[str, Any]]:
    """The apps anyone may see (``AccountBase.get_public_apps``), from memory for ``PUBLIC_APPS_SECONDS``.

    Only the anonymous answer is kept: a signed-in caller's apps never pass through here.

    Args:
        acct: The account layer.

    Returns:
        The app entries, the caller's own copy.

    Raises:
        Exception: the account layer could not list them (nothing is kept).
    """
    global _public_apps
    held = _public_apps
    loop = asyncio.get_running_loop()
    if (
        held is None
        or held[0] is not acct
        or held[2].get_loop() is not loop
        or monotonic() - held[1] >= PUBLIC_APPS_SECONDS
    ):
        held = _public_apps = (acct, monotonic(), loop.create_task(acct.get_public_apps()))
        held[2].add_done_callback(_forget_unusable)
    # Shielded: one caller hanging up must not end the walk the others wait for.
    return copy.deepcopy(await asyncio.shield(held[2]))


def _https(url: str) -> str:
    """``url`` when it is ``https://``, else ''."""
    if url.startswith('https://'):
        return url
    return ''


async def app(app_id: str, acct: Any = None) -> Optional[Dict[str, str]]:
    """``{name, description}`` of an app anonymous store callers may see, else None.

    The store walk's rules (``app_deploy.resolve_app_pins``) for one app on
    the public rung, through the same helpers as the page map: the winning
    serving binding (``app_rows.public_winners``) and its visibility
    (``app_rows.public_artifact``).

    Args:
        app_id: The app to look up.
        acct: The account layer (the singleton when None).

    Returns:
        ``{name, description}`` when the app is visible, else None.

    Raises:
        Exception: the bindings or the winning artifact could not be read, or
            the winning row is malformed (the caller serves the page without
            its data).
    """
    acct = resolve_account(acct)
    org, winners = await public_winners(acct)
    row = winners.get(app_id)
    if row is None:
        return None
    snapshot = row.get('snapshot') or {}
    artifact = await public_artifact(acct, org, app_id, row)
    if artifact is None:
        return None
    return {
        'name': str(snapshot.get('name') or artifact.get('name') or app_id),
        'description': str(snapshot.get('description') or ''),
    }


async def _sells_publicly(app_id: str, acct: Any) -> bool:
    """Whether ``app_id``'s plans may be shown although the app itself is not visible.

    True for an app hidden only by its required permissions: its winning
    public binding serves (``app_rows.public_sellers``: enabled, approved,
    built) and passes the same visibility check as a visible app's
    (``app_rows.public_artifact``: neither the binding nor the manifest says
    ``public: false``). Permissions say who may open an app, not whether its
    prices are public: a publicly listed app's prices are on sale. ``app``
    still returns None for it.

    Args:
        app_id: The app to look up.
        acct: The account layer.

    Returns:
        True when the app's plans may be bound.

    Raises:
        Exception: the bindings or the winning artifact could not be read, or
            the winning row is malformed.
    """
    org, winners = await public_sellers(acct)
    row = winners.get(app_id)
    return row is not None and await public_artifact(acct, org, app_id, row) is not None


async def _sells_or_not(app_id: str, acct: Any) -> bool:
    """``_sells_publicly``, with a failed read answered False.

    Showing a hidden app's prices is extra: a page that names one binds no
    plans for it when the lookup fails, and keeps the rest of its data. (A
    failed read of a visible app still fails the bind, as before.)

    Args:
        app_id: The app to look up.
        acct: The account layer.

    Returns:
        True when the app's plans may be bound; False when they may not or the lookup failed.
    """
    try:
        return await _sells_publicly(app_id, acct)
    except Exception as exc:
        warning(f'[public_pages] the plans of {app_id!r} are left out: its public listing could not be read: {exc}')
        return False


def _price(value: Any) -> Optional[str]:
    """A plan price as text: a string as given, an int, or a finite Decimal in plain notation.

    Floats are refused: binary rounding (``0.1 + 0.2``) would publish
    ``0.30000000000000004``.

    Args:
        value: The raw ``price`` field.

    Returns:
        The price text, or None when the value is not a usable price.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, Decimal) and value.is_finite():
        return format(value, 'f')
    return None


def _plan(raw: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """One plan in the documented shape, or None when it has no name or usable price.

    Args:
        raw: A plan as the account layer returned it.

    Returns:
        The normalized plan, or None.
    """
    name = raw.get('name')
    price = _price(raw.get('price'))
    if not isinstance(name, str) or not name or price is None:
        return None
    currency = str(raw.get('currency') or '')
    # Only ASCII is upper-cased ('u\u017fd'.upper() is 'USD').
    if currency.isascii():
        currency = currency.upper()
    features = raw.get('features')
    if not isinstance(features, list):
        features = []
    return {
        'id': str(raw.get('id') or ''),
        'name': name,
        'price': price,
        'currency': currency,
        'period': str(raw.get('period') or ''),
        'features': [str(f) for f in features if isinstance(f, (str, int, float)) and not isinstance(f, bool)],
    }


async def plans(app_id: str, acct: Any = None) -> List[Dict[str, Any]]:
    """An app's public plans in the documented shape (``AccountBase.get_public_plans``; [] on OSS).

    Args:
        app_id: The app whose plans to list.
        acct: The account layer (the singleton when None).

    Returns:
        The usable plans; entries without a name or usable price are dropped.

    Raises:
        Exception: the account layer could not list them.
    """
    raw = await resolve_account(acct).get_public_plans(app_id)
    out: List[Dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, Mapping):
            continue
        plan = _plan(item)
        if plan is not None:
            out.append(plan)
    return out


async def bind(page: Page, acct: Any = None) -> Dict[str, Any]:
    """The template and JSON-LD context of one page: ``{source name: value}``.

    ``app.url`` is the app's subdomain URL; '' until subdomain routing ships
    (plan section 4.5). ``jsonld`` takes the page's canonical URL on its own.

    Args:
        page: The page whose ``data`` entries to bind.
        acct: The account layer (the singleton when None).

    Returns:
        ``{source name: value}`` for each source the page names.

    Raises:
        Exception: a source could not be read (the caller serves the page
            without its data).
    """
    acct = resolve_account(acct)
    named: Dict[str, Optional[Dict[str, str]]] = {}

    async def visible(app_id: str) -> Optional[Dict[str, str]]:
        # plans:x and app:x on one page read x's bindings and artifact once.
        if app_id not in named:
            named[app_id] = await app(app_id, acct)
        return named[app_id]

    context: Dict[str, Any] = {}
    for entry in page.data:
        name, _, app_id = entry.partition(':')
        if name == 'plans':
            context['plans'] = []
            if not app_id:
                context['plans'] = await plans(page.app_id, acct)
            elif await visible(app_id) is not None or await _sells_or_not(app_id, acct):
                context['plans'] = await plans(app_id, acct)
        elif name == 'app':
            context['app'] = None
            item = await visible(app_id)
            if item is not None:
                context['app'] = {**item, 'url': ''}
    return context


def _product(plan: Mapping[str, Any], url: str) -> Dict[str, Any]:
    offer: Dict[str, Any] = {'@type': 'Offer', 'price': plan['price'], 'priceCurrency': plan['currency']}
    if url:
        offer['url'] = url
    if plan['period']:
        offer['priceSpecification'] = {
            '@type': 'UnitPriceSpecification',
            'price': plan['price'],
            'priceCurrency': plan['currency'],
            'unitText': plan['period'],
        }
    product: Dict[str, Any] = {'@type': 'Product', 'name': plan['name'], 'offers': offer}
    if plan['features']:
        product['description'] = '; '.join(plan['features'])
    return product


def jsonld(context: Mapping[str, Any], url: str) -> List[Dict[str, Any]]:
    """JSON-LD objects for a bound context; ``url`` (the page's canonical URL) is used only when ``https://``.

    Args:
        context: The result of ``bind``.
        url: The page's canonical URL.

    Returns:
        A ``SoftwareApplication`` for a bound app, and a ``Product`` for each
        plan whose price and currency are valid Offer values.
    """
    url = _https(url)
    out: List[Dict[str, Any]] = []
    item = context.get('app')
    if item:
        software: Dict[str, Any] = {
            '@context': 'https://schema.org',
            '@type': 'SoftwareApplication',
            'name': item['name'],
        }
        if item.get('description'):
            software['description'] = item['description']
        if url:
            software['url'] = url
        out.append(software)
    for plan in context.get('plans') or []:
        if _PRICE.fullmatch(plan['price']) and _CURRENCY.fullmatch(plan['currency']):
            out.append({'@context': 'https://schema.org', **_product(plan, url)})
    return out
