// MIT License
//
// Copyright (c) 2026 Aparavi Software AG

import type React from 'react';
import type {
	AppDescriptor,
	DevToolProps,
	IToolCallOptions,
	ShellBrandingConfig,
	ToolChannel,
	ToolChannelUnsubscribe,
} from '../src/app-sdk/index';

describe('rocketride/app-sdk descriptor and branding types', () => {
	it('accepts sidebar, devToolFrame, devToolSidebar, and icon branding fields', () => {
		const App: React.FC = () => null;
		const DevTool: React.FC<DevToolProps> = ({ channel, docKey, activeDocKey }) => {
			const opts: IToolCallOptions = { timeoutMs: 5000 };
			const unsub: ToolChannelUnsubscribe = channel.onState('topic', () => {});
			void channel.call('op', { docKey, activeDocKey }, opts);
			unsub();
			return null;
		};

		const branding: ShellBrandingConfig = {
			appName: 'Demo',
			iconDark: null,
			iconLight: null,
			icon: null,
			hideAnnouncements: true,
			logo: null,
			welcomeTitle: 'Welcome',
		};

		const descriptor: AppDescriptor = {
			id: 'acme.demo',
			name: 'Demo',
			telemetryId: 'acme.demo',
			branding,
			app: App,
			sidebar: 'collapsed',
			components: { Panel: App },
			devToolFrame: DevTool,
			devToolSidebar: DevTool,
		};

		const checkChannel: ToolChannel | null = null;
		expect(descriptor.sidebar).toBe('collapsed');
		expect(descriptor.branding.hideAnnouncements).toBe(true);
		expect(checkChannel).toBeNull();
	});
});
