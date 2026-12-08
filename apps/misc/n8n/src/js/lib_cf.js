// ---- Cloudflare edge block (optional) ----
// Public sites are reached through the Cloudflare tunnel, which the UniFi
// firewall never sees. With CLOUDFLARE_FIREWALL_TOKEN (Account Firewall Access
// Rules: Edit) and CLOUDFLARE_ACCOUNT_ID set, Block also adds an account-wide
// Cloudflare IP access rule, and Undo/expiry remove it.
const cfConfigured = () => Boolean(env('CLOUDFLARE_FIREWALL_TOKEN') && env('CLOUDFLARE_ACCOUNT_ID'));
const cfRules = () => `https://api.cloudflare.com/client/v4/accounts/${env('CLOUDFLARE_ACCOUNT_ID')}/firewall/access_rules/rules`;
const cfHeaders = () => ({ Authorization: `Bearer ${env('CLOUDFLARE_FIREWALL_TOKEN')}` });
const cfBlock = async (ip, note) => {
  const res = await helpers.httpRequest({
    method: 'POST', url: cfRules(), json: true, timeout: 20000, headers: cfHeaders(),
    body: { mode: 'block', configuration: { target: 'ip', value: ip }, notes: note },
  });
  if (!res || !res.success) throw new Error(`Cloudflare: ${JSON.stringify((res && res.errors) || res).slice(0, 200)}`);
  return res.result.id;
};
const cfUnblock = async (ruleId) => {
  if (!ruleId) return;
  await helpers.httpRequest({ method: 'DELETE', url: `${cfRules()}/${ruleId}`, json: true, timeout: 20000, headers: cfHeaders() });
};
// ---- end Cloudflare ----
