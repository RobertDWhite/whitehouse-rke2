// ---- Double Take client (DOUBLE_TAKE_URL; auth is off on the instance) ----
const dt = (method, path, body, extra) => helpers.httpRequest({
  method, url: `${env('DOUBLE_TAKE_URL')}/api${path}`, json: true, timeout: 20000, body, ...(extra || {}),
});
const faceResults = (match) => (match.response || []).flatMap((r) => r.results || []);
const cameraName = (c) => String(c || 'camera').replace(/_/g, ' ');
// ---- end Double Take client ----
