// ---- local LLM (qwen-flash on the GB10): structured JSON output ----
// Returns the parsed object, or throws so the caller can fall back to a rule.
const llmJson = async (system, facts, schema, maxTokens = 500) => {
  const res = await helpers.httpRequest({
    method: 'POST', url: env('LLM_URL'), json: true, timeout: 90000,
    body: {
      model: env('LLM_MODEL'),
      temperature: 0.2,
      max_tokens: maxTokens,
      chat_template_kwargs: { enable_thinking: false },
      response_format: { type: 'json_schema', json_schema: { name: 'assessment', schema } },
      messages: [
        { role: 'system', content: system },
        { role: 'user', content: JSON.stringify(facts) },
      ],
    },
  });
  return JSON.parse(res.choices[0].message.content);
};
// ---- end local LLM ----
