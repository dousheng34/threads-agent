# Optional OpenAI routing

By default `bot.claude` still uses Anthropic. To switch a worker, set
`OPENAI_CONTENT_ACCOUNTS=demo,another` (example names), `OPENAI_MODEL=gpt-4.1-mini`
and inject `OPENAI_API_KEY` through the worker's secret manager. Restart the worker.
Names match `ACCOUNT` exactly, trimming whitespace around list entries only.
Remove a name and restart to restore Claude for that worker.

The switch applies to every call through `bot.claude`, including background tasks,
text and base64 images. These inputs go to OpenAI's Responses API with `store: false`.
Choose a model supporting the required inputs. Fast calls use the same model;
Anthropic cache and thinking flags don't apply. Missing configuration or API errors
raise rather than trying Claude. Refused or incomplete responses yield no text.

Only explicit HTTP 429 and 503 responses get one retry, after a 12-second cooldown
and a fresh budget check. Authentication errors, timeouts, and connection failures
are not replayed. The caller's timeout applies per attempt.

Listed GPT-5 models (including dated snapshots) request low reasoning effort and
add 1,024 tokens to the output limit because reasoning shares the text allowance.
The ledger uses reported output including reasoning, not the expanded limit.

Both providers share `CLAUDE_DAILY_BUDGET_USD`, `CLAUDE_MONTHLY_BUDGET_USD` and
`CLAUDE_ECONOMY_RATIO`. Economy skips low-priority calls; a cap blocks all priorities.
The existing ledger shows `openai:<model>` with cached inputs separated from other
inputs. Costs are estimates, not invoice totals or hard reservations. Check standard
rates against https://openai.com/api/pricing/ before rollout. For models outside
`openai_provider.py`'s table, or to override rates, set `OPENAI_USD_PER_MILLION`
to three positive USD prices: uncached input, cached input, output (for example
`0.40,0.10,1.60` for GPT-4.1 mini). Unknown models without rates fail before sending.
