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
Pipeline Configuration Types for RocketRide Data Processing.

This module defines types for constructing and configuring RocketRide data processing pipelines.
Pipelines are composed of connected components that process data through transformation,
analysis, routing, and AI operations. Understanding these types is essential for building
custom data processing workflows.

Types Defined:
    PipelineComponent: Individual processing unit within a pipeline
    PipelineInputConnection: Data flow connection between components
    PipelineConfig: Complete pipeline configuration with components and execution parameters
    SUBMIT_RESULT: What submit() returns: the pipe close body plus the resolution stamps

Pipeline Architecture:
    Pipelines consist of components connected in a directed graph where data flows
    from input connections through processing components to output destinations.
    Each component:
    - Has a unique ID within the pipeline
    - Specifies a provider: the node's full name (rocketride.webhook, rocketride.llm_openai, etc.)
    - Contains provider-specific configuration
    - Declares input connections from other components
    - Processes data and passes results to connected components

Data Flow Model:
    Components receive input on named "lanes" and send output to downstream components.
    The PipelineInputConnection type defines these connections:
    - 'from': Source component ID that provides data
    - 'lane': Named output lane from the source component

    Example flow:
    webhook (source) --> [lane: 'questions'] --> llm_openai --> [lane: 'answers'] --> response_answers

Usage:
    from rocketride.types import PipelineComponent, PipelineConfig

    # Define a pipeline configuration
    config: PipelineConfig = {
        'schema': 2,
        'project_id': 'my-project',
        'source': 'webhook_input',
        'components': [
            {
                'id': 'webhook_input',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'}
            },
            {
                'id': 'ai_processor',
                'provider': 'rocketride.llm_openai',
                'config': {'model': 'gpt-4o'},
                'input': [{'from': 'webhook_input', 'lane': 'questions'}]
            },
            {
                'id': 'output',
                'provider': 'rocketride.response_answers',
                'config': {'laneName': 'answers'},
                'input': [{'from': 'ai_processor', 'lane': 'answers'}]
            }
        ]
    }

    # Use the pipeline
    token = await client.use(pipeline=config)
