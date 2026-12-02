//@include lib_common
// IntelOwl: run the keyless IP analyzers and wait up to INTELOWL_WAIT_SECONDS.
const ip = $json.ip;
const token = env('INTELOWL_API_TOKEN');
const base = env('INTELOWL_URL');
const headers = { Authorization: `Token ${token}` };
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const finished = (status) => /^(reported|failed|killed)/.test(String(status));
const compact = (report) => {
  const text = JSON.stringify(report === undefined ? null : report);
  return text.length > 300 ? `${text.slice(0, 300)}...` : text;
};
let intelowl;
if (!token) {
  intelowl = { skipped: 'INTELOWL_API_TOKEN not set' };
} else {
  try {
    const job = await helpers.httpRequest({
      method: 'POST', url: `${base}/api/analyze_observable`, headers, json: true, timeout: 20000,
      body: {
        observable_name: ip, observable_classification: 'ip', tlp: 'AMBER',
        analyzers_requested: env('INTELOWL_ANALYZERS').split(',').map((s) => s.trim()).filter(Boolean),
      },
    });
    const deadline = Date.now() + Number(env('INTELOWL_WAIT_SECONDS', '45')) * 1000;
    let result = { status: job.status };
    while (!finished(result.status) && Date.now() < deadline) {
      await sleep(5000);
      result = await helpers.httpRequest({ url: `${base}/api/jobs/${job.job_id}`, headers, json: true, timeout: 15000 });
    }
    intelowl = finished(result.status)
      ? {
        job_id: job.job_id,
        status: result.status,
        reports: (result.analyzer_reports || [])
          .filter((r) => r.status === 'SUCCESS')
          .map((r) => ({ analyzer: r.name || r.config, report: compact(r.report) })),
      }
      : { job_id: job.job_id, status: result.status || 'pending', note: 'no result before the wait limit' };
  } catch (error) {
    intelowl = { error: errText(error) };
  }
}
return { json: { ...$json, intelowl } };
