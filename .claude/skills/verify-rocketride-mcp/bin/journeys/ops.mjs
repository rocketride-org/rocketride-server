// The operations the rights journeys need, on whichever tool surface the engine serves.
// legacy: today's tool. redesign: the execute tool and function name piece 2 is expected to
// expose. The redesign column is unverified until piece 2 lands; piece 2 corrects it here.
const OPS = {
	run: { legacy: 'run_pipeline', redesign: ['execute_write', 'use'] },
	send: { legacy: 'send_data', redesign: ['execute_write', 'send'] },
	monitor: { legacy: 'monitor', redesign: ['execute_read', 'monitor'] },
	terminate: { legacy: 'terminate', redesign: ['execute_write', 'terminate'] },
	storeRead: { legacy: 'store_read', redesign: ['execute_read', 'fs_read'] },
	deployAdd: { legacy: 'deploy_add', redesign: ['execute_write', 'deploy.add'] },
	deployList: { legacy: 'deploy_list', redesign: ['execute_read', 'deploy.list'] },
	deployStatus: { legacy: 'deploy_status', redesign: ['execute_read', 'deploy.status'] },
	deployVersions: { legacy: 'deploy_versions', redesign: ['execute_read', 'deploy.versions'] },
	deployToTeam: { legacy: 'deploy_to_team', redesign: ['execute_write', 'deploy.deploy'] },
	deployDisable: { legacy: 'deploy_disable', redesign: ['execute_write', 'deploy.disable'] },
	deployRemove: { legacy: 'deploy_remove', redesign: ['execute_destructive', 'deploy.remove'] },
};

// Returns op(name, args) -> {error, body, message} for one session on one surface.
export function opsFor(ctx, session, surface) {
	return async (name, args, options) => {
		const op = OPS[name];
		if (!op) throw new Error(`no operation ${name}`);
		if (surface === 'legacy') return withMessage(await ctx.call(session, op.legacy, args, options));
		if (surface === 'redesign') {
			session.onElicit = () => ({ action: 'accept', content: {} });
			const [tool, fn] = op.redesign;
			return withMessage(await ctx.call(session, tool, { kind: 'function', name: fn, args }, options));
		}
		throw new Error(`unknown tool surface ${surface}`);
	};
}

function withMessage(r) {
	return { ...r, message: String(r.body?.message ?? r.body?.text ?? '') };
}
