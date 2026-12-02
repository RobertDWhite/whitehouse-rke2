//@include lib_common
// AMC failure/skip -> Matrix with a signed Retry link (removes the file from
// AMC's exclude list so the next AMC pass, within 5 minutes, tries again).
for (const { json } of $input.all()) {
  const name = json.source ? json.source.split('/').pop() : 'AMC run';
  const lines = [];
  if (json.event === 'skipped') {
    lines.push('Skipped: a file with that name is already in the library.');
    lines.push('Delete or rename the library copy first if this one should replace it, then retry.');
  } else if (json.event === 'run_failed') {
    lines.push('The AMC run failed without naming a file.');
  } else {
    lines.push('Failed to process.');
  }
  if (json.reason) lines.push(`Reason: ${json.reason}`);
  if (json.source) lines.push(`Source: ${json.source}`);
  if (json.tail && json.tail.length) lines.push('', ...json.tail);
  const actions = json.source && json.source.startsWith('/output/complete/')
    ? [{ action: 'http', label: 'Retry',
      url: actionUrl('media/action', { a: 'retry', path: json.source }) }]
    : [];
  actions.push({ action: 'view', label: 'FileBot', url: 'https://filebot.internal.white.fm' });
  await notify('MEDIA', {
    title: `FileBot ${json.event.replace('_', ' ')}: ${name}`.slice(0, 200),
    message: lines.join('\n').slice(0, 3500),
    priority: json.event === 'skipped' ? 3 : 4,
    tags: ['warning'],
    actions,
  });
}
return [{ json: { notified: $input.all().length } }];
