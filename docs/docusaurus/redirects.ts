// Auto-generated redirect map (old docs.rocketride.org URLs -> new spine routes).
// Regenerate when the node catalog or IA changes.

import fs from 'fs';
import path from 'path';

type RedirectItem = { to: string; from: string | string[] };

const redirects: RedirectItem[] = [
	{
		to: '/nodes/agent_crewai',
		from: ['/agents/crewai', '/agents/crewai/crewai'],
	},
	{
		to: '/nodes/agent_langchain',
		from: ['/agents/langchain', '/agents/langchain/langchain'],
	},
	{
		to: '/nodes/agent_deepagent',
		from: ['/agents/deepagent', '/agents/deepagent/deepagent'],
	},
	{
		to: '/nodes/agent_rocketride',
		from: ['/agents/rocketride-wave', '/agents/rocketride-wave/rocketride-wave'],
	},
	{
		to: '/nodes/llm_openai',
		from: ['/llm/openai', '/llm/openai/openai'],
	},
	{
		to: '/nodes/llm_openai_api',
		from: ['/llm/openai-api', '/llm/openai-api/openai-api'],
	},
	{
		to: '/nodes/llm_anthropic',
		from: ['/llm/anthropic', '/llm/anthropic/anthropic'],
	},
	{
		to: '/nodes/llm_gemini',
		from: ['/llm/gemini', '/llm/gemini/gemini'],
	},
	{
		to: '/nodes/llm_deepseek',
		from: ['/llm/deepseek', '/llm/deepseek/deepseek'],
	},
	{
		to: '/nodes/llm_mistral',
		from: ['/llm/mistral-ai', '/llm/mistral-ai/mistral-ai'],
	},
	{
		to: '/nodes/llm_ollama',
		from: ['/llm/ollama', '/llm/ollama/ollama'],
	},
	{
		to: '/nodes/llm_perplexity',
		from: ['/llm/perplexity', '/llm/perplexity/perplexity'],
	},
	{
		to: '/nodes/llm_qwen',
		from: ['/llm/qwen', '/llm/qwen/qwen'],
	},
	{
		to: '/nodes/llm_xai',
		from: ['/llm/xai', '/llm/xai/xai'],
	},
	{
		to: '/nodes/llm_bedrock',
		from: ['/llm/amazon-bedrock', '/llm/amazon-bedrock/amazon-bedrock'],
	},
	{
		to: '/nodes/llm_gmi_cloud',
		from: ['/llm/gmi-cloud', '/llm/gmi-cloud/gmi-cloud'],
	},
	{
		to: '/nodes/store_astra',
		from: ['/nodes/astra_db', '/store/astra-db-vector-store', '/store/astra-db-vector-store/astra-db-vector-store'],
	},
	{
		to: '/nodes/store_atlas',
		from: ['/nodes/atlas', '/store/atlas-vector-store', '/store/atlas-vector-store/atlas-vector-store'],
	},
	{
		to: '/nodes/store_chroma',
		from: ['/nodes/chroma', '/store/chroma-vector-store', '/store/chroma-vector-store/chroma-vector-store'],
	},
	{
		to: '/nodes/store_milvus',
		from: ['/nodes/milvus', '/store/milvus-vector-store', '/store/milvus-vector-store/milvus-vector-store'],
	},
	{
		to: '/nodes/store_pinecone',
		from: ['/nodes/pinecone', '/store/pinecone-vector-store', '/store/pinecone-vector-store/pinecone-vector-store'],
	},
	{
		to: '/nodes/store_qdrant',
		from: ['/nodes/qdrant', '/store/qdrant-vector-store', '/store/qdrant-vector-store/qdrant-vector-store'],
	},
	{
		to: '/nodes/store_weaviate',
		from: ['/nodes/weaviate', '/store/weaviate-vector-store', '/store/weaviate-vector-store/weaviate-vector-store'],
	},
	{
		to: '/nodes/store_postgres',
		from: ['/nodes/vectordb_postgres', '/store/postgres-pgvector', '/store/postgres-pgvector/postgres-pgvector'],
	},
	{
		to: '/nodes/store_elasticsearch',
		from: ['/nodes/index_search', '/store/elasticsearch', '/store/elasticsearch/elasticsearch'],
	},
	{
		to: '/nodes/store_elasticsearch',
		from: ['/store/opensearch', '/store/opensearch/opensearch'],
	},
	{
		to: '/nodes/graph_arango',
		from: ['/nodes/db_arango'],
	},
	{
		to: '/nodes/graph_hydradb',
		from: ['/nodes/db_hydradb'],
	},
	{
		to: '/nodes/embedding_openai',
		from: ['/embedding/openai', '/embedding/openai/openai'],
	},
	{
		to: '/nodes/embedding_image',
		from: ['/embedding/images', '/embedding/images/images'],
	},
	{
		to: '/nodes/embedding_transformer',
		from: ['/embedding/transformer', '/embedding/transformer/transformer'],
	},
	{
		to: '/nodes/db_mysql',
		from: ['/database/mysql', '/database/mysql/mysql'],
	},
	{
		to: '/nodes/db_postgres',
		from: ['/database/postgres', '/database/postgres/postgres'],
	},
	{
		to: '/nodes/graph_neo4j',
		from: ['/nodes/db_neo4j', '/database/neo4j', '/database/neo4j/neo4j'],
	},
	{
		to: '/nodes/accessibility_describe',
		from: ['/image/accessibility-describe', '/image/accessibility-describe/accessibility-describe'],
	},
	{
		to: '/nodes/image_cleanup',
		from: ['/image/image-cleanup', '/image/image-cleanup/image-cleanup'],
	},
	{
		to: '/nodes/ocr',
		from: ['/image/image-ocr', '/image/image-ocr/image-ocr'],
	},
	{
		to: '/nodes/thumbnail',
		from: ['/image/image-thumbnail', '/image/image-thumbnail/image-thumbnail'],
	},
	{
		to: '/nodes/llm_vision_mistral',
		from: ['/image/mistral-vision', '/image/mistral-vision/mistral-vision'],
	},
	{
		to: '/nodes/llm_vision_ollama',
		from: ['/image/ollama-vision', '/image/ollama-vision/ollama-vision'],
	},
	{
		to: '/nodes/extract_data',
		from: ['/text/components-data-extractor', '/text/components-data-extractor/components-data-extractor'],
	},
	{
		to: '/nodes/dictionary',
		from: ['/text/dictionary', '/text/dictionary/dictionary'],
	},
	{
		to: '/nodes/ner',
		from: ['/text/named-entity-recognition', '/text/named-entity-recognition/named-entity-recognition'],
	},
	{
		to: '/nodes/prompt',
		from: ['/text/prompt', '/text/prompt/prompt'],
	},
	{
		to: '/nodes/question',
		from: ['/text/question', '/text/question/question'],
	},
	{
		to: '/nodes/anonymize',
		from: ['/text/text-anonymization', '/text/text-anonymization/text-anonymization'],
	},
	{
		to: '/nodes/summarization',
		from: ['/text/text-summarization-llm', '/text/text-summarization-llm/text-summarization-llm'],
	},
	{
		to: '/nodes/tool_bland_ai',
		from: ['/tools/bland-ai', '/tools/bland-ai/bland-ai'],
	},
	{
		to: '/nodes/tool_chartjs',
		from: ['/tools/chartjs', '/tools/chartjs/chartjs'],
	},
	{
		to: '/nodes/tool_firecrawl',
		from: ['/tools/firecrawl', '/tools/firecrawl/firecrawl'],
	},
	{
		to: '/nodes/tool_github',
		from: ['/tools/github', '/tools/github/github'],
	},
	{
		to: '/nodes/tool_http_request',
		from: ['/tools/http-request', '/tools/http-request/http-request'],
	},
	{
		to: '/nodes/tool_python',
		from: ['/tools/python', '/tools/python/python'],
	},
	{
		to: '/nodes/tool_mcp_client',
		from: ['/tools/mcp-client', '/tools/mcp-client/mcp-client'],
	},
	{
		to: '/nodes/audio_transcribe',
		from: ['/audio/audio-transcribe', '/audio/audio-transcribe/audio-transcribe'],
	},
	{
		to: '/nodes/twelvelabs',
		from: ['/video/twelvelabs', '/video/twelvelabs/twelvelabs'],
	},
	{
		to: '/nodes/frame_grabber',
		from: ['/video/video-frame-grabber', '/video/video-frame-grabber/video-frame-grabber'],
	},
	{
		to: '/nodes/reducto',
		from: ['/data/data-reducto', '/data/data-reducto/data-reducto'],
	},
	{
		to: '/nodes/llamaparse',
		from: ['/data/llamaparse-docs', '/data/llamaparse-docs/llamaparse-docs'],
	},
	{
		to: '/nodes/core',
		from: ['/data/parser', '/data/parser/parser'],
	},
	{
		to: '/nodes/core',
		from: ['/data/fingerprinter', '/data/fingerprinter/fingerprinter'],
	},
	{
		to: '/nodes/search_exa',
		from: ['/search/search-exa', '/search/search-exa/search-exa'],
	},
	{
		to: '/nodes/preprocessor_code',
		from: ['/preprocessor/code', '/preprocessor/code/code'],
	},
	{
		to: '/nodes/preprocessor_langchain',
		from: ['/preprocessor/general-text', '/preprocessor/general-text/general-text'],
	},
	{
		to: '/nodes/preprocessor_llm',
		from: ['/preprocessor/preprocessor-llm', '/preprocessor/preprocessor-llm/preprocessor-llm'],
	},
	{
		to: '/nodes/memory_internal',
		from: ['/memory/memory-internal', '/memory/memory-internal/memory-internal'],
	},
	{
		to: '/nodes/response',
		from: ['/infrastructure/response', '/infrastructure/response/response'],
	},
	{
		to: '/nodes/webhook',
		from: ['/source/web-hook', '/source/web-hook/web-hook'],
	},
	{
		to: '/nodes',
		from: ['/llm/vertexai-enterprise'],
	},
	{
		to: '/nodes',
		from: ['/llm/vertexai-enterprise/vertexai-enterprise'],
	},
	{
		to: '/nodes',
		from: ['/llm/vertexai-personal'],
	},
	{
		to: '/nodes',
		from: ['/llm/vertexai-personal/vertexai-personal'],
	},
	{
		to: '/nodes',
		from: ['/source/chat'],
	},
	{
		to: '/nodes',
		from: ['/source/chat/chat'],
	},
	{
		to: '/nodes',
		from: ['/source/drag-drop'],
	},
	{
		to: '/nodes',
		from: ['/source/drag-drop/drag-drop'],
	},
	{
		to: '/clients/typescript',
		from: ['/sdk/node-sdk'],
	},
	{
		to: '/clients/python',
		from: ['/sdk/python-sdk'],
	},
	{
		to: '/connect/mcp/http',
		from: ['/mcp_server/rocketride-mcp-server/rocketride-mcp-server', '/mcp_server/rocketride-mcp-server', '/connect/mcp'],
	},
	{
		to: '/clients/vscode',
		from: ['/vscode-extension/overview'],
	},
	{
		to: '/clients/vscode/installation',
		from: ['/vscode-extension/installation'],
	},
	{
		to: '/clients/vscode/usage',
		from: ['/vscode-extension/usage'],
	},
	{
		to: '/clients/typescript/data',
		from: ['/api/send-method/send-method'],
	},
	{
		to: '/clients/typescript/pipelines',
		from: ['/api/use-method/use-method'],
	},
	{
		to: '/clients/typescript/pipelines',
		from: ['/api/validate-method/validate-method'],
	},
	{
		to: '/clients/typescript/pipelines',
		from: ['/api/get-task-status-method/get-task-status-method'],
	},
	{
		to: '/clients/typescript/pipelines',
		from: ['/api/terminate-method/terminate-method'],
	},
	// Client-docs restructure (claude/tasks/client-docs-restructure): the TS
	// methods/* deep dives merged into the topical guides, and python's log.md
	// became logs.md alongside a TS twin.
	{
		to: '/clients/typescript/data',
		from: ['/clients/typescript/methods/send', '/develop/typescript/methods/send'],
	},
	{
		to: '/clients/typescript/pipelines',
		from: ['/clients/typescript/methods/use', '/clients/typescript/methods/deploy', '/clients/typescript/methods/get-task-status', '/clients/typescript/methods/terminate', '/clients/typescript/methods/validate', '/develop/typescript/methods/use', '/develop/typescript/methods/deploy', '/develop/typescript/methods/get-task-status', '/develop/typescript/methods/terminate', '/develop/typescript/methods/validate'],
	},
	{
		to: '/clients/typescript/logs',
		from: ['/clients/typescript/methods/log', '/develop/typescript/methods/log'],
	},
	{
		to: '/clients/typescript/database-sequelize',
		from: ['/clients/typescript/methods/database-sequelize', '/develop/typescript/methods/database-sequelize'],
	},
	{
		to: '/clients/python/logs',
		from: ['/clients/python/log', '/develop/python/log'],
	},
	{
		to: '/',
		from: ['/intro'],
	},
	{
		to: '/nodes',
		from: ['/nodes-overview'],
	},
	{
		to: '/clients/vscode',
		from: ['/ide-extensions/cursor', '/ide-extensions/windsurf'],
	},
	{
		to: '/nodes/llm_anthropic',
		from: ['/integrations/anthropic'],
	},
	{
		to: '/nodes/aparavi_aql',
		from: ['/integrations/aparavi-aql'],
	},
	{
		to: '/nodes/tool_firecrawl',
		from: ['/integrations/firecrawl'],
	},
	{
		to: '/nodes/graph_neo4j',
		from: ['/integrations/neo4j'],
	},
	{
		to: '/nodes/db_postgres',
		from: ['/integrations/postgres'],
	},
	{
		to: '/nodes/store_qdrant',
		from: ['/integrations/qdrant'],
	},
	{
		to: '/connect/websocket',
		from: ['/protocols/websocket/crash-reporting'],
	},
	{
		to: '/quickstart/ide-walkthrough',
		from: ['/evaluate/use-cases'],
	},
	{
		// IA restructure phase 1: page retired, pitch folded into the homepage.
		to: '/',
		from: ['/evaluate/why-rocketride'],
	},
	{
		to: '/operate/cloud',
		from: ['/cloud'],
	},
	{
		to: '/operate/self-hosting',
		from: ['/self-hosting'],
	},
	{
		to: '/support/troubleshooting',
		from: ['/troubleshooting'],
	},
	{
		to: '/reference/pipeline-reference',
		from: ['/pipeline-reference'],
	},
	{
		to: '/connect/cli',
		from: ['/cli'],
	},
	{
		to: '/reference/glossary',
		from: ['/glossary'],
	},
	// IA restructure phase 3 (claude/tasks/docs-ia-restructure/plan.md): the
	// journey-order spine renamed these routes; mounted subtrees are covered by
	// createRedirects below.
	{
		to: '/concepts',
		from: ['/evaluate/understanding'],
	},
	{
		to: '/support/security-policy',
		from: ['/evaluate/security'],
	},
	{
		to: '/operate/security',
		from: ['/concepts/security-model'],
	},
	{
		to: '/guides/performance',
		from: ['/concepts/performance'],
	},
	{
		to: '/guides/error-handling',
		from: ['/concepts/error-handling'],
	},
	{
		to: '/guides/advanced-agents',
		from: ['/concepts/advanced-agents'],
	},
	{
		to: '/guides/best-practices',
		from: ['/concepts/best-practices'],
	},
	{
		to: '/clients',
		from: ['/develop/clients'],
	},
	{
		to: '/guides/apps',
		from: ['/develop/apps'],
	},
	{
		to: '/connect/websocket',
		from: ['/protocols/websocket'],
	},
	{
		to: '/connect/websocket/observability',
		from: ['/protocols/websocket/observability'],
	},
	{
		to: '/connect/n8n',
		from: ['/integrations/n8n'],
	},
	{
		to: '/clients/vscode',
		from: ['/ide-extensions/overview'],
	},
	{
		to: '/support/troubleshooting',
		from: ['/operate/troubleshooting'],
	},
	{
		to: '/connect/cli',
		from: ['/reference/cli'],
	},
	{
		to: '/guides/apps',
		from: ['/guides/apps/reference'],
	},
	// Bare names agents guess from `provider` ids in a .pipe file, from the node
	// source tree, or from the SDK folder names. Each points at the page that
	// documents that provider.
	{
		to: '/nodes/response',
		from: ['/nodes/response_answers', '/nodes/response_audio', '/nodes/response_documents', '/nodes/response_hash', '/nodes/response_image', '/nodes/response_json', '/nodes/response_questions', '/nodes/response_table', '/nodes/response_text', '/nodes/response_video'],
	},
	{
		to: '/nodes/webhook/chat',
		from: ['/nodes/chat', '/nodes/ai_chat'],
	},
	{
		to: '/nodes/webhook/dropper',
		from: ['/nodes/dropper'],
	},
	{
		to: '/nodes/agent_rocketride',
		from: ['/nodes/agent', '/nodes/ai_agent'],
	},
	{
		to: '/nodes/llm_openai',
		from: ['/nodes/llm/llm_openai.md'],
	},
	{
		to: '/nodes/agent_rocketride',
		from: ['/nodes/agents/agent_rocketride.md'],
	},
	{
		to: '/clients/python',
		from: ['/developers/python-sdk'],
	},
	{
		to: '/clients/typescript',
		from: ['/developers/typescript-sdk', '/developers/node-sdk'],
	},
	// Bare old URLs whose new prefix has no index route (createRedirects below only
	// fires for paths that exist), or whose content moved to unpublished docs/development/.
	{
		to: '/connect/mcp/http',
		from: ['/protocols/mcp'],
	},
	{
		to: '/guides/apps/app-builder',
		from: ['/ide-extensions/vscode/appdev'],
	},
	{
		to: '/clients/vscode',
		from: ['/ide-extensions/vscode/webview-protocol'],
	},
];

