// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS CLOSE: how the page closes the dialog it sits in
// =============================================================================
//
// The cloud overlay provides it; the page then draws its own close button in
// the section head. VS Code's Settings tab has no dialog, so no close.
// =============================================================================

import React from 'react';

/** Closes the dialog Settings is shown in; null where there is none. */
export const SettingsCloseContext = React.createContext<(() => void) | null>(null);
