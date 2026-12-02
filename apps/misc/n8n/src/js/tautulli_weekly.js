//@include lib_common
// Weekly Plex summary from Tautulli (last 7 days).
const api = (cmd, extra) => helpers.httpRequest({
  method: 'GET', json: true, timeout: 20000,
  url: `${env('TAUTULLI_URL')}/api/v2?apikey=${encodeURIComponent(env('TAUTULLI_KEY'))}&cmd=${cmd}${extra || ''}`,
});
const stats = ((await api('get_home_stats', '&time_range=7&stats_count=5&stats_type=plays')).response || {}).data || [];
const pick = (id) => (stats.find((s) => s.stat_id === id) || {}).rows || [];
const lines = [];
const movies = pick('top_movies');
const tv = pick('top_tv');
const users = pick('top_users');
const plays = (((await api('get_plays_by_date', '&time_range=7')).response || {}).data || {}).series || [];
const total = plays.reduce((sum, s) => sum + (s.data || []).reduce((a, b) => a + (b || 0), 0), 0);
lines.push(`${total} plays in the last 7 days.`);
if (movies.length) lines.push('', 'Top movies:', ...movies.map((r) => `• ${r.title}${r.year ? ` (${r.year})` : ''}: ${r.total_plays}`));
if (tv.length) lines.push('', 'Top shows:', ...tv.map((r) => `• ${r.grandparent_title || r.title}: ${r.total_plays}`));
if (users.length) lines.push('', 'Most active:', ...users.map((r) => `• ${r.friendly_name || r.user}: ${r.total_plays}`));
await notify('MEDIA', { title: 'Plex this week', message: lines.join('\n').slice(0, 3800), click: env('TAUTULLI_PUBLIC_URL') || undefined });
return [{ json: { total } }];
