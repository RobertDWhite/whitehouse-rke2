//@include lib_common
//@include lib_mcp
// Poll the dry-run job; "next" routes to report, wait again, or give up.
const polls = Number($json.polls || 0) + 1;
let status = 'unknown';
let error = null;
let summary = null;
try {
  const res = await mcpCall('clean_status', { job_id: $json.job_id });
  const job = res.job || (Array.isArray(res.jobs) ? res.jobs.find((j) => j.id === $json.job_id) : res) || {};
  status = job.status || 'unknown';
  error = job.error || null;
  summary = (job.result && job.result.summary) || null;
} catch (e) {
  error = errText(e);
}
const done = ['done', 'finished', 'completed', 'failed', 'cancelled'].includes(status);
const next = done ? 'report' : polls >= Number(env('CLEAN_AUDIO_MAX_POLLS', '80')) ? 'give_up' : 'wait';
return { json: { ...$json, polls, status, error, summary, next } };
