// ---- Home Assistant REST client (HA_URL / HA_TOKEN) ----
const ha = (method, path, body) => helpers.httpRequest({
  method, url: `${env('HA_URL')}${path}`, json: true, timeout: 20000, body,
  headers: { Authorization: `Bearer ${env('HA_TOKEN')}` },
});
const haTemplate = async (template) => ha('POST', '/api/template', { template });
// ---- end Home Assistant REST client ----
