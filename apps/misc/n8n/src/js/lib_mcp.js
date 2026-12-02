// ---- minimal MCP (streamable HTTP) client for clean-audio-mcp ----
const mcpCall = async (tool, args) => {
  const url = env('CLEAN_AUDIO_MCP_URL');
  const base = {
    Authorization: `Bearer ${env('CLEAN_AUDIO_MCP_TOKEN')}`,
    Accept: 'application/json, text/event-stream',
    'Content-Type': 'application/json',
  };
  const post = (body, session) => helpers.httpRequest({
    method: 'POST', url, body: JSON.stringify(body), json: false, returnFullResponse: true, timeout: 60000,
    headers: session ? { ...base, 'mcp-session-id': session, 'mcp-protocol-version': '2025-06-18' } : base,
  });
  const parse = (res) => {
    const raw = res.body;
    if (raw && typeof raw === 'object' && !Buffer.isBuffer(raw)) return raw;
    const text = Buffer.isBuffer(raw) ? raw.toString() : String(raw || '');
    if (text.trim().startsWith('{')) return JSON.parse(text);
    const events = text.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim()).filter(Boolean);
    for (const data of events.reverse()) {
      const msg = JSON.parse(data);
      if (msg.id !== undefined) return msg;
    }
    throw new Error('no JSON-RPC response from clean-audio-mcp');
  };
  const init = await post({ jsonrpc: '2.0', id: 1, method: 'initialize', params: {
    protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'n8n', version: '1' } } });
  const session = init.headers['mcp-session-id'];
  await post({ jsonrpc: '2.0', method: 'notifications/initialized' }, session);
  const msg = parse(await post({ jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name: tool, arguments: args } }, session));
  if (msg.error) throw new Error(msg.error.message || 'MCP error');
  const result = msg.result || {};
  const text = (result.content || []).map((c) => c.text || '').join('');
  if (result.isError) throw new Error(text || `${tool} failed`);
  let value = result.structuredContent !== undefined ? result.structuredContent : null;
  if (value && typeof value === 'object' && Object.keys(value).length === 1 && 'result' in value) value = value.result;
  if (value === null) {
    try { value = JSON.parse(text); } catch (e) { value = text; }
  }
  if (value && typeof value === 'object' && value.error) throw new Error(String(value.error));
  return value;
};
// FileBot writes under /output (the Media share); clean-audio mounts the
// same share at Plex's paths.
const LIBRARY_ROOTS = [
  ['/output/Movies/', '/movies/', 'movies'],
  ['/output/Documentaries (Movies)/', '/documentaries_movies/', 'movies'],
  ['/output/TV Shows/', '/tv/', 'tv'],
  ['/output/Documentaries (Series)/', '/documentaries_series/', 'tv'],
];
const toCleanAudioPath = (dest) => {
  for (const [from, to, kind] of LIBRARY_ROOTS) {
    if (String(dest).startsWith(from)) return { path: to + String(dest).slice(from.length), kind };
  }
  return null;
};
const titleOf = (path) => String(path).split('/').filter(Boolean).slice(-2, -1)[0] || String(path).split('/').pop();
// ---- end MCP client ----
