// ---- MISP attribute search for many values at once ----
const mispSearch = async (values, types, extra = {}) => {
  const hits = [];
  for (let i = 0; i < values.length; i += 200) {
    const res = await helpers.httpRequest({
      method: 'POST', url: `${env('MISP_URL')}/attributes/restSearch`, json: true, timeout: 60000,
      skipSslCertificateValidation: true,
      headers: { Authorization: env('MISP_API_KEY'), Accept: 'application/json' },
      body: { returnFormat: 'json', value: values.slice(i, i + 200), type: types, to_ids: 1, limit: 1000, includeEventTags: false, ...extra },
    });
    hits.push(...((res.response && res.response.Attribute) || []));
  }
  return hits.map((a) => ({ value: String(a.value).toLowerCase(), type: a.type, event: a.Event ? { id: a.Event.id, info: a.Event.info } : { id: a.event_id } }));
};
// ---- end MISP ----
