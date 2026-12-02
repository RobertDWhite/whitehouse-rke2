//@include lib_common
//@include lib_mcp
// Phone button -> verify the signed link, then retry FileBot or write clean audio.
const q = $json.query || {};
const reply = (status, message) => ({ json: { status, message, html: page(status < 300 ? 'Done' : 'Not done', message) } });
const problem = verifySigned(q);
if (problem) return reply(403, `Rejected: ${problem}`);
const path = String(q.path || '');
if (q.a === 'retry') {
  if (!path.startsWith('/output/complete/') || path.includes('/../')) return reply(400, 'Rejected: path outside the AMC input folder');
  try {
    const res = await helpers.httpRequest({
      method: 'POST', url: `${env('FILEBOT_WATCH_URL')}/retry`, json: true, timeout: 15000,
      headers: { Authorization: `Bearer ${env('FILEBOT_WATCH_TOKEN')}` }, body: { path },
    });
    const msg = res.removed
      ? 'Removed from the AMC exclude list; FileBot retries it on its next pass (within 5 minutes).'
      : 'It was not on the exclude list; FileBot will pick it up on its next pass if it is still in the input folder.';
    await notify('MEDIA', { outcome: true, title: `Retrying ${path.split('/').pop()}`.slice(0, 200), priority: 2, tags: ['repeat'], message: msg });
    return reply(200, msg);
  } catch (error) {
    return reply(502, `Retry failed: ${errText(error)}`);
  }
}
if (q.a === 'write') {
  try {
    const job = await mcpCall('clean_start', { path, dry_run: false });
    const msg = `Clean audio queued (job ${job.job_id}). Clean-audio posts to the Matrix Media room when it is written.`;
    await notify('MEDIA', { outcome: true, title: `Writing clean audio: ${titleOf(path)}`, priority: 2, tags: ['mute'], message: msg });
    return reply(200, msg);
  } catch (error) {
    return reply(502, `clean_start failed: ${errText(error)}`);
  }
}
return reply(400, 'Rejected: unknown action');
