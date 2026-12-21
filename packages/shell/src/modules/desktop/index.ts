// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Desktop module barrel — the shared desktop page. The default adapter stays
// internal (DesktopView builds it when no override is passed).

export { DesktopView } from './DesktopView';
export { TileIcon } from './TileIcon';
export type { TileIconProps, TileIconTone } from './TileIcon';
export { DesktopAppearanceCards } from './DesktopAppearanceCards';
export { ShareConfirm } from './ShareConfirm';
export type { ShareConfirmProps } from './ShareConfirm';
export { shareTargets } from './teamShare';
export type { ShareTarget, ShareIdentity } from './teamShare';
export type { DesktopApp, DesktopViewProps, DesktopAdapter, DesktopFirstUse, DesktopTourWho, DesktopQuote, DesktopVersionRow, DesktopVersionOverride } from './types';
