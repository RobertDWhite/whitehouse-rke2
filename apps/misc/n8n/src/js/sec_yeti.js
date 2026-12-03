//@include lib_common
// Yeti: observables matching this IP and their tags.
const ip = $json.ip;
let yeti;
if (!env('YETI_API_KEY')) {
  yeti = { skipped: 'YETI_API_KEY not set' };
} else {
  try {
    const auth = await helpers.httpRequest({
      method: 'POST', url: `${env('YETI_URL')}/api/v2/auth/api-token`, json: true, timeout: 10000,
      headers: { 'x-yeti-apikey': env('YETI_API_KEY') },
    });
    const res = await helpers.httpRequest({
      method: 'POST', url: `${env('YETI_URL')}/api/v2/observables/search`, json: true, timeout: 15000,
      headers: { Authorization: `Bearer ${auth.access_token}` },
      // in__value is an exact match on the search view. A plain "value" is a
      // LIKE '%ip%' over every observable and takes minutes on ~650k IPs.
      body: { query: { in__value: [ip] }, count: 10, page: 0 },
    });
    const found = res.observables || [];
    const tags = new Set();
    for (const o of found) {
      const t = o.tags || {};
      (Array.isArray(t) ? t.map((x) => x.name || x) : Object.keys(t)).forEach((name) => tags.add(name));
    }
    yeti = { observables: res.total !== undefined ? res.total : found.length, tags: [...tags].slice(0, 10) };
  } catch (error) {
    yeti = { error: errText(error) };
  }
}
return { json: { ...$json, yeti } };
