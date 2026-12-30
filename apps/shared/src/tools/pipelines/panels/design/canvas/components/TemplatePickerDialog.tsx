// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * TemplatePickerDialog — Modal dialog for filling a template's `requires` slots.
 *
 * For each required slot, displays the matching services (filtered by classType
 * from the inventory, and by the lanes the template wires to the slot, so
 * every choice joins) and lets the user pick one. The providers the person
 * already holds a connection for come first, marked; when exactly one is
 * held, it is chosen already, so Create is the only press. A chosen service
 * that cannot answer without a setting the template leaves empty (a local
 * model server's model) has that setting asked under its tiles, one field
 * titled as the setting, with the placeholder the service declares. Once all
 * slots and their asked settings are filled, the "Create" button instantiates
 * the template onto the canvas.
 */

import { ReactElement, useEffect, useMemo, useState } from 'react';

import { useFlowProject } from '../context/FlowProjectContext';
import { useFlowConnections } from '../context/FlowConnectionsContext';
import { templateNodeConfig } from '../hooks/useTemplateInstantiator';
import { allowedFor, credentialsOf } from '../../../../connectionCheck';
import { HELD_MARK, heldConnections, heldFirst, onlyHeld } from '../../../../heldConnections';
import { type IUnsetSetting, unsetSettings } from '../../../../unsetSettings';
import { fitsSlot } from '../templates/slotFit';
import type { ITemplate, ITemplateSettings } from '../templates/types';
import { IService, IServiceCapabilities } from '../types';
import { Icon } from '../util/Icon';
import { Button, InputField, commonStyles } from 'shell';

// =============================================================================
// Styles
// =============================================================================

const styles = {
	backdrop: {
		...commonStyles.overlay,
		zIndex: 100,
	},
	dialog: {
		// Anchors the absolutely-positioned dialogClose button below.
		position: 'relative' as const,
		backgroundColor: 'var(--rr-bg-widget)',
		border: '1px solid var(--rr-border)',
		borderRadius: '8px',
		padding: '24px 28px',
		maxWidth: '500px',
		width: '100%',
		maxHeight: '80vh',
		overflowY: 'auto' as const,
		fontFamily: 'var(--rr-font-family-widget)',
		color: 'var(--rr-fg-widget)',
		userSelect: 'none' as const,
	},
	// Close floats over the dialog's top-right corner (same pattern as the
	// shell OverlayManager styles.dialogClose).
	dialogClose: {
		...commonStyles.buttonSecondary,
		position: 'absolute' as const,
		top: 12,
		right: 12,
		zIndex: 10,
		fontFamily: 'var(--rr-font-family)',
		lineHeight: 1,
		padding: '4px 10px',
	},
	title: {
		margin: '0 0 4px 0',
		fontSize: '16px',
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	},
	description: {
		margin: '0 0 20px 0',
		fontSize: '12px',
		color: 'var(--rr-text-secondary)',
	},
	sectionLabel: {
		...commonStyles.labelUppercase,
		margin: '0 0 8px 0',
		color: 'var(--rr-text-primary)',
	},
	section: {
		marginBottom: '16px',
	},
	grid: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fill, minmax(120px, 1fr))',
		gap: '6px',
	},
	item: {
		display: 'flex',
		alignItems: 'center',
		gap: '8px',
		padding: '6px 10px',
		borderRadius: '4px',
		border: '1px solid var(--rr-border)',
		cursor: 'pointer',
		backgroundColor: 'transparent',
		color: 'inherit',
		fontFamily: 'inherit',
		fontSize: '12px',
		textAlign: 'left' as const,
		transition: 'background-color 0.1s, border-color 0.1s',
	},
	itemSelected: {
		backgroundColor: 'var(--rr-bg-widget-hover)',
		borderColor: 'var(--rr-accent)',
	},
	itemIcon: {
		width: '18px',
		height: '18px',
		flexShrink: 0,
	},
	itemText: {
		display: 'flex',
		flexDirection: 'column' as const,
		minWidth: 0,
	},
	itemTitle: commonStyles.textEllipsis,
	// The mark on a provider the person holds a connection for
	itemMark: {
		...commonStyles.textEllipsis,
		fontSize: '11px',
		color: 'var(--rr-color-success)',
	},
	// A setting the chosen service cannot answer without, asked under its tiles
	setting: {
		display: 'flex',
		flexDirection: 'column' as const,
		gap: '4px',
		marginTop: '12px',
		fontSize: '12px',
	},
	footer: {
		display: 'flex',
		justifyContent: 'flex-end',
		gap: '8px',
		marginTop: '20px',
	},
};

