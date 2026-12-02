//@include lib_common
//@include lib_mcp
// New library file -> clean-audio dry run (transcribe + report, writes nothing).
const mode = env('CLEAN_AUDIO_ON_IMPORT', 'movies');
const out = [];
for (const { json } of $input.all()) {
  const target = toCleanAudioPath(json.dest);
  if (!target || !/\.(mkv|mp4|m4v|avi|mov|ts|webm)$/i.test(target.path)) continue;
  if (mode === 'off' || (mode === 'movies' && target.kind !== 'movies')) continue;
  try {
    const job = await mcpCall('clean_start', { path: target.path, dry_run: true });
    out.push({ json: { path: target.path, title: titleOf(target.path), job_id: job.job_id, polls: 0 } });
  } catch (error) {
    // e.g. a job is already queued for this file; nothing to follow.
    console.log(`clean_start for ${target.path} failed: ${errText(error)}`);
  }
}
return out;
