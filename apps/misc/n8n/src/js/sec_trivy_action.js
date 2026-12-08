//@include lib_common
// Signed link (POST): leave an image out of the weekly digest for 30 days.
const state = $getWorkflowStaticData('global');
state.accepted = state.accepted || {};
const q = $json.query || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
if (q.a !== 'trivy_accept' || !q.repo) return reply(400, 'Rejected: unknown action');
const days = Number(env('TRIVY_ACCEPT_DAYS', '30'));
state.accepted[q.repo] = Date.now() + days * 86400000;
await lokiLog('n8n_security_actions', `action=trivy_accept repo=${q.repo} days=${days} via=link`);
return reply(200, `${q.repo} is left out of the Trivy digest for ${days} days`);
