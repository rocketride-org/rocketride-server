// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The Desktop, as the launcher hosts (hello-ui, home-ui) mount it: the page,
// its Settings > Appearance cards (a host registers them as a section), and
// the box that asks before sharing an app (the Catalog asks with it too).
// The default adapter stays internal (DesktopView builds it when no override
// is passed). TileIcon and shareTargets are the shell's ('shell').

export { DesktopView } from './DesktopView';
export { DesktopAppearanceCards } from './DesktopAppearanceCards';
export { ShareConfirm } from './ShareConfirm';
export type { ShareConfirmProps } from './ShareConfirm';
export type { DesktopApp, DesktopViewProps, DesktopAdapter, DesktopFirstUse, DesktopTourWho, DesktopQuote, DesktopVersionRow, DesktopVersionOverride } from './types';
