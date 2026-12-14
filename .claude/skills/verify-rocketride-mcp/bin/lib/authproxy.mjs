// A pass-through HTTP proxy that adds a bearer header, for clients that cannot send one
// (the conformance suite has no header option). Every other header, Host and Origin
// included, reaches the engine as the client sent it, so its host checks still apply.
import http from 'node:http';

export function startAuthProxy({ port, target, token }) {
	const upstream = new URL(target);
	const open = new Set();
	const server = http.createServer((req, res) => {
		const headers = { ...req.headers, authorization: `Bearer ${token}` };
		const out = http.request(
			{ host: upstream.hostname, port: upstream.port, path: req.url, method: req.method, headers, agent: false },
			(up) => {
				res.writeHead(up.statusCode, up.headers);
				up.pipe(res);
			}
		);
		open.add(out);
		out.on('close', () => open.delete(out));
		res.on('close', () => out.destroy());
		out.on('error', (error) => {
			if (res.headersSent) return res.destroy();
			res.writeHead(502, { 'content-type': 'text/plain' });
			res.end(`authproxy: ${error.message}`);
		});
		req.pipe(out);
	});
	server.stop = () => {
		for (const out of open) out.destroy();
		server.closeAllConnections();
		return new Promise((resolve) => server.close(resolve));
	};
	return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve(server)));
}
