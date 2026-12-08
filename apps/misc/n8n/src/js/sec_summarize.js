//@include lib_common
// Local LLM (qwen-flash on the GB10) writes a short assessment. Falls back to
// a rule-based line when the model is unavailable.
const facts = {
  ip: $json.ip,
  alerts: { sources: $json.sources, severities: $json.severities, hits: $json.hits, examples: $json.details },
  local_history: $json.history,
  whois: $json.rdap,
  misp: $json.misp,
  yeti: $json.yeti,
  intelowl: $json.intelowl,
};
const schema = {
  type: 'object',
  properties: {
    summary: { type: 'string' },
    recommendation: { type: 'string', enum: ['block', 'watch', 'ignore'] },
    confidence: { type: 'string', enum: ['low', 'medium', 'high'] },
  },
  required: ['summary', 'recommendation', 'confidence'],
};
let assessment;
try {
  const res = await helpers.httpRequest({
    method: 'POST', url: env('LLM_URL'), json: true, timeout: 90000,
    body: {
      model: env('LLM_MODEL'),
      temperature: 0.2,
      max_tokens: 400,
      chat_template_kwargs: { enable_thinking: false },
      response_format: { type: 'json_schema', json_schema: { name: 'assessment', schema } },
      messages: [
        { role: 'system', content: 'You are a security analyst for a home network. You get enrichment data for one external IP that triggered alerts. Sources: "UniFi IPS" = the gateway IPS dropped its packets; "CrowdSec" = a CrowdSec scenario fired on web traffic and CrowdSec banned it for 4 hours; "Edge scan" = it probed exploit paths or caused many 4xx responses on public websites reached through the Cloudflare tunnel; other names are host alerts. Write a two or three sentence plain-text assessment (no markdown) of what the IP is and what it did, based only on the evidence, and say when evidence is thin. A threat-intel analyzer that reports found/listed/malicious counts as a listing even if others do not. Then recommend block (drop all its traffic for 30 days), watch, or ignore.' },
        { role: 'user', content: JSON.stringify(facts) },
      ],
    },
  });
  assessment = JSON.parse(res.choices[0].message.content);
  assessment.model = env('LLM_MODEL');
} catch (error) {
  const bad = ($json.misp && $json.misp.attributes > 0) || ($json.yeti && $json.yeti.observables > 0);
  assessment = {
    summary: `Local model unavailable (${errText(error)}). ${$json.hits} alert event(s) from ${$json.sources.join(', ')}; ${bad ? 'known to threat intel' : 'no threat-intel matches'}.`,
    recommendation: bad ? 'block' : 'watch',
    confidence: 'low',
    model: 'fallback',
  };
}
return { json: { ...$json, assessment } };
