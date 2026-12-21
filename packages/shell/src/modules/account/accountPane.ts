// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// ACCOUNT PANE: which Workspace pane an embedded account view draws
// =============================================================================
//
// The Workspace group's sections (Workspaces, Teams, People) render the
// account provider like Profile does, with this context naming the pane, so
// the provider's props stay as they are.
// =============================================================================

import React from 'react';

/** A Workspace pane of the account view. */
export type AccountPane = 'workspaces' | 'teams' | 'people';

/** The Workspace pane to draw in place of Profile; null for Profile itself. */
export const AccountPaneContext = React.createContext<AccountPane | null>(null);