// Mounted subtrees renamed by the IA restructure: for every page under a new
// prefix, emit the matching old-prefix URL as a redirect source. Covers the
// generated/mounted pages an exact list can't enumerate.
const MOVED_PREFIXES: Array<[oldPrefix: string, newPrefix: string]> = [
	['/develop/typescript', '/clients/typescript'],
	['/develop/python', '/clients/python'],
	['/ide-extensions/vscode', '/clients/vscode'],
	['/protocols/mcp', '/connect/mcp'],
];

// Node pages are staged under their category folder (build/docs-content/nodes/
// <category>/<name>) but served flat at /nodes/<name> through an injected slug.
// Agents guess the nested URL (/nodes/llm/llm_openai), so redirect it to the
// flat page. The map is read from the staged tree docs:gather wrote.
const NODES_CONTENT_DIR = path.join(process.env.ROCKETRIDE_DOCS_CONTENT || path.resolve(__dirname, 'content'), 'nodes');

function readNodeCategories(): Map<string, string> {
	const map = new Map<string, string>();
	let categories: fs.Dirent[] = [];
	try {
		categories = fs.readdirSync(NODES_CONTENT_DIR, { withFileTypes: true });
	} catch (err) {
		if ((err as NodeJS.ErrnoException).code === 'ENOENT') return map; // no staged node tree (a docs-only checkout)
		throw err;
	}
	for (const category of categories) {
		if (!category.isDirectory()) continue;
		for (const entry of fs.readdirSync(path.join(NODES_CONTENT_DIR, category.name), { withFileTypes: true })) {
			if (!entry.isDirectory() && !/\.mdx?$/.test(entry.name)) continue;
			const name = entry.isDirectory() ? entry.name : entry.name.replace(/\.mdx?$/, '');
			if (name.startsWith('_')) continue;
			map.set(name, category.name);
		}
	}
	return map;
}

const NODE_CATEGORIES = readNodeCategories();

function nestedNodeRedirects(existingPath: string): string[] {
	const m = /^\/nodes\/([^/]+)(\/[^/]+)?\/?$/.exec(existingPath);
	const category = m && NODE_CATEGORIES.get(m[1]);
	return category ? [`/nodes/${category}/${m[1]}${m[2] || ''}`] : [];
}

export function createRedirects(existingPath: string): string[] | undefined {
	const sources = MOVED_PREFIXES.filter(([, newPrefix]) => existingPath === newPrefix || existingPath.startsWith(`${newPrefix}/`)).map(([oldPrefix, newPrefix]) => oldPrefix + existingPath.slice(newPrefix.length));
	sources.push(...nestedNodeRedirects(existingPath));
	return sources.length ? sources : undefined;
}

export default redirects;
