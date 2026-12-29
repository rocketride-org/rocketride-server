/**
 * Link check for the built docs site.
 *
 * Docusaurus refuses a broken link between pages (onBrokenLinks: 'throw') and
 * a broken #anchor (onBrokenAnchors: 'throw') at build time, and its redirects
 * plugin refuses a redirect to a page that does not exist. This check covers
 * two things on the built HTML in dist/docs that the build does not see:
 *   - a link in raw HTML or generated pages,
 *   - a redirect whose old URL does not produce a page (RR-117).
 *
 * A missing page or redirect is an error.
 */
const fs = require('fs');
const path = require('path');

const HREF = /<a\b[^>]*?\bhref="([^"]*)"/gi;

/** Every .html file under `dir`, as absolute paths. */
function htmlFiles(dir) {
	const out = [];
	for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
		const full = path.join(dir, entry.name);
		if (entry.isDirectory()) out.push(...htmlFiles(full));
		else if (entry.name.endsWith('.html')) out.push(full);
	}
	return out;
}

/** An HTML attribute value with its character references decoded, as the browser reads it. */
function decodeEntities(value) {
	const named = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
	return value.replace(/&(#x[0-9a-f]+|#[0-9]+|amp|lt|gt|quot|apos);/gi, (ref, name) => {
		const key = name.toLowerCase();
		if (key.startsWith('#x')) return String.fromCodePoint(parseInt(key.slice(2), 16));
		if (key.startsWith('#')) return String.fromCodePoint(parseInt(key.slice(1), 10));
		return named[key];
	});
}

/** The built file a site path is served from, or null when there is none. */
function resolvePath(siteDir, urlPath) {
	let clean;
	try {
		clean = decodeURIComponent(urlPath);
	} catch {
		clean = urlPath;
	}
	const rel = clean.replace(/^\/+/, '');
	// A redirect from an old URL such as /nodes/llm/llm_openai.md is written as
	// that path plus index.html, so a path with an extension is tried as a folder too.
	const candidates = rel.endsWith('/') ? [] : [path.join(siteDir, rel)];
	candidates.push(path.join(siteDir, rel, 'index.html'));
	if (!path.extname(rel)) candidates.push(path.join(siteDir, `${rel.replace(/\/$/, '')}.html`));
	for (const file of candidates) {
		try {
			if (fs.statSync(file).isFile()) return file;
		} catch {
			// try the next candidate
		}
	}
	return null;
}

/** The internal links of one page: site-absolute or relative, resolved to a path and fragment. */
function pageLinks(html, pagePath) {
	const links = [];
	for (const m of html.matchAll(HREF)) {
		const href = decodeEntities(m[1]);
		if (!href || /^[a-z][a-z0-9+.-]*:/i.test(href) || href.startsWith('//')) continue;
		const [beforeHash, fragment = ''] = href.split('#');
		const urlPath = beforeHash.split('?')[0];
		const resolved = urlPath ? new URL(urlPath, `http://site${pagePath}`).pathname : pagePath;
		links.push({ href, path: resolved, fragment });
	}
	return links;
}

/**
 * Check every internal link in the built site, and that every redirect's old
 * URL produces a page.
 * @param {object} opts
 * @param {string} opts.siteDir - the built site (dist/docs).
 * @param {Array<{from: string|string[], to: string}>} [opts.redirects] - redirect map.
 * @return {{errors: string[], pages: number, links: number}}
 */
function checkSite({ siteDir, redirects = [] }) {
	const errors = [];
	let links = 0;
	const files = htmlFiles(siteDir);
	for (const file of files) {
		const rel = path.relative(siteDir, file).split(path.sep).join('/');
		const pagePath = '/' + rel.replace(/index\.html$/, '');
		const html = fs.readFileSync(file, 'utf8');
		// A redirect page only points somewhere; the redirects plugin checks its target.
		if (/<meta[^>]+http-equiv="refresh"/i.test(html)) continue;
		for (const link of pageLinks(html, pagePath)) {
			links++;
			const target = link.path === pagePath ? file : resolvePath(siteDir, link.path);
			if (!target) errors.push(`${pagePath}: broken link ${link.href}`);
		}
	}
	for (const item of redirects) {
		for (const from of [].concat(item.from)) {
			if (!resolvePath(siteDir, from)) errors.push(`redirect ${from} -> ${item.to}: no page at ${from}`);
		}
	}
	return { errors, pages: files.length, links };
}

/**
 * The redirect map from redirects.ts, compiled to CommonJS with the TypeScript
 * compiler the site already depends on, so it loads the way Docusaurus loads it
 * (with __dirname) on every supported Node version.
 * @param {string} file - absolute path to redirects.ts.
 * @return {Array<{from: string|string[], to: string}>} the redirect items.
 */
function loadRedirects(file) {
	const ts = require('typescript');
	const Module = require('module');
	const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
		compilerOptions: { module: ts.ModuleKind.CommonJS, esModuleInterop: true },
	});
	const mod = new Module(file, module);
	mod.filename = file;
	mod.paths = Module._nodeModulePaths(path.dirname(file));
	mod._compile(outputText, file);
	return mod.exports.default;
}

module.exports = { checkSite, loadRedirects, pageLinks, resolvePath };
