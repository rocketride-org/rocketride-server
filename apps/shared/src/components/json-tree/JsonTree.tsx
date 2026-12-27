/**
 * @file JsonTree — the platform's shared recursive JSON viewer.
 * @license MIT
 *
 * A general-purpose, --rr-*-themed JSON tree used wherever the product shows a
 * raw JSON payload (trace detail, event bodies, tool I/O). A peer component, not
 * owned by any one feature. All styling is inline CSSProperties on --rr-* tokens
 * (no external CSS). DOM size is bounded per node, not globally: leaf strings
 * are capped at 200 chars and each node renders at most MAX_CHILDREN child
 * rows, while collapsed subtrees render nothing — so DOM growth is driven by
 * explicit user expansion, not by payload size; there is no recursion-depth cap.
 */
import React, { useState, CSSProperties } from 'react';
import { commonStyles } from 'shell';

// =============================================================================
// TYPES
// =============================================================================

export interface IJsonTreeProps {
	/** The value to render — any JSON-serialisable data (object, array, or scalar). */
	data: unknown;
	/** Auto-expand to this depth (default 1). */
	defaultExpanded?: number;
}

interface JsonNodeProps {
	label?: string;
	value: unknown;
	depth: number;
	defaultExpandDepth: number;
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	root: {
		fontFamily: 'monospace',
		fontSize: 12,
		lineHeight: '18px',
		color: 'var(--rr-text-primary)',
		userSelect: 'text',
	} as CSSProperties,

	empty: {
		fontFamily: 'monospace',
		fontSize: 12,
		lineHeight: '18px',
		color: 'var(--rr-text-secondary)',
		fontStyle: 'italic',
		userSelect: 'text',
	} as CSSProperties,

	node: {
		/* wrapper — no special styling needed */
	} as CSSProperties,

	row: {
		display: 'flex',
		alignItems: 'baseline',
		gap: 2,
		paddingLeft: 4,
		minHeight: 18,
	} as CSSProperties,

	rowExpandable: {
		display: 'flex',
		alignItems: 'baseline',
		gap: 2,
		paddingLeft: 4,
		minHeight: 18,
		cursor: 'pointer',
	} as CSSProperties,

	arrow: {
		width: 12,
		flexShrink: 0,
		fontSize: 8,
		color: 'var(--rr-text-secondary)',
		textAlign: 'center',
	} as CSSProperties,

	key: {
		color: 'var(--rr-chart-purple)',
		fontWeight: 600,
		whiteSpace: 'nowrap',
	} as CSSProperties,

	preview: {
		color: 'var(--rr-text-secondary)',
		fontStyle: 'italic',
		...commonStyles.textEllipsis,
	} as CSSProperties,

	bracket: {
		color: 'var(--rr-text-secondary)',
		fontWeight: 600,
	} as CSSProperties,

	children: {
		paddingLeft: 14,
		borderLeft: '1px solid var(--rr-border)',
		marginLeft: 5,
	} as CSSProperties,

	val: {
		color: 'var(--rr-text-primary)',
		wordBreak: 'break-all',
	} as CSSProperties,

	valNull: {
		color: 'var(--rr-text-secondary)',
		fontStyle: 'italic',
		wordBreak: 'break-all',
	} as CSSProperties,

	valBool: {
		color: 'var(--rr-chart-blue)',
		fontWeight: 600,
		wordBreak: 'break-all',
	} as CSSProperties,

	valNum: {
		color: 'var(--rr-chart-green)',
		wordBreak: 'break-all',
	} as CSSProperties,

	valStr: {
		color: 'var(--rr-chart-orange)',
		wordBreak: 'break-all',
	} as CSSProperties,

	expandBtn: {
		marginLeft: 6,
		padding: 0,
		border: 'none',
		background: 'transparent',
		color: 'var(--rr-text-link, var(--rr-border-focus))',
		fontFamily: 'inherit',
		fontSize: 11,
		cursor: 'pointer',
		textDecoration: 'underline',
		whiteSpace: 'nowrap',
	} as CSSProperties,
} as const;

// =============================================================================
// HELPERS
// =============================================================================

/** Cap on rendered child rows per node: a huge shallow object/array must not
    freeze the panel (leaf-string capping alone cannot bound the row count). */
const MAX_CHILDREN = 500;

/** Default character cap for leaf strings before an explicit user click expands them. */
const MAX_LEAF_STRING = 200;

