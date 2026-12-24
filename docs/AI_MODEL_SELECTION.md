# Phase 4 — OpenAI model proposal (needs owner approval before any live call)

Researched 2026-12-22 from official OpenAI pages (fetched; two long guides were read partially, noted below). **Prices and ids change; none are hard-coded.** They are configuration (`config/llm_prices.json`, loaded by `llm prices import`) with an `as_of` date and source URL, and the app refuses to call a model whose price row is missing (fail closed). No key was requested and no API call was made.

Sources: [Models](https://developers.openai.com/api/docs/models) · [gpt-6-luna](https://developers.openai.com/api/docs/models/gpt-6-luna) · [gpt-6.2-sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol) · [gpt-6.3-astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) · [gpt-5.4-mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini) · [text-embedding-3-small](https://developers.openai.com/api/docs/models/text-embedding-3-small) · [Pricing](https://developers.openai.com/api/docs/pricing) · [Spend limits](https://developers.openai.com/api/docs/guides/spend-limits) · [Structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs) · [Reasoning](https://developers.openai.com/api/docs/guides/reasoning) · [Embeddings API](https://developers.openai.com/api/reference/resources/embeddings) · [Data controls](https://developers.openai.com/api/docs/guides/your-data) (data-controls facts below came from a search summary of that page, not a full read: verify before live use).

## Proposal
1. **Default investigation model: `gpt-6-luna`.** Standard price per 1M tokens: input $0.10, cached input $0.01, output $0.50 (prompts over 272K input tokens cost more: $0.20 / $0.02 / $0.75; irrelevant here, our input is capped far lower). Context 1,050,000, max output 128,000, `structured_outputs` listed, Responses and Chat Completions supported, reasoning effort none/low/medium(default)/high/xhigh/max. Card shows a "Latest" badge, no deprecation. Chosen because it is the cheapest current model that lists structured outputs, and our evidence-grounded task is small and heavily validated by code.
2. **Optional higher-capability model: `gpt-6.2-sol`** ($2 input / $0.10 cached / $10 output; same context and structured-output support; the API rejects reasoning effort `none`; default effort not stated on its card, so we always set effort explicitly). About 20x Luna's list price, so it is never selected automatically: it needs an explicit configuration change and still passes the same budget gate. `gpt-6.3-astra` ($8 / $40) is the model the structured-outputs guide recommends for new projects, but at 80x Luna's input price it does not fit a $1/day budget, so it is not proposed.
3. **Embedding model: `text-embedding-3-small`** ($0.02 per 1M tokens; default 1536 dimensions; max 8,192 tokens per input; up to 2,048 inputs and 300,000 tokens per request; `dimensions` is optional with minimum 1, upper bound not stated on the pages read). The schema fixes `vector(1536)`; changing model or dimensions is a migration plus re-embed, and each chunk records its model and dimensions. `text-embedding-3-large` ($0.13, 3072 dims) is not proposed: 6.5x the cost for a corpus of a few hundred small chunks.

Fallback if Luna proves unsuitable on a live check: `gpt-5.4-mini` ($0.75 / $4.50, structured outputs listed, active). `gpt-5.4-nano` is marked Deprecated on its card and is not used.

## Comparison
| | gpt-6-luna | gpt-6.2-sol | gpt-5.4-mini | text-embedding-3-small |
|---|---|---|---|---|
| input / cached / output per 1M | 0.10 / 0.01 / 0.50 | 2 / 0.10 / 10 | 0.75 / 0.075 / 4.50 | 0.02 / n.a. |
| context / max output | 1.05M / 128K | 1.05M / 128K | 400K / 128K | 8,192 per input |
| structured outputs | listed | listed | listed | n.a. |
| reasoning | yes, default medium | yes, `none` rejected | yes, default none | n.a. |
| notes | latest, cheapest | latest | older generation | 1536 dims default |

## Cost implications (computed from list prices above, not measured, not billed amounts)
Worst case per call is what the budget reserves: `max_input_tokens x input price + max_output_tokens x output price` (output includes reasoning tokens, which the Reasoning guide says are billed as output tokens). With the default caps in `docs/PHASE4_CONTRACT.md` (16,000 in, 16,000 out) that is about $0.0096 on Luna and about $0.19 on Sol per call. At a $1 daily budget that is on the order of 100 Luna calls or 5 Sol calls in the worst case; typical calls will cost less. Actual latency and token use are **unmeasured** until the approved live evaluation.

## Facts that shape the design
- **Spend limits are not exact and are not the primary control.** OpenAI documents spend alerts (no cap) and hard limits at organization, project and key level (HTTP 429 when exceeded, with distinct error codes), and states enforcement "is not instantaneous, so recorded spend can slightly exceed the configured amount". Older help text and community posts said project budgets were notification-only, so the provider-side limit is defence in depth only. The **application ledger is the authoritative control** and reserves worst-case cost before every call. Owner action before live use: create a dedicated project and key, enable "Enforce a hard limit" at a low value, and verify it in the dashboard.
- **Reasoning tokens** count toward billed output tokens; `max_output_tokens` (Responses API) caps visible plus reasoning tokens; a capped response returns status `incomplete` with reason `max_output_tokens`. Usage fields: `usage.input_tokens`, `usage.input_tokens_details.cached_tokens`, `usage.output_tokens`, `usage.output_tokens_details.reasoning_tokens`.
- **Structured outputs** (strict JSON Schema): root must be an object, all fields required (optional as nullable), `additionalProperties: false` on every object, no `allOf/not/if/then/else`, limited nesting and size. Refusals arrive as a refusal content part. We validate again server side regardless.
- **Data handling (verify before live use):** per the data-controls page summary, API data is not used for training by default and abuse-monitoring logs are kept up to 30 days; Zero Data Retention needs OpenAI approval. We send `store: false` and only sanitized, allowlisted evidence.
- **Unverified:** price staleness (pages carry no date), actual latency, whether Luna honors low reasoning effort well on this task, exact `dimensions` upper bound, rate-limit tier of the owner's account.

---

# Second verification pass (2026-12-22, after Phase 4 implementation)

Method: a fetch agent re-read the official developers.openai.com pages (models, each model page, pricing, embeddings guide and reference, structured-outputs guide, Responses reference, your-data, spend-limits, rate-limits, ChatGPT-credits). Items the agent marked as summaries of a page section (not verbatim) are marked "summary" below. **No API call was made**; the models list endpoint needs a key, so "the id is accepted by the API" is **documented but not call-verified**: the first live step (below) is a ~1-cent smoke call that proves it.

## Exact identifiers (each page's "Model ID" line; code samples exist for `gpt-6.3-astra` (structured-outputs guide) and `gpt-6-luna` (rate-limits and embeddings guides) only)
`gpt-6-luna`, `gpt-6.2-sol`, `gpt-6.3-astra`, `gpt-5.4-mini` (dated snapshot `gpt-5.4-mini-2026-03-17`), `gpt-5.6-luna`, `gpt-5.6-sol` (alias `gpt-5.6`), `text-embedding-3-small`, `text-embedding-3-large`. The GPT-6 models and gpt-5.6-* list only the undated alias (no pinned snapshot): behavior can change under the same id, so every evaluation records the date and response `model` string.

## Verified facts per model (USD per 1M tokens: input / cached input / output)
| model | price | context / max input / max output | structured outputs | reasoning effort | notes |
|---|---|---|---|---|---|
| gpt-6-luna | 0.10 / 0.01 / 0.50 | 1.05M / 922K / 128K | listed | none, low, medium (default), high, xhigh, max | "Latest"; Responses + Chat Completions; 2x input / 1.5x output above 272K input |
| gpt-6.2-sol | 2 / 0.10 / 10 | 1.05M / 922K / 128K | listed | low...max; `none` rejected; default not stated | "Latest" |
| gpt-6.3-astra | 8 / 0.40 / 40 | 1.05M / 922K / 128K | listed | low...max; default not stated | "Latest"; the docs' flagship and the structured-outputs guide's "start with" model; too expensive for this budget |
| gpt-5.4-mini | 0.75 / 0.075 / 4.50 | 400K / 272K / 128K | listed | none (default), low...xhigh | no status label; not on the deprecated list |
| gpt-5.6-luna | 0.20 / 0.02 / 1.20 | 1.05M / 922K / 128K | listed | none...max, default medium | not deprecated; twice Luna-6's input price |
| gpt-5.6-sol | 5 / 0.50 / 30 | 1.05M / 922K / 128K | listed | none...max, default medium | not deprecated |

The models page says: use GPT-6.3 Astra if unsure where to start; "GPT-6.2 Sol to balance intelligence and cost, or GPT-6 Luna for cost-sensitive, high-volume workloads". **No page calls any model the cheapest suitable one for structured JSON; "cost-efficient default" is our judgment from the price and feature columns.** The price/feature table in `config/llm_prices.json` matches these pages exactly (checked 2026-12-22).

Embeddings: `text-embedding-3-small` $0.02, default 1536 dimensions; `text-embedding-3-large` $0.13, default 3072; the `dimensions` parameter is supported (minimum 1; no maximum stated on the page); 8,192 tokens per input; 1 to 2,048 inputs and 300,000 tokens per request. No newer embedding model is listed (`text-embedding-ada-002`, $0.10, is still listed).

## Recommendation (unchanged by verification)
1. **Default investigation model: `gpt-6-luna`.** Lowest price among current models that list structured outputs. Risk: it is the most "efficient" tier, so reasoning quality on ambiguous evidence is the thing the live evaluation must measure; fallback `gpt-5.4-mini` (7.5x the input price) or `gpt-6.2-sol`.
2. **Optional higher-capability model: `gpt-6.2-sol`**, 20x Luna's price, never auto-selected, used only for an explicit operator choice or the small comparison arm of the evaluation.
3. **Embedding model: `text-embedding-3-small`** (1536 dimensions matches the `vector(1536)` column).

## Structured outputs (guide; the schema-subset paragraph is a summary)
Request path in the Responses API: `text.format = {type: "json_schema", name, schema, strict: true}` (strict defaults to false in the reference, so it must be set; the client sets it). Root must be an object; all properties required (optional = nullable); `additionalProperties: false` on every object; unsupported: `allOf`, `not`, `dependentRequired`, `dependentSchemas`, `if/then/else`; at most 5,000 properties and 10 nesting levels. A refusal is an output content item of type `refusal`; truncation shows as `status: incomplete` with `incomplete_details.reason: max_output_tokens`. Both are mapped to typed errors in the client.

## Responses API fields the client uses
`max_output_tokens` (integer, **minimum 16**, counts visible plus reasoning tokens), `reasoning.effort` (default `medium`; accepted values vary by model, so our configured effort `low` is valid for Luna, Sol and mini), `store` (**default true**: the client always sends `false`), usage fields `input_tokens`, `input_tokens_details.cached_tokens`, `output_tokens`, `output_tokens_details.reasoning_tokens` (summary).

## Data retention and handling
API data is not used to train OpenAI models unless the customer opts in. Abuse-monitoring logs are kept up to 30 days by default. Zero Data Retention needs prior OpenAI approval (sales); with it `store` is treated as false. `/v1/responses`, `/v1/embeddings` and `/v1/chat/completions` are ZDR-eligible; files, batches and conversations are not (we use none of those). With `store: true` (the Responses default) responses are retained 30 days, which is why the client sends `store: false`. Implication for the evaluation: sanitized synthetic data only, accepting up-to-30-day provider-side abuse-monitoring retention.

## Availability / gating
No page in this pass states an organization-verification or usage-tier requirement for these models. The gpt-5.6-luna page says a rate-limit entry for your tier "does not confirm model access", and the rate-limits page says model access and rate limits are separate. So access is **unconfirmed until the smoke call**. Rate limits depend on the usage tier (tier thresholds are by cumulative purchases) and per-model RPM/TPM tables.

## Spend controls (what to rely on)
Alerts only notify. Hard limits exist at organization, project and key scope and return HTTP 429 with `organization_spend_limit_exceeded`, `project_spend_limit_exceeded` or `api_key_spend_limit_exceeded`; the page states enforcement "is not instantaneous, so recorded spend can slightly exceed the configured amount". A separate tier-based approved usage limit returns `organization_usage_limit_exceeded`. Exhausted prepaid credits return 429 `credit_balance_exhausted`. **Not found on the pages read:** whether purchased credits expire, and the auto-recharge defaults (the page about promotional ChatGPT credits says unused ones expire at the end of the billing cycle, which is a different product); **the owner should check the expiry and auto-recharge settings of the existing 300 USD credits in the billing dashboard before the evaluation and turn auto-recharge off.** Batch and Flex are priced at 50% of Standard (not used here).
