//@include lib_common
// Dry run still not finished after CLEAN_AUDIO_MAX_POLLS checks.
await notify('MEDIA', {
  title: `Clean audio still ${$json.status}: ${$json.title}`, priority: 2, tags: ['hourglass'],
  message: `Stopped following job ${$json.job_id} after ${$json.polls} checks. Clean-audio still posts the result to the Matrix Media room.`,
});
return { json: { job_id: $json.job_id, gave_up: true } };
