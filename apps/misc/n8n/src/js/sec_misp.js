//@include lib_common
// MISP: events, tags and sightings that mention this IP.
const ip = $json.ip;
let misp;
if (!env('MISP_API_KEY')) {
  misp = { skipped: 'MISP_API_KEY not set' };
} else {
  try {
    const res = await helpers.httpRequest({
      method: 'POST', url: `${env('MISP_URL')}/attributes/restSearch`, json: true, timeout: 20000,
      skipSslCertificateValidation: true,
      headers: { Authorization: env('MISP_API_KEY'), Accept: 'application/json' },
      body: { returnFormat: 'json', value: ip, limit: 50, includeEventTags: true, includeSightings: true },
    });
    const attrs = (res.response && res.response.Attribute) || [];
    const events = {};
    const tags = new Set();
    let sightings = 0;
    for (const a of attrs) {
      if (a.Event) events[a.Event.id] = { id: a.Event.id, info: a.Event.info, date: a.Event.date };
      (a.Tag || []).forEach((t) => tags.add(t.name));
      sightings += (a.Sighting || []).length;
    }
    misp = {
      attributes: attrs.length,
      events: Object.values(events).slice(0, 5),
      tags: [...tags].slice(0, 10),
      sightings,
    };
  } catch (error) {
    misp = { error: errText(error) };
  }
}
return { json: { ...$json, misp } };
