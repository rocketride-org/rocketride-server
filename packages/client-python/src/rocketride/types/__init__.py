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
Type Definitions for RocketRide Client.

This module provides TypedDict classes, type aliases, and constants for type-safe
interactions with the RocketRide client. These definitions improve code completion,
enable static type checking, and document expected data structures.

Categories:
    Client Types: Configuration and callback types for client initialization
    Pipeline Types: Configuration structures for pipeline execution
    Task Types: Status, state, and flow definitions for task management
    Data Types: Structures for data operations and file uploads
    Event Types: Event type constants and callback signatures

These types are compatible with Python's type hinting system and tools like mypy,
providing compile-time verification and better IDE support.

Usage:
    from rocketride.types import (
        RocketRideClientConfig,
        PipelineConfig,
        TASK_STATUS,
        EventCallback
    )

    # Type-safe client configuration
    config: RocketRideClientConfig = {
        'auth': 'your_api_key',
        'uri': 'wss://server.example.com',
        'on_event': my_event_handler
    }

    # Type hints for better IDE support
    def handle_status(status: TASK_STATUS) -> None:
        print(f"Pipeline state: {status['state']}")
"""

# Client-level types: configuration dict, identity types returned by connect(),
# low-level DAP message structures, and all callback type aliases.
from .client import (
    RocketRideClientConfig,
    ConnectCallback,
    ConnectErrorCallback,
    DisconnectCallback,
    EventCallback,
    ConnectionInfo,
    TraceInfo,
    DAPMessage,
    TransportCallbacks,
    TeamInfo,
    OrgInfo,
    ConnectResult,
    ServerInfoResult,
    AppManifestEntry,
    ConnectionUse,
    PublicationUses,
    UnavailableReason,
    UnavailableUse,
    DesktopGroupApp,
    DesktopGroup,
    DesktopLayout,
    DesktopLayoutUpdate,
)

# Pipeline types: the structures that describe a pipeline's topology — its
# components and the connections wired between them.
from .pipeline import (
    AppPipeRef,
    BillingPlan,
    PipeStoreBilling,
    PipeStoreBlock,
    PipelineInputConnection,
    PipelineControlConnection,
    PipelineComponent,
    PipelineConfig,
    PIPELINE_FORMAT_SCHEMA,
    PipelineTraceLevel,
    SUBMIT_RESULT,
)

# Task types: runtime status, state machine values, execution flow flags,
# token references, and per-component performance metrics.
from .task import (
    TASK_STATUS,
    TASK_STATE,
    TASK_STATUS_COMPONENT_STAT,
    TASK_STATUS_SLOWEST_DOC,
    TASK_STATUS_FLOW,
    TASK_TOKENS,
    TASK_METRICS,
)

# Event types: constants and payload shapes for the real-time event stream
# that reports pipeline lifecycle changes back to the client.
from .events import (
    EVENT_TYPE,
    TASK_EVENT,
    TASK_EVENT_FLOW,
    TASK_EVENT_RUNNING,
    TASK_EVENT_BEGIN,
    TASK_EVENT_END,
    TASK_EVENT_RESTART,
)

# Dashboard types: structures used by the monitoring/overview dashboard to
# describe connections, running tasks, and aggregated server state.
from .dashboard import (
    DASHBOARD_OVERVIEW,
    DASHBOARD_MONITOR,
    DASHBOARD_CONNECTION,
    DASHBOARD_TASK,
    DASHBOARD_RESPONSE,
    LIST_SORT_SPEC,
    LIST_PAGE_REQUEST,
    LIST_CONNECTIONS_RESPONSE,
    LIST_TASKS_RESPONSE,
    DASHBOARD_EVENT,
    DASHBOARD_EVENT_CONNECTION_ADDED,
    DASHBOARD_EVENT_CONNECTION_REMOVED,
    DASHBOARD_EVENT_TASK_STARTED,
    DASHBOARD_EVENT_TASK_STOPPED,
    DASHBOARD_EVENT_TASK_REMOVED,
    DASHBOARD_EVENT_TASK_ERROR,
    DASHBOARD_EVENT_AUTH_FAILED,
    DASHBOARD_EVENT_MONITOR_CHANGED,
    DASHBOARD_EVENT_ENGINE_MAP,
    DASHBOARD_EVENT_ENGINE_MAP_UPDATE,
    DASHBOARD_ENGINE_MAP_EVENT,
    ENGINE_MAP_CONTROL,
    ENGINE_MAP_ENGINE,
    ENGINE_MAP_GLOBAL_SET,
    ENGINE_MAP_OPEN_PIPE,
    ENGINE_MAP_DRAIN,
    ENGINE_MAP_STATS,
    ENGINE_MAP_NODE,
    ENGINE_MAP_REMOVED,
)

# Data types: result shapes for pipeline data submissions and file uploads.
from .data import (
    PIPELINE_RESULT,
    UPLOAD_RESULT,
)

# Account types: user profile, API keys, organisation, teams, and members.
from .account import (
    AccountProfile,
    AccountOrganization,
    AccountOrgTeam,
    ApiKeyRecord,
    OrgDetail,
    DeleteOrgPrecheck,
    MemberRecord,
    TeamRecord,
    TeamDetail,
    TeamMemberRecord,
    ProfileUpdate,
    CreateKeyParams,
    CreateKeyResult,
    InviteMemberParams,
    InvitedMember,
    TeamAssignment,
    TeamMemberParams,
    SetDesktopResult,
    AppRequestRecord,
    InboxApp,
    InboxTeam,
    InboxLine,
    InboxReply,
)

# Credential types: the keyring's connections a node names, and the one each node of a run uses (no secret in any).
from .credentials import (
    ConnectionsContext,
    ConnectionsTeam,
    CredentialRecord,
    CredentialScope,
    CredentialScopeChoice,
    CredentialScopeRange,
    CredentialScopes,
    CredentialStatus,
    CredentialSummary,
    CredentialTargetResult,
    CredentialTestResult,
    CredentialTypeInfo,
    CredentialTypeScope,
    NodeConnection,
    ScopeShortfall,
)

# Consent types: a run's question before an outside agent or a node that is not a platform node uses a connection.
from .consent import (
    ConsentAnswerResult,
    ConsentListing,
    ConsentOwner,
    ConsentQuestion,
    ConsentReason,
    ConsentRecord,
    ConsentRecordSubject,
    ConsentRefused,
    ConsentRequested,
    ConsentRequestResult,
    ConsentRevokeResult,
    ConsentScope,
    ConsentSubject,
    ConsentSubjectKind,
    ConsentUse,
    ConsentUseAnswer,
)

# Deploy types: teams-as-environments deployment records.
from .deploy import (
    DeployActor,
    DeployArtifact,
    DeployDeleteResult,
    DeployFailure,
    DeployFailureData,
    DeployFailuresResult,
    DeployHistoryEntry,
    DeployHistoryResult,
    DeployListResult,
    Deployment,
    DeploymentSchedule,
    DeployVersionsResult,
    NodeBox,
    PublishResult,
    SchedulePreview,
)

# Run-log types: the per-task event continuum (chapters, reads, deletes).
from .log import (
    LogRunKind,
    LogChapter,
    LogActivitySpan,
    LogChaptersResult,
    LogStreamEntry,
    LogStreamsResult,
    LogEvent,
    LogReadResult,
    LogSegmentResult,
    LogDeleteResult,
    LogTraceSummary,
    LogTracesResult,
    LogTraceDetail,
    LogPlayItem,
    LogSnapshot,
    LogShowItem,
)

# Billing types: subscriptions, Stripe plans, compute credits, promo codes.
from .billing import (
    AppPrice,
    BillingDetail,
    PlanAction,
    StripePlan,
    CreditBalance,
    CreditPack,
    LedgerTransaction,
    PromoRedemption,
    PromoValidation,
    PublicationUsage,
    TransactionsResult,
    UsageRollup,
    BillingHistoryItem,
    BillingHistoryPage,
    CatalogCost,
    EarningsResult,
    EarningsRow,
    EarningsTotals,
    Payout,
    PublicationShares,
    SubscribeResult,
    TokenLot,
    UsageDayResult,
    UsageDaysResult,
    UsageDayTotal,
    UsageGroupBy,
    UsageRow,
    UsageTotal,
)

# Service types: shapes for service discovery responses, slot/lane descriptors,
# capability flags, and validation results.
from .service import (
    SERVICE_SECTION,
    SERVICE_INVOKE_SLOT,
    SERVICE_INPUT_LANE,
    SERVICE_CREDENTIALS,
    SERVICE_CREDENTIALS_SCOPE,
    SERVICE_SECRET_FIELD,
    SERVICE_SUMMARY,
    SERVICE_PROPERTY,
    SERVICE_DEFINITION,
    SERVICES_RESPONSE,
    VALIDATION_ERROR,
    VALIDATION_RESULT,
    CREDENTIAL_BINDING,
    CREDENTIAL_BINDING_REASON,
    CREDENTIAL_CONNECTION,
    PROTOCOL_CAPS,
)

# App pre-deploy verification report — the shapes client.deploy.verify_app
# returns, exported so callers never annotate against a private module.
from .deploy import AppVerifyCheck, AppVerifyReport

__all__ = [
    # Client types
    'RocketRideClientConfig',
    'ConnectCallback',
    'ConnectErrorCallback',
    'DisconnectCallback',
    'EventCallback',
    'ConnectionInfo',
    'TraceInfo',
    'DAPMessage',
    'TransportCallbacks',
    'TeamInfo',
    'OrgInfo',
    'ConnectResult',
    'ServerInfoResult',
    'AppManifestEntry',
    'ConnectionUse',
    'PublicationUses',
    'UnavailableReason',
    'UnavailableUse',
    'DesktopGroupApp',
    'DesktopGroup',
    'DesktopLayout',
    'DesktopLayoutUpdate',
    # Pipeline types
    'AppPipeRef',
    'BillingPlan',
    'PipeStoreBilling',
    'PipeStoreBlock',
    'PipelineInputConnection',
    'PipelineControlConnection',
    'PipelineComponent',
    'PipelineConfig',
    'PIPELINE_FORMAT_SCHEMA',
    'PipelineTraceLevel',
    'SUBMIT_RESULT',
    # Task types
    'TASK_STATUS_COMPONENT_STAT',
    'TASK_STATUS_SLOWEST_DOC',
    'TASK_STATUS',
    'TASK_STATE',
    'TASK_STATUS_FLOW',
    'TASK_TOKENS',
    'TASK_METRICS',
    # Event types
    'EVENT_TYPE',
    'TASK_EVENT',
    'TASK_EVENT_FLOW',
    'TASK_EVENT_RUNNING',
    'TASK_EVENT_BEGIN',
    'TASK_EVENT_END',
    'TASK_EVENT_RESTART',
    # Dashboard types
    'DASHBOARD_OVERVIEW',
    'DASHBOARD_MONITOR',
    'DASHBOARD_CONNECTION',
    'DASHBOARD_TASK',
    'DASHBOARD_RESPONSE',
    'LIST_SORT_SPEC',
    'LIST_PAGE_REQUEST',
    'LIST_CONNECTIONS_RESPONSE',
    'LIST_TASKS_RESPONSE',
    'DASHBOARD_EVENT',
    'DASHBOARD_EVENT_CONNECTION_ADDED',
    'DASHBOARD_EVENT_CONNECTION_REMOVED',
    'DASHBOARD_EVENT_TASK_STARTED',
    'DASHBOARD_EVENT_TASK_STOPPED',
    'DASHBOARD_EVENT_TASK_REMOVED',
    'DASHBOARD_EVENT_TASK_ERROR',
    'DASHBOARD_EVENT_AUTH_FAILED',
    'DASHBOARD_EVENT_MONITOR_CHANGED',
    'DASHBOARD_EVENT_ENGINE_MAP',
    'DASHBOARD_EVENT_ENGINE_MAP_UPDATE',
    'DASHBOARD_ENGINE_MAP_EVENT',
    'ENGINE_MAP_CONTROL',
    'ENGINE_MAP_ENGINE',
    'ENGINE_MAP_GLOBAL_SET',
    'ENGINE_MAP_OPEN_PIPE',
    'ENGINE_MAP_DRAIN',
    'ENGINE_MAP_STATS',
    'ENGINE_MAP_NODE',
    'ENGINE_MAP_REMOVED',
    # Data types
    'PIPELINE_RESULT',
    'UPLOAD_RESULT',
    # Service types
    'SERVICE_SECTION',
    'SERVICE_INVOKE_SLOT',
    'SERVICE_INPUT_LANE',
    'SERVICE_CREDENTIALS',
    'SERVICE_CREDENTIALS_SCOPE',
    'SERVICE_SECRET_FIELD',
    'SERVICE_SUMMARY',
    'SERVICE_PROPERTY',
    'SERVICE_DEFINITION',
    'SERVICES_RESPONSE',
    'VALIDATION_ERROR',
    'VALIDATION_RESULT',
    'CREDENTIAL_BINDING',
    'CREDENTIAL_BINDING_REASON',
    'CREDENTIAL_CONNECTION',
    'PROTOCOL_CAPS',
    # Account types
    'AccountProfile',
    'AccountOrganization',
    'AccountOrgTeam',
    'ApiKeyRecord',
    'OrgDetail',
    'DeleteOrgPrecheck',
    'MemberRecord',
    'TeamRecord',
    'TeamDetail',
    'TeamMemberRecord',
    'ProfileUpdate',
    'CreateKeyParams',
    'CreateKeyResult',
    'InviteMemberParams',
    'InvitedMember',
    'TeamAssignment',
    'TeamMemberParams',
    'SetDesktopResult',
    'AppRequestRecord',
    'InboxApp',
    'InboxTeam',
    'InboxLine',
    'InboxReply',
    # Credential types
    'ConnectionsContext',
    'ConnectionsTeam',
    'CredentialRecord',
    'CredentialScope',
    'CredentialScopeChoice',
    'CredentialScopeRange',
    'CredentialScopes',
    'CredentialStatus',
    'CredentialSummary',
    'CredentialTargetResult',
    'CredentialTestResult',
    'CredentialTypeInfo',
    'CredentialTypeScope',
    'NodeConnection',
    'ScopeShortfall',
    # Consent types
    'ConsentAnswerResult',
    'ConsentListing',
    'ConsentOwner',
    'ConsentQuestion',
    'ConsentReason',
    'ConsentRecord',
    'ConsentRecordSubject',
    'ConsentRefused',
    'ConsentRequested',
    'ConsentRequestResult',
    'ConsentRevokeResult',
    'ConsentScope',
    'ConsentSubject',
    'ConsentSubjectKind',
    'ConsentUse',
    'ConsentUseAnswer',
    # Deploy types
    'AppVerifyCheck',
    'AppVerifyReport',
    'DeployActor',
    'DeployArtifact',
    'DeployDeleteResult',
    'DeployFailure',
    'DeployFailureData',
    'DeployFailuresResult',
    'DeployHistoryEntry',
    'DeployHistoryResult',
    'DeployListResult',
    'Deployment',
    'DeploymentSchedule',
    'DeployVersionsResult',
    'NodeBox',
    'PublishResult',
    'SchedulePreview',
    # Run-log types
    'LogRunKind',
    'LogChapter',
    'LogActivitySpan',
    'LogChaptersResult',
    'LogStreamEntry',
    'LogStreamsResult',
    'LogEvent',
    'LogReadResult',
    'LogSegmentResult',
    'LogDeleteResult',
    'LogTraceSummary',
    'LogTracesResult',
    'LogTraceDetail',
    'LogPlayItem',
    'LogSnapshot',
    'LogShowItem',
    # Billing types
    'AppPrice',
    'BillingDetail',
    'PlanAction',
    'StripePlan',
    'CreditBalance',
    'CreditPack',
    'LedgerTransaction',
    'PromoRedemption',
    'PromoValidation',
    'PublicationUsage',
    'TransactionsResult',
    'UsageRollup',
    'BillingHistoryItem',
    'BillingHistoryPage',
    'CatalogCost',
    'EarningsResult',
    'EarningsRow',
    'EarningsTotals',
    'Payout',
    'PublicationShares',
    'SubscribeResult',
    'TokenLot',
    'UsageDayResult',
    'UsageDaysResult',
    'UsageDayTotal',
    'UsageGroupBy',
    'UsageRow',
    'UsageTotal',
]
