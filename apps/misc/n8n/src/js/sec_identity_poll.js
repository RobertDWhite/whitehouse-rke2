//@include lib_common
//@include lib_llm
// Every 5 minutes: new Headscale (tailnet) nodes, and Authentik events worth a
// human look: failed-login bursts, a login from a country/network the user has
// not used before, impersonation, password changes, and changes to users,
// groups, tokens and applications. First run records a baseline only.
const state = $getWorkflowStaticData('global');
for (const key of ['nodes', 'places', 'notified']) state[key] = state[key] || {};
const now = Date.now();
for (const [k, t] of Object.entries(state.notified)) if (now - t > 86400000) delete state.notified[k];
const out = [];
const llmLine = async (facts) => {
  const schema = { type: 'object', properties: { summary: { type: 'string' }, concern: { type: 'string', enum: ['low', 'medium', 'high'] } }, required: ['summary', 'concern'] };
  try {
    const a = await llmJson('You review one identity event from a home network (Authentik single sign-on or the Headscale tailnet). In two plain-text sentences (no markdown), say what happened and whether it looks like normal use or an attack (password spraying, stolen session, unknown device). Concern: low, medium or high.', facts, schema, 250);
    return { ...a, model: env('LLM_MODEL') };
  } catch (error) {
    return { summary: `Local model unavailable (${errText(error)}).`, concern: 'medium', model: 'fallback' };
  }
};

// ---- Headscale
if (env('HEADSCALE_API_KEY')) {
  try {
    const res = await helpers.httpRequest({ url: `${env('HEADSCALE_URL')}/api/v1/node`, json: true, timeout: 20000,
      headers: { Authorization: `Bearer ${env('HEADSCALE_API_KEY')}` } });
    const nodes = res.nodes || [];
    const baseline = !state.nodesBaselined;
    for (const n of nodes) {
      if (state.nodes[n.id]) continue;
      state.nodes[n.id] = { at: now, name: n.givenName || n.name };
      if (baseline) continue;
      const facts = { system: 'headscale', event: 'new node registered', name: n.givenName || n.name, user: n.user && n.user.name,
        register_method: n.registerMethod, ips: n.ipAddresses, created: n.createdAt, tags: n.tags };
      const a = await llmLine(facts);
      await notify('SECURITY', {
        title: `Tailnet: new node ${facts.name} (${facts.user || '?'})`,
        message: [a.summary, '', `Registered ${facts.created || '?'} via ${facts.register_method || '?'} · IPs ${(facts.ips || []).join(', ')}`, `Model: ${a.concern} (${a.model})`].join('\n'),
        priority: a.concern === 'high' ? 4 : 3,
        actions: [{ action: 'http', label: 'Expire node', url: actionUrl('security/identity', { a: 'hs_expire', id: n.id, n: String(facts.name).slice(0, 40) }) }],
      });
      out.push({ json: { headscale: n.id } });
    }
    state.nodesBaselined = state.nodesBaselined || new Date(now).toISOString();
  } catch (error) {
    console.log(`Headscale: ${errText(error)}`);
  }
}

// ---- Authentik
if (env('AUTHENTIK_TOKEN')) {
  try {
    const since = state.akSince || new Date(now - 10 * 60 * 1000).toISOString();
    const events = [];
    for (let page = 1; page <= 10; page += 1) {
      const res = await helpers.httpRequest({ url: `${env('AUTHENTIK_URL')}/api/v3/events/events/`, json: true, timeout: 30000,
        qs: { ordering: '-created', page_size: 100, page }, headers: { Authorization: `Bearer ${env('AUTHENTIK_TOKEN')}` } });
      const batch = (res.results || []).filter((e) => e.created > since);
      events.push(...batch);
      if (batch.length < (res.results || []).length || !(res.pagination && res.pagination.next)) break;
    }
    if (events.length) state.akSince = events.map((e) => e.created).sort().pop();
    else state.akSince = state.akSince || since;
    const firstRun = !state.akBaselined;
    state.akBaselined = state.akBaselined || new Date(now).toISOString();
    const findings = [];
    // Failed-login bursts per username + client IP.
    const failed = {};
    for (const e of events.filter((x) => x.action === 'login_failed')) {
      const u = (e.context && e.context.username) || (e.user && e.user.username) || '?';
      const k = `${u}|${e.client_ip}`;
      (failed[k] = failed[k] || { user: u, ip: e.client_ip, n: 0, geo: e.context && e.context.geo }).n += 1;
    }
    const threshold = Number(env('AUTHENTIK_FAILED_THRESHOLD', '5'));
    for (const f of Object.values(failed)) if (f.n >= threshold) findings.push({ key: `failed|${f.user}|${f.ip}`, title: `${f.n} failed logins for ${f.user} from ${f.ip}`, facts: { event: 'failed login burst', ...f } });
    for (const e of events) {
      const user = (e.user && e.user.username) || '?';
      const ctx = e.context || {};
      if (user === 'n8n-security') continue;
      if (e.action === 'login') {
        // Authentik has no GeoIP database here, so fall back to the /16 of the
        // client address when country/ASN are missing.
        const ip16 = String(e.client_ip || '').split('.').slice(0, 2).join('.');
        const place = ctx.geo || ctx.asn
          ? `${(ctx.geo && ctx.geo.country) || '?'}|${(ctx.asn && ctx.asn.asn) || '?'}`
          : `net ${ip16}.0.0/16`;
        const known = state.places[user] = state.places[user] || {};
        if (!known[place]) {
          known[place] = now;
          if (!firstRun && Object.keys(known).length > 1) findings.push({ key: `place|${user}|${place}`, pk: e.user && e.user.pk, user,
            title: `${user} signed in from a new place: ${(ctx.geo && [ctx.geo.city, ctx.geo.country].filter(Boolean).join(', ')) || place} (${(ctx.asn && ctx.asn.as_org) || e.client_ip})`,
            facts: { event: 'login from new country/network', user, ip: e.client_ip, geo: ctx.geo, asn: ctx.asn, known_places: Object.keys(known).length - 1 } });
        }
      } else if (['impersonation_started', 'password_set', 'suspicious_request', 'secret_rotate'].includes(e.action)
        || (/^model_(created|updated|deleted)$/.test(e.action) && ctx.model && /^(user|group|token|application|provider)/i.test(String(ctx.model.model_name || '')))) {
        findings.push({ key: `${e.pk}`, pk: e.user && e.user.pk, user, title: `Authentik: ${e.action.replace(/_/g, ' ')} by ${user}${ctx.model ? ` (${ctx.model.model_name} ${ctx.model.name || ''})` : ''}`,
          facts: { event: e.action, user, ip: e.client_ip, model: ctx.model, geo: ctx.geo } });
      }
    }
    const cap = Number(env('SEC_MAX_NOTIFICATIONS_PER_RUN', '5'));
    for (const f of findings.slice(0, cap)) {
      if (state.notified[f.key]) continue;
      const a = await llmLine(f.facts);
      const actions = f.pk ? [{ action: 'http', label: `Lock ${String(f.user).slice(0, 20)}`, url: actionUrl('security/identity', { a: 'ak_lock', pk: f.pk, u: f.user }) }] : [];
      await notify('SECURITY', { title: f.title, message: [a.summary, '', `Model: ${a.concern} (${a.model})`].join('\n'), priority: a.concern === 'high' ? 4 : 3, actions });
      state.notified[f.key] = now;
      out.push({ json: { authentik: f.key } });
    }
  } catch (error) {
    console.log(`Authentik: ${errText(error)}`);
  }
}
return out;
