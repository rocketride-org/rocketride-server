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
    ocr_schema = await client.get_service('ocr')
    print('OCR schema:', ocr_schema)
"""

from typing import Dict, Any, Optional

from ..core import CommandException, DAPClient
from ..types.pipeline import AppPipeRef, PipelineConfig
from .execution import _app_argument
from ..types.service import CONVERT_RESULT, SERVICES_RESPONSE, SERVICE_DEFINITION, VALIDATION_RESULT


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

    async def get_services(self, *, definitions: bool = False) -> SERVICES_RESPONSE:
        """
        Retrieve all service summaries from the server.

        Returns the server's cached catalog: a 'services' dict (logical
        type -> summary), an 'icons' table (icon id -> raw SVG text,
        deduplicated — each summary's 'icon' field is an id into it), and
        'version'. The configuration schema is served by get_service()
        on demand.

        Args:
            definitions: When True, every entry is the FULL definition
                (configuration schema included) and there is no 'icons'
                table — the bulk form of get_service(), for callers that
                need every service's properties at once.

        Returns:
            Dict containing 'services', 'icons', and 'version'. Returns
            {} if the response has no body.

        Raises:
            RuntimeError: If the server returns an error.
        """
        if definitions:
            return await self.call('rrext_services', definitions=True)
        return await self.call('rrext_services')

    async def get_service(self, service: str) -> SERVICE_DEFINITION:
        """
        Retrieve a specific service's FULL definition by name.

        The full definition extends the summary with the dynamic
        configuration sections (schema + UI schema per section) used by
        the configure panel.

        Args:
            service: Logical name of the service (e.g. 'ocr', 'embed', 'chat').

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
            provider: Component provider, e.g. 'llm_openai'.
            config: The component's config block. Defaults to empty.

        Returns:
            ``{'provider', 'resolved', 'paths', 'params', 'paramKeys', 'envKeys'}``:
            the resolved values by key, each key's stored path, the node's
            parameter descriptors, the keys that are per-call parameters and
            the keys the caller's environment fills at run time.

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
        version exactly as a run does, and checks its connections, and
        records what its nodes need, under the app's agent key
        (``app:<appId>/<project_id>``). A by-reference validate answers its
        diagnostics only (no ``pipeline``, ``component`` or ``converted``):
        the pipe is the publisher's, not the caller's; its text is the app's
        own file (``pipe``), read from the app's source.

        Args:
            pipeline: Pipeline configuration to validate (XOR with ``app``).
            source: Optional override for the source component ID.
            app: An app's own pipe, by reference: ``{'appId', 'pipe', 'version'}``.

        Returns:
            Validation result containing errors and warnings. Both keys
            are ALWAYS lists — a clean pipeline returns them empty, never
            absent. ``credentials`` (when any node needs a credential) says,
            per node, whether one is bound for the caller, and if not why
            (a ``CREDENTIAL_BINDING`` each: a keyring lookup, no secret opened).

        Raises:
            ValueError: Not exactly one of ``pipeline`` or ``app``, or an
                ``app`` that lacks a member.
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
        kwargs: Dict[str, Any] = {'app': _app_argument(app)} if app is not None else {'pipeline': pipeline}
        try:
            if source is not None:
                kwargs['source'] = source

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

    async def convert(self, pipeline: PipelineConfig, name_hint: Optional[str] = None) -> CONVERT_RESULT:
        """
        Rewrite a pipeline from the old node-config format to the current one.

        A ``.pipe`` saved against the old ``profile``-based node configuration
        is converted by the server from each node's migration data; the
        server also converts on its own at validate, start and publish, so this
        call is for writing the converted text back to a file. Nothing is
        stored server-side.

        Args:
            pipeline: Pipeline configuration, flat or in the ``.pipe`` file envelope.
            name_hint: The name a nameless pipeline takes when the conversion
                fills it in: pass the file's name without its extension. Without
                one the server uses the ``project_id``, never a GUID.

        Returns:
            ``{'pipeline', 'warnings', 'errors', 'touched'}``: the pipeline to
            use (the input when ``touched`` is False), what changed per
            component, and the components that could not be converted (they
            keep their original config). ``warnings`` and ``errors`` are
            ALWAYS lists.

        Raises:
            CommandException: If the server refuses the command (``code`` says why, when it
                sends one). It is a ``RuntimeError``, as this call raised before.

        Example:
            result = await client.convert(pipeline, name_hint='docBrain')
            if result['touched'] and not result['errors']:
                save(result['pipeline'])
        """
        try:
            hint = {'nameHint': name_hint} if name_hint is not None else {}
            result = await self.call('rrext_convert', pipeline=pipeline, **hint)
            result.setdefault('warnings', [])
            result.setdefault('errors', [])
            result.setdefault('touched', False)
            return result
        except CommandException as err:
            # Keep the server's code with the message, as validate() does
            raise CommandException({**err.dap_result, 'message': f'Pipeline conversion failed: {err}'}) from err
        except Exception as err:
            raise RuntimeError(f'Pipeline conversion failed: {err}') from err
