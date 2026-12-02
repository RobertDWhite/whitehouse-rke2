//@include lib_common
//@include lib_ha
// Weekly: devices with unavailable entities and batteries below
// HA_BATTERY_LOW_PERCENT, compared with last week.
const low = Number(env('HA_BATTERY_LOW_PERCENT', '20'));
const tpl = `{% set ns = namespace(dev=[], bat=[]) %}
{% for s in states if s.state == 'unavailable' and s.domain not in ['button','scene','event','update','automation','script','input_button'] %}
{% set ns.dev = ns.dev + [device_attr(s.entity_id, 'name_by_user') or device_attr(s.entity_id, 'name') or s.name] %}
{% endfor %}
{% for s in states.sensor if s.attributes.device_class == 'battery' and s.state | is_number and s.state | float < ${low} %}
{% set ns.bat = ns.bat + [[device_attr(s.entity_id, 'name_by_user') or device_attr(s.entity_id, 'name') or s.name, s.state | float | round(0)]] %}
{% endfor %}
{{ {'unavailable': ns.dev | unique | list, 'battery': ns.bat} | tojson }}`;
const raw = await haTemplate(tpl);
const data = typeof raw === 'string' ? JSON.parse(raw) : raw;
const state = $getWorkflowStaticData('global');
const first = !Array.isArray(state.lastUnavailable);
const before = new Set(state.lastUnavailable || []);
const unavailable = (data.unavailable || []).filter(Boolean).sort();
// The first run is the baseline: nothing counts as new.
const added = first ? [] : unavailable.filter((d) => !before.has(d));
const fixed = [...before].filter((d) => !unavailable.includes(d));
state.lastUnavailable = unavailable;
const battery = (data.battery || []).sort((a, b) => a[1] - b[1]);
const lines = [];
lines.push(`${unavailable.length} devices with unavailable entities${added.length ? ` (${added.length} new this week)` : ''}.`);
if (added.length) lines.push('New:', ...added.slice(0, 20).map((d) => `• ${d}`));
if (fixed.length) lines.push(`Back since last week: ${fixed.slice(0, 15).join(', ')}`);
const still = first ? unavailable : unavailable.filter((d) => before.has(d));
if (still.length) lines.push(`${first ? 'Unavailable (first report, baseline)' : 'Still unavailable'}: ${still.slice(0, 40).join(', ')}${still.length > 40 ? ` and ${still.length - 40} more` : ''}`);
lines.push('', battery.length ? `Batteries below ${low}%:` : `No batteries below ${low}%.`, ...battery.slice(0, 25).map(([n, v]) => `• ${n}: ${v}%`));
await notify('SERVER', { title: 'Home Assistant weekly device health', message: lines.join('\n').slice(0, 3800), click: env('HA_URL') });
return [{ json: { unavailable: unavailable.length, battery: battery.length } }];
