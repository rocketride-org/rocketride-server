// The rights fixture every SaaS instance starts with: two orgs, three teams, four users and
// a team-scoped key, plus RocketRide's own org, whose user runs the MCP search pipelines. The
// .bootstrap manifest and the user spec both derive from this table.
const WORK_PERMS = ['task.control', 'task.data', 'task.monitor', 'task.store', 'task.debug', 'pipeline.publish'];
const CREDITS = { plan: 'Pro', credits: { initial: { tokens: 1000000 } } };

export const ORGS = [
	{ id: 'A', name: 'RRV Org A', developerId: 'rrv_org_a', teams: [{ id: 'alpha', name: 'Alpha' }, { id: 'beta', name: 'Beta' }] },
	{ id: 'B', name: 'RRV Org B', developerId: 'rrv_org_b', teams: [{ id: 'gamma', name: 'Gamma' }] },
	// The SaaS bootstrap resolves the name 'Platform' to the platform org (platform_org_id()),
	// which already holds the rocketride developer id.
	{ id: 'R', name: 'Platform', developerId: 'rocketride', teams: [{ id: 'search', name: 'Search' }] },
];

// Who belongs where. alice administers org A and sits in both of its teams; bob is a plain
// member of org A in team Beta only; carol administers org B; root holds the sys grants
// that approve a version for @public.
export const USERS = [
	{ id: 'alice', name: 'Alice Verify', email: 'alice@rrv.test', orgs: [{ org: 'A', role: 'admin', devTeam: 'Alpha', teams: ['Alpha', 'Beta'], subscription: CREDITS }] },
	{ id: 'bob', name: 'Bob Verify', email: 'bob@rrv.test', orgs: [{ org: 'A', role: 'member', devTeam: 'Beta', teams: [{ team: 'Beta', permissions: WORK_PERMS }] }] },
	{ id: 'carol', name: 'Carol Verify', email: 'carol@rrv.test', orgs: [{ org: 'B', role: 'admin', devTeam: 'Gamma', teams: ['Gamma'], subscription: CREDITS }] },
	{ id: 'root', name: 'Root Verify', email: 'root@rrv.test', sys: ['sys.admin', 'sys.app'], orgs: [] },
	// RocketRide itself: its key is the engine's RR_MCP_SEARCH_KEY, and the search pipelines run as it.
	{ id: 'rocketride', name: 'RocketRide Platform', email: 'platform@rrv.test', orgs: [{ org: 'R', role: 'admin', devTeam: 'Search', teams: ['Search'], subscription: CREDITS }] },
];

export const SCOPED_KEYS = [
	{ id: 'alice_alpha', user: 'alice', org: 'A', team: 'alpha', name: 'rrv alice scoped to Alpha', permissions: WORK_PERMS },
];

const orgName = (id) => ORGS.find((o) => o.id === id).name;

export function bootstrapManifest() {
	const manifest = {};
	for (const u of USERS) {
		const section = {};
		if (u.sys) section.sys = u.sys;
		if (u.orgs.length) {
			section.defaultOrg = orgName(u.orgs[0].org);
			section.orgs = u.orgs.map((o) => ({
				org: orgName(o.org),
				role: o.role,
				devTeam: o.devTeam,
				teams: o.teams,
				...(o.subscription ? { subscription: o.subscription } : {}),
			}));
		}
		manifest[u.email] = section;
	}
	return manifest;
}

export function userSpec() {
	return {
		users: USERS.map(({ id, name, email }) => ({ id, name, email })),
		orgs: ORGS,
		scopedKeys: SCOPED_KEYS,
	};
}
