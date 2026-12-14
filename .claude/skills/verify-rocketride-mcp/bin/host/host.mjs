// Browser side of the MCP Apps host stand-in. It is ext-apps' own AppBridge, the host half of
// the protocol the widget's App speaks. Tool calls and resource reads the widget makes go
// back to Node, where a recorded MCP session answers them.
import { AppBridge, PostMessageTransport } from '@modelcontextprotocol/ext-apps/app-bridge';

const cfg = window.RRV;
const frame = document.getElementById('app');
frame.src = cfg.widgetUrl;
await new Promise((resolve) => frame.addEventListener('load', resolve, { once: true }));

const bridge = new AppBridge(
	null,
	{ name: 'rrv-host', version: '1.0.0' },
	{ openLinks: {}, serverTools: {}, serverResources: {} },
	{ hostContext: { theme: 'light', displayMode: 'inline', platform: 'web' } }
);
bridge.oncalltool = (params) => window.rrvCallTool(params);
bridge.onreadresource = (params) => window.rrvReadResource(params);
bridge.onopenlink = async () => ({});
bridge.onsizechange = ({ height }) => {
	if (height) frame.style.height = `${Math.ceil(height)}px`;
};
bridge.oninitialized = async () => {
	window.rrvLog('initialized');
	await bridge.sendToolInput({ arguments: cfg.toolInput });
	await bridge.sendToolResult(cfg.toolResult);
	window.rrvLog('tool-result-sent');
};
await bridge.connect(new PostMessageTransport(frame.contentWindow, frame.contentWindow));
window.rrvLog('bridge-connected');
