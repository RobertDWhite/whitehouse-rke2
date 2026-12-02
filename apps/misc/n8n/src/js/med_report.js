//@include lib_common
//@include lib_mcp
// Dry run finished -> Matrix with the hit summary and a signed "Write clean audio" link.
let message;
let actions = [];
let title = `Clean audio report: ${$json.title}`;
let priority = 3;
if ($json.status !== 'done' && $json.status !== 'finished' && $json.status !== 'completed') {
  title = `Clean audio dry run ${$json.status}: ${$json.title}`;
  message = $json.error || `Job ${$json.job_id} ended with status ${$json.status}.`;
  priority = 4;
} else {
  let report = {};
  try {
    report = await mcpCall('clean_report', { job_id: $json.job_id, limit: 300 });
  } catch (error) {
    report = { summary: `Report unavailable: ${errText(error)}` };
  }
  const result = report.result || report;
  const hits = Array.isArray(result.hits) ? result.hits : [];
  const words = {};
  hits.forEach((h) => { const w = String(h.word || h.text || '').toLowerCase(); if (w) words[w] = (words[w] || 0) + 1; });
  const top = Object.entries(words).sort((a, b) => b[1] - a[1]).slice(0, 6).map(([w, n]) => `${w} ×${n}`).join(', ');
  const unresolved = (result.unresolved_subtitle_cues || []).length;
  message = [
    $json.summary || `${result.hits_total !== undefined ? result.hits_total : hits.length} hit(s)`,
    top && !$json.summary ? `Most frequent: ${top}` : null,
    unresolved ? `${unresolved} subtitle cue(s) need a manual look (clean_report job_id=${$json.job_id}).` : null,
    `Job ${$json.job_id}`,
  ].filter(Boolean).join('\n');
  actions = [{ action: 'http', label: 'Write clean audio',
      url: actionUrl('media/action', { a: 'write', path: $json.path }) }];
}
await notify('MEDIA', { title, message: message.slice(0, 3500), priority, tags: ['mute'], actions });
return { json: { path: $json.path, job_id: $json.job_id, status: $json.status, notified: true } };