/**
 * The value a person typed for a setting, as the node stores it.
 *
 * @param setting - The setting.
 * @param text - What the person typed.
 * @returns The value; undefined while it is none (empty, or not a number for a number setting).
 */
function typedValue(setting: IUnsetSetting, text: string | undefined): string | number | undefined {
	const trimmed = (text ?? '').trim();
	if (!trimmed) return undefined;
	if (setting.kind === 'text') return trimmed;
	const number = Number(trimmed);
	return Number.isFinite(number) ? number : undefined;
}

// =============================================================================
// Props
// =============================================================================

interface ITemplatePickerDialogProps {
	template: ITemplate;
	onClose: () => void;
	instantiateTemplate: (template: ITemplate, resolvedProviders: Record<string, string>, settings: ITemplateSettings) => void;
}

// =============================================================================
// Component
// =============================================================================

export default function TemplatePickerDialog({ template, onClose, instantiateTemplate }: ITemplatePickerDialogProps): ReactElement {
	const { servicesJson, requestNodeSchema } = useFlowProject();
	const { connections, types: connectionTypes } = useFlowConnections();

	// Track user selections: slot key → chosen provider key ('' = cleared by the person)
	const [selections, setSelections] = useState<Record<string, string>>({});

	// What the person typed for each slot's asked settings: slot key → setting path → text
	const [typed, setTyped] = useState<Record<string, Record<string, string>>>({});

	// Build the options for each requires slot: the held providers first, marked
	const slotOptions = useMemo(() => {
		const catalog = (servicesJson ?? {}) as Record<string, IService>;
		const held = heldConnections(connections);
		const result: Record<string, Array<{ key: string; service: IService; held: boolean }>> = {};

		for (const [slotKey, requirement] of Object.entries(template.requires)) {
			const items: { key: string; service: IService }[] = [];

			for (const [providerKey, service] of Object.entries(catalog)) {
				if (!Array.isArray(service.classType) || !service.classType.includes(requirement.classType)) continue;

				const isDeprecated = service.capabilities && (IServiceCapabilities.Deprecated & service.capabilities) === IServiceCapabilities.Deprecated;
				if (isDeprecated) continue;
				// A service whose lanes do not join the template's wiring is no choice
				if (!fitsSlot(template, slotKey, service)) continue;
				items.push({ key: providerKey, service });
			}

			items.sort((a, b) => {
				const titleA = (a.service.title ?? a.key).toLowerCase();
				const titleB = (b.service.title ?? b.key).toLowerCase();
				return titleA.localeCompare(titleB);
			});

			result[slotKey] = heldFirst(items, held);
		}

		return result;
	}, [servicesJson, template, connections]);

	// Each slot's choice: the person's, else the only held provider, chosen by itself
	const chosen = useMemo(() => {
		const result: Record<string, string> = {};
		for (const slotKey of Object.keys(template.requires)) result[slotKey] = selections[slotKey] ?? onlyHeld(slotOptions[slotKey] ?? []) ?? '';
		return result;
	}, [template.requires, selections, slotOptions]);

	// Each slot's asked settings: the ones the chosen service cannot answer without, as the template would make it.
	// Undefined while the service is still the catalogue's summary: its full definition is fetched below.
	const asked = useMemo(() => {
		const result: Record<string, IUnsetSetting[] | undefined> = {};
		for (const [slotKey, providerKey] of Object.entries(chosen)) {
			const service = providerKey ? servicesJson?.[providerKey] : undefined;
			if (!service) continue;
			const config = templateNodeConfig(service, connectionTypes, connections);
			result[slotKey] = unsetSettings(service, config, allowedFor(credentialsOf(service), config, connections));
		}
		return result;
	}, [chosen, servicesJson, connectionTypes, connections]);

	// A chosen service still at its summary: fetch its full definition, which lands in servicesJson
	useEffect(() => {
		for (const [slotKey, providerKey] of Object.entries(chosen)) {
			if (providerKey && slotKey in asked && asked[slotKey] === undefined) requestNodeSchema(providerKey);
		}
	}, [chosen, asked, requestNodeSchema]);

	// The values given for the asked settings, by slot; a setting still without one is left out
	const given = useMemo(() => {
		const result: ITemplateSettings = {};
		for (const [slotKey, settings] of Object.entries(asked)) {
			result[slotKey] = {};
			for (const setting of settings ?? []) {
				const value = typedValue(setting, typed[slotKey]?.[setting.path]);
				if (value !== undefined) result[slotKey][setting.path] = value;
			}
		}
		return result;
	}, [asked, typed]);

	// Create waits for each chosen service's full definition, then for a value in each asked setting
	const allSlotsFilled = Object.keys(template.requires).every((key) => {
		const settings = asked[key];
		return Boolean(chosen[key]) && settings !== undefined && settings.every((setting) => given[key]?.[setting.path] !== undefined);
	});

	const onSelect = (slotKey: string, providerKey: string) => {
		setSelections((prev) => ({
			...prev,
			[slotKey]: chosen[slotKey] === providerKey ? '' : providerKey,
		}));
	};

	const onType = (slotKey: string, path: string, text: string) => {
		setTyped((prev) => ({ ...prev, [slotKey]: { ...prev[slotKey], [path]: text } }));
	};

	const onCreate = () => {
		if (!allSlotsFilled) return;
		instantiateTemplate(template, chosen, given);
		onClose();
	};

	return (
		/* Backdrop is inert: dismissal is deliberate-only (close button / Cancel)
		   per the 2026-07-08 design decision — clicking outside must NOT close. */
		<div style={styles.backdrop}>
			<div style={styles.dialog} role="dialog" aria-modal="true" aria-label={template.title}>
				{/* Top-right close button (same dismissal as Cancel). */}
				<button style={styles.dialogClose} onClick={onClose} aria-label="Close">
					&#x2715;
				</button>
				<h3 style={styles.title}>{template.title}</h3>
				<p style={styles.description}>{template.description}</p>

				{Object.entries(template.requires).map(([slotKey, requirement]) => (
					<div key={slotKey} style={styles.section}>
						<p style={styles.sectionLabel}>{requirement.label}</p>
						<div style={styles.grid}>
							{(slotOptions[slotKey] ?? []).map(({ key, service, held }) => {
								const isSelected = chosen[slotKey] === key;
								return (
									// A provider tile with its icon: the shell has no tile control
									<button
										key={key}
										style={{
											...styles.item,
											...(isSelected ? styles.itemSelected : {}),
										}}
										aria-pressed={isSelected}
										onClick={() => onSelect(slotKey, key)}
									>
										<Icon name={service.icon} width="18px" height="18px" style={styles.itemIcon} />

										<span style={styles.itemText}>
											<span style={styles.itemTitle}>{service.title ?? key}</span>
											{held && <span style={styles.itemMark}>{HELD_MARK}</span>}
										</span>
									</button>
								);
							})}
							{(slotOptions[slotKey] ?? []).length === 0 && <span style={{ fontSize: '12px', color: 'var(--rr-text-disabled)' }}>No {requirement.label.toLowerCase()} services available</span>}
						</div>
						{chosen[slotKey] && slotKey in asked && asked[slotKey] === undefined && <div style={styles.setting}>Loading the settings it needs…</div>}
						{(asked[slotKey] ?? []).map((setting) => {
							const fieldId = `template-${slotKey}-${setting.path}`;
							return (
								<div key={`${chosen[slotKey]}:${setting.path}`} style={styles.setting}>
									<label htmlFor={fieldId}>{setting.title}</label>
									<InputField id={fieldId} type={setting.kind === 'number' ? 'number' : 'text'} placeholder={setting.placeholder} value={typed[slotKey]?.[setting.path] ?? ''} onChange={(event) => onType(slotKey, setting.path, event.target.value)} required />
								</div>
							);
						})}
					</div>
				))}

				<div style={styles.footer}>
					<Button variant="secondary" onClick={onClose}>
						Cancel
					</Button>
					<Button variant="primary" onClick={onCreate} disabled={!allSlotsFilled}>
						Create
					</Button>
				</div>
			</div>
		</div>
	);
}
