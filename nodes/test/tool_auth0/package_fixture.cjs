// Build an Auth0-only archive with the repository's production packager.
const fs = require('fs');
const path = require('path');
const AdmZip = require('adm-zip');
const { packageNode } = require('../../scripts/tasks');

(async () => {
	const output = path.resolve(process.argv[2]);
	const source = path.resolve(__dirname, '../../src/nodes/tool_auth0');
	const { files, entry } = await packageNode('tool_auth0', source);
	fs.mkdirSync(output, { recursive: true });
	const zip = new AdmZip();
	for (const [name, data] of Object.entries(files)) zip.addFile(`tool_auth0/${name}`, data);
	zip.writeZip(path.join(output, 'tool_auth0.rrnode'));
	fs.writeFileSync(path.join(output, 'entry.json'), JSON.stringify(entry));
	console.log(`Packaged ${Object.keys(entry.services).length} Auth0 services.`);
})().catch(() => { console.error('Auth0 packaging failed.'); process.exitCode = 1; });