"""

from typing import Any, Dict, List, Literal, Optional
from typing_extensions import TypedDict

from .credentials import NodeConnection

# Create TypedDict dynamically to avoid keyword conflict
PipelineInputConnection = TypedDict(
    'PipelineInputConnection',
    {
        'lane': str,  # REQUIRED
        'from': str,  # REQUIRED
    },
)


class BillingPlan(TypedDict, total=False):
    """
    One billing plan of a store listing's ``billing.plans`` — the
    Stripe-shaped pricing proposal that rides every deploy and goes live on
    store approval. Apps carry it in ``appManifest.billing``, pipelines in
    the ``store.billing`` block.
    """

    nickname: str  # Plan display name ("Starter", "Pro")
    amountCents: int | float  # Price in cents, as declared (the TypeScript `number`); whole cents in practice
    currency: str  # ISO currency code
    interval: str  # Billing interval ("month", "year", "one_time")
    metadata: dict[str, Any]  # Opaque plan metadata, preserved verbatim


class PipeStoreBilling(TypedDict):
    """The ``billing`` entry of a store block."""

    plans: list[BillingPlan]


class PipeStoreBlock(TypedDict, total=False):
    """
    The ``store`` block of a ``.pipe``: the pipeline's store listing. A
    pipeline carries one when it is deployed: the packer and the deploy door
    add the default block to a pipe that has none (a version stored by an
    earlier release can lack it). Mirrors an app's ``appManifest``
    listing fields; ``project_id``, ``name``, ``description`` and ``source``
    stay at the pipe's root and are never duplicated here. The engine never
    sees the block.
    """

    version: str  # The pipeline's own version (major.minor.patch), as an app's package version
    tagline: str  # One-line tagline for the store card
    categories: list[str]  # Store categories
    tags: list[str]  # Free tags
    icon: str  # Icon path, relative to the pipe file's directory
    readme: str  # README path (the store page), relative to the pipe file's directory
    links: dict[str, str]  # Links the listing shows, label -> URL
    mode: Literal['free', 'subscription', 'paywall']  # Monetization mode
    billing: PipeStoreBilling  # Pricing plans


PipelineControlConnection = TypedDict(
    'PipelineControlConnection',
    {
        'classType': str,  # REQUIRED - Class type of the invoke channel (e.g., 'llm', 'tool', 'memory')
        'from': str,  # REQUIRED - Source component ID providing the invocation
    },
)


class PipelineComponent(TypedDict, total=False):
    """
    Pipeline component that processes data.

    Note: id, provider, and config are required fields.
    """

    id: str  # Unique identifier for this component within the pipeline - REQUIRED
    provider: str  # The node's full name (e.g., 'rocketride.webhook', 'rocketride.llm_openai') - REQUIRED
    config: dict[str, Any]  # Component-specific configuration parameters - REQUIRED
    name: str  # Human-readable component name
    description: str  # Component description for documentation
    ui: dict[str, Any]  # UI-specific configuration for visual editors
    input: list[PipelineInputConnection]  # Input connections from other components
    control: list[PipelineControlConnection]  # Invoke (control-flow) connections from other components


#: The pipeline format marker every pipeline document carries in its root ``schema`` field; 2 is the current format.
PIPELINE_FORMAT_SCHEMA = 2


class PipelineConfig(TypedDict, total=False):
    """
    Pipeline configuration for RocketRide data processing workflows.

    Defines a complete pipeline with components, data flow connections,
    and execution parameters. Pipelines process data through a series
    of connected components that transform, analyze, or route information.
    """

    description: str  # Pipeline description
    schema: int  # The pipeline format marker: PIPELINE_FORMAT_SCHEMA (2) for the current format
    version: int  # Pipeline version number
    components: list[PipelineComponent]  # Array of pipeline components - REQUIRED
    source: Optional[str]  # ID of the component that serves as the pipeline entry point
    project_id: str  # Project identifier for organization and permissions
    store: PipeStoreBlock  # The store listing; a pipe deployed without one gets the default block
    parameters: dict[str, str]  # Per-call params: public name -> 'nodeId.configKey'
    # The storage roots beyond its run's anchor this pipeline's nodes reach
    # through self.files ('@Development/kb', '=team/<tid>/kb', '@org/shared');
    # resolved through the run's owner when it starts (a root the owner
    # cannot reach refuses the start); refused on a @public publish
    roots: list[str]
    viewport: dict[str, Any]  # UI viewport settings for visual editors
    docRevision: int  # Editor document revision counter for change tracking
    isLocked: bool  # Whether the canvas is locked from editing
    snapToGrid: bool  # Whether node snapping to grid is enabled
    snapGridSize: list[int]  # Grid size for snapping [x, y]
    editorMode: str  # Active editor mode (e.g. 'design', 'status', 'flow')


#: How much of a request's flow the engine records and sends as FLOW events,
#: from nothing to every node's input and output: ``use()`` and ``submit()``
#: take it, and so does a DataPipe for its own transaction.
PipelineTraceLevel = Literal['none', 'metadata', 'summary', 'full']


class AppPipeRef(TypedDict):
    """
    An app's OWN pipe, named by reference: ``use(app=...)``, ``submit(app=...)`` and ``validate(app=...)`` take it in place of a pipeline.

    The server loads the pipe itself, from a version of the app it serves
    the caller, and runs it only when it is one of the ``.pipe`` files that
    version shipped, unchanged since deploy. The run is then verifiably the
    app's, and a body-sent run never shares its control. Each of its nodes
    uses the connection its config names, found as the caller's own, else
    their home team's, else the organization's. A version deployed before apps recorded their pipes is
    refused until it is redeployed. All three members are required (a
    TypeScript app on the shell loaded from a deployed version has its
    client fill ``appId`` and ``version``, and a dev preview, which has no
    version, passes it; a Python client has no app to take them from).
    ``version`` is a deployed version: the server serves only those and
    holds no dev state.
    """

    appId: str  # The app's registry name, developerId.slug
    pipe: str  # The pipe's path inside the app's deployed source ('pipelines/summarize.pipe')
    version: int  # The registry version of the app the caller is served


class SUBMIT_RESULT(TypedDict, total=False):
    """
    What ``submit()`` returns: the pipe ``close`` body plus the stamps.

    The close body's own fields (``result_types``, ``objects`` ...) ride
    beside these. Stamps:
    """

    token: str  # The control id that answered: opaque, transient, valid for the life of the control; never persist it
    address: str  # The address that answered: developerId.pipelineId.source (the stable identity, beside the id)
    resolved: Literal['@me', '@team', '@org', '@public']  # The rung that answered: a pipeline you sent answers on '@me'
    team: str  # On '@team': the answering team
    version: int  # The artifact version that answered (absent when no publication answered: a pipeline you sent)
    engineKey: str  # The engine the request ran on (its shape key; owner-qualified only for an engine of its own)
    # 'none': a run of yours that already served the pipe answered (as it was, or restarted in
    # place with the pipeline you sent); 'started': this call started one
    converged: Literal['none', 'started']
    # Arguments the server did not apply: the server-controlled ones a name call passed
    # (ttl, appId), the threads and args of a run on a shared engine, pipeline
    # when a run of yours answered without the pipeline you sent (a use_existing attach, or
    # your Play run of that pipe), and env on any start that carried one
    ignored: List[str]
    appId: str  # The app the spec run was started for (absent for a name call and a spec run for no app)
    # The connection each node of the run uses, by node id: the one its config names, found for the
    # caller (on a run of the caller's own)
    credentials: Dict[str, NodeConnection]
