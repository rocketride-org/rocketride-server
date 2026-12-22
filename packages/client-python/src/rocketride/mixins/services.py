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
Service Definitions for RocketRide Client.

This module provides methods to retrieve service (connector) definitions from
the RocketRide server. Service definitions include schemas, UI schemas, and
configuration metadata used for pipeline configuration and validation.

Usage:
    # Get all available service definitions
    services = await client.get_services()
    # services is a dict with 'services', 'icons' and 'version' keys from the engine

    # Get a specific service by name
    ocr_schema = await client.get_service('rocketride.ocr')
    print('OCR schema:', ocr_schema)
"""

from typing import Dict, Any, Optional

from .._json_numbers import refuse_nonfinite
from ..core import CommandException, DAPClient
from ..types.pipeline import AppPipeRef, PipelineConfig
from .execution import _app_argument, _refuse_beside_app
from ..types.service import SERVICES_RESPONSE, SERVICE_DEFINITION, VALIDATION_RESULT


class ServicesMixin(DAPClient):
    """
    Provides service definition retrieval for the RocketRide client.

    This mixin adds get_services() and get_service() to fetch connector
    definitions from the server via the DAP rrext_services command.
    get_services() returns lightweight summaries (display fields; each
    summary's 'icon' field is an id into the deduplicated 'icons' SVG
    table); get_service() returns one full definition with the
    configuration schema sections.

    This is automatically included when you use RocketRideClient.
    """

    def __init__(self, **kwargs):
        """Initialize services functionality."""
        super().__init__(**kwargs)

    async def get_services(self) -> SERVICES_RESPONSE:
        """
        Retrieve all service summaries from the server.

        Returns the server's cached catalog: a 'services' dict (logical
        type -> summary), an 'icons' table (icon id -> raw SVG text,
        deduplicated — each summary's 'icon' field is an id into it), and
        'version'. A summary also carries 'credentials' (the credential
        type the node runs on) or 'secrets' (the settings of its own config
        that hold a secret) when they apply. One node's full definition,
        configuration schema included, is served by get_service().

        Returns:
            Dict containing 'services', 'icons', and 'version'. Returns
            {} if the response has no body.

        Raises:
            RuntimeError: If the server returns an error.
        """
        return await self.call('rrext_services')

    async def get_service(self, service: str) -> SERVICE_DEFINITION:
        """
        Retrieve a specific service's FULL definition by name.

        The full definition extends the summary with the dynamic
        configuration sections (schema + UI schema per section) used by
        the configure panel.

        Args:
            service: Full name of the service (e.g. 'rocketride.ocr', 'rocketride.embedding_openai', 'rocketride.chat').

        Returns:
            The service definition dict.

        Raises:
            ValueError: If service is empty.
            RuntimeError: If the server returns an error — an unknown
                service name is an error, not an empty result.
        """
        if not service:
            raise ValueError('Service name is required')

        return await self.call('rrext_services', service=service)

    async def resolve_config(self, provider: str, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Resolve a component config the way the node will receive it.

        Runs the engine's own resolver on the node's schema: defaults applied,
        the selected branch flattened, so an author can see the effective
        config instead of inferring it.

        Args:
            provider: Component provider, e.g. 'rocketride.llm_openai'.
            config: The component's config block. Defaults to empty.

        Returns:
            ``{'provider', 'resolved', 'paths', 'params', 'paramKeys'}``:
            the resolved values by key, each key's stored path, the node's
            parameter descriptors and the keys that are per-call parameters.

        Raises:
            ValueError: If provider is empty.
            RuntimeError: If the service is unknown or the config does not fit
                its schema (the message names the key).
        """
        if not provider:
            raise ValueError('Provider name is required')

        # Default only an absent config: `or {}` would coerce a falsy non-object
        # such as [] and hide it from the engine's type check.
        return await self.call('rrext_resolve_config', provider=provider, config={} if config is None else config)

    async def validate(
        self,
        pipeline: Optional[PipelineConfig] = None,
        *,
        source: Optional[str] = None,
        app: Optional[AppPipeRef] = None,
        app_id: Optional[str] = None,
        structure_only: bool = False,
    ) -> VALIDATION_RESULT:
        """
        Validate a pipeline configuration.

        Sends the pipeline to the server, which checks required fields and
        component references, then checks the pipeline against the services
        it names: each provider is a service on the engine, each control
        entry sits on the node being called, and each input's lane is one
        its upstream node produces and its node takes. A node with no lanes,
        such as a tool, is not checked for the lanes it takes, and a ``"*"``
        in a node's lanes matches any lane.

        Source resolution follows the same logic as :meth:`use`:
        1. Explicit ``source`` parameter (if provided)
        2. ``source`` field inside the pipeline config
        3. Implied source: the single component whose config.mode is 'Source'

        An app's own pipe validates by reference too (``app`` in place of
        ``pipeline``, as on ``use()``): the server loads it from the app's
        version exactly as a run does, and checks its connections. A
        by-reference validate answers its diagnostics only (no ``pipeline``
        or ``component``): the pipe is the publisher's, not the caller's;
        its text is the app's own file (``pipe``), read from the app's source.

        Each node that needs a connection now is looked up as a start would:
        the name its config gives (``"connection": "<name>"``), found as the
        caller's own, else their home team's, else the organization's. The
        answer's ``credentials`` says, per node, whether it can run on that
        connection and, if not, why. Validation writes nothing.

        Args:
            pipeline: Pipeline configuration to validate (XOR with ``app``).
            source: Optional override for the source component ID.
            app: An app's own pipe, by reference: ``{'appId', 'pipe', 'version'}``.
            app_id: The app a ``pipeline`` is labelled for, ``developerId.slug``,
                exactly as on ``use()``; never beside ``app``.
            structure_only: When True, validate pipeline structure, wiring,
                config, and static credential declarations without failing on
                missing keyring connections.

        Returns:
            Validation result containing errors and warnings. Both keys
            are ALWAYS lists — a clean pipeline returns them empty, never
            absent. ``credentials`` (when any node needs a connection) says,
            per node, whether the connection it names serves it for the
            caller, and if not why (a ``CREDENTIAL_BINDING`` each: a keyring
            lookup, no secret opened).

        Raises:
            ValueError: Not exactly one of ``pipeline`` or ``app``, an
                ``app`` that lacks a member or comes with ``app_id``, or a
                pipeline holding NaN, inf or -inf (named by its path, before
                anything is sent).
            CommandException: If the server refuses the command (``code`` says why, when it
                sends one); a pipeline that fails validation returns, with its problems in
                ``errors``.

        Example:
            result = await client.validate(
                pipeline={'components': [...], 'project_id': '123'},
                source='webhook_1',
            )
        """
        if (pipeline is None) == (app is None):
            raise ValueError('Pass exactly one of pipeline or app')
        if app is not None:
            _refuse_beside_app(app_id=app_id)
        # json.dumps would send a non-finite setting as a NaN/Infinity literal the server accepts,
        # so it would validate: refused, by where it is, before the call (and outside the try below,
        # which would report it as a failed validation)
        if pipeline is not None:
            refuse_nonfinite(pipeline, subject='the pipeline')
        kwargs: Dict[str, Any] = {'app': _app_argument(app)} if app is not None else {'pipeline': pipeline}
        try:
            if source is not None:
                kwargs['source'] = source
            if app_id is not None:
                kwargs['appId'] = app_id
            if structure_only:
                kwargs['structureOnly'] = True

            result = await self.call('rrext_validate', **kwargs)
            # The server omits the keys entirely when a pipeline is clean —
            # normalize so 'errors'/'warnings' are ALWAYS lists and callers
            # never need absence guards on a passing validation
            result.setdefault('errors', [])
            result.setdefault('warnings', [])
            return result
        except CommandException as err:
            # Keep the server's code with the message
            raise CommandException({**err.dap_result, 'message': f'Pipeline validation failed: {err}'}) from err
        except Exception as err:
            raise RuntimeError(f'Pipeline validation failed: {err}') from err