function isObject(v: unknown): v is Record<string, unknown> {
	return v !== null && typeof v === 'object' && !Array.isArray(v);
}

function preview(v: unknown): string {
	if (Array.isArray(v)) return `Array(${v.length})`;
	if (isObject(v)) {
		const keys = Object.keys(v);
		if (keys.length === 0) return '{}';
		if (keys.length <= 3) return `{ ${keys.join(', ')} }`;
		return `{ ${keys.slice(0, 3).join(', ')}, \u2026 }`;
	}
	return '';
}

// =============================================================================
// SUB-COMPONENT: JsonNode (recursive)
// =============================================================================

const JsonNode: React.FC<JsonNodeProps> = ({ label, value, depth, defaultExpandDepth }) => {
	const isExpandable = isObject(value) || (Array.isArray(value) && value.length > 0);
	const [expanded, setExpanded] = useState(depth < defaultExpandDepth);
	// Bind expansion to the exact string value so switching to a different payload
	// at the same key path resets to capped synchronously during render.
	const [expandedValue, setExpandedValue] = useState<string | null>(null);
	const stringExpanded = typeof value === 'string' && expandedValue === value;

	if (isExpandable) {
		const entries = Array.isArray(value) ? value.map((v, i) => [String(i), v] as const) : Object.entries(value as Record<string, unknown>);
		const bracket = Array.isArray(value) ? ['[', ']'] : ['{', '}'];

		return (
			<div style={styles.node}>
				<div style={styles.rowExpandable} onClick={() => setExpanded(!expanded)}>
					<span style={styles.arrow}>{expanded ? '\u25BC' : '\u25B6'}</span>
					{label !== undefined && <span style={styles.key}>{label}:&nbsp;</span>}
					{!expanded && <span style={styles.preview}>{preview(value)}</span>}
					{expanded && <span style={styles.bracket}>{bracket[0]}</span>}
				</div>
				{expanded && (
					<div style={styles.children}>
						{entries.slice(0, MAX_CHILDREN).map(([k, v]) => (
							<JsonNode key={k} label={k} value={v} depth={depth + 1} defaultExpandDepth={defaultExpandDepth} />
						))}
						{entries.length > MAX_CHILDREN && (
							<div style={styles.row}>
								<span style={styles.preview}>&hellip; {entries.length - MAX_CHILDREN} more entries (switch to Raw view for the full payload)</span>
							</div>
						)}
						<div style={styles.row}>
							<span style={styles.bracket}>{bracket[1]}</span>
						</div>
					</div>
				)}
			</div>
		);
	}

	// Leaf value
	let valStyle: CSSProperties = styles.val;
	let display: string;
	let truncatedString = false;

	if (value === null) {
		valStyle = styles.valNull;
		display = 'null';
	} else if (typeof value === 'boolean') {
		valStyle = styles.valBool;
		display = String(value);
	} else if (typeof value === 'number') {
		valStyle = styles.valNum;
		display = String(value);
	} else if (typeof value === 'string') {
		valStyle = styles.valStr;
		truncatedString = value.length > MAX_LEAF_STRING;
		// Cap leaf strings at 200 chars by default so large payloads never freeze
		// initial render; users can expand individual strings on demand.
		display = JSON.stringify(truncatedString && !stringExpanded ? value.slice(0, MAX_LEAF_STRING) + '…' : value);
	} else if (Array.isArray(value)) {
		valStyle = styles.bracket;
		display = '[]';
	} else {
		display = String(value);
	}

	return (
		<div style={styles.node}>
			<div style={styles.row}>
				{label !== undefined && <span style={styles.key}>{label}:&nbsp;</span>}
				<span style={valStyle}>{display}</span>
				{truncatedString && typeof value === 'string' && (
					<button
						type="button"
						style={styles.expandBtn}
						onClick={() => setExpandedValue((prev) => (prev === value ? null : value))}
					>
						{stringExpanded ? 'collapse' : `show all (${value.length.toLocaleString()} chars)`}
					</button>
				)}
			</div>
		</div>
	);
};

// =============================================================================
// MAIN COMPONENT
// =============================================================================

export const JsonTree: React.FC<IJsonTreeProps> = ({ data, defaultExpanded = 1 }) => {
	if (data === undefined || data === null) {
		return <div style={styles.empty}>No data</div>;
	}

	return (
		<div style={styles.root}>
			<JsonNode value={data} depth={0} defaultExpandDepth={defaultExpanded} />
		</div>
	);
};
