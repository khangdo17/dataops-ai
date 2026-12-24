# Live evaluation runbook (owner)

Status: **the runner exists and is tested with fake providers only. No OpenAI request has ever been made by this project.** Nothing below happens until you run it yourself. Never paste an API key into a Claude conversation, a file, an issue or CI: the key lives only in your own shell environment.

Data sent to OpenAI is the repository's own **synthetic** corpus and cases (`knowledge/**`, `eval/synthetic_history/`, `eval/cases/`, `eval/final2/`). OpenAI keeps abuse-monitoring logs for up to 30 days (`docs/AI_MODEL_SELECTION.md`); that is acceptable only because nothing real is sent. Do not point this at real incidents.

## 1. Create a dedicated OpenAI project and a restricted key
1. In the OpenAI dashboard create a **new project** used only for this evaluation (for example `dataops-ai-eval`). Do not reuse a project that serves anything else.
2. In that project's limits set a **hard monthly budget of 3 USD** and an email alert at 1 USD. Provider limits are *not instantaneous* and are a backstop; the application-side limits below are the primary control.
3. Create a **project API key with restricted permissions**: only *Model capabilities → Responses (write)* and *Embeddings (write)*; everything else "None". Give it a name with an expiry reminder (for example `dataops-eval-2026-12`).
4. Open Billing and check, in your own account: **do prepaid credits expire** (the plan assumes a credit balance; expiry is not documented on the pages I could read), whether **auto-recharge is OFF**, and the balance. Turn auto-recharge off.
5. Confirm the models exist for your project under *Limits* / *Models* (`gpt-6-luna`, `gpt-6.2-sol`, `text-embedding-3-small`). Availability and request compatibility are verified **only** by the smoke test in step 4; the runner never substitutes another model if one is rejected.

## 2. Configure your local shell (key stays in the shell)
```bash
cd dataops-ai
docker compose up -d db --wait           # local Postgres only; no cloud resource
cd backend
export DATABASE_URL=postgresql+psycopg://dataops:dataops_local_dev_only@localhost:5432/dataops
uv run alembic upgrade head
uv run python -m dataops_ai.cli kb index --offline --synthetic   # knowledge base (offline vectors)

export INTELLIGENCE_ENABLED=true
export LLM_PROVIDER=openai
export LLM_LIVE_ENABLED=true
export LLM_MODEL_INVESTIGATION=gpt-6-luna          # default arm
export LLM_MODEL_INVESTIGATION_ALT=gpt-6.2-sol     # optional comparison arm
export LLM_MODEL_EMBEDDING=text-embedding-3-small
read -rs OPENAI_API_KEY && export OPENAI_API_KEY    # type/paste the key at the hidden prompt
```
Then set the budgets (these live in the database and are enforced before every request):
```bash
uv run python -m dataops_ai.cli llm prices import                 # review config/llm_prices.json first (prices go stale)
uv run python -m dataops_ai.cli llm prices list
uv run python -m dataops_ai.cli llm settings set --daily-budget-usd 1 --monthly-budget-usd 15 --eval-budget-usd 3
uv run python -m dataops_ai.cli llm settings show
```

## 3. Look before you spend (no key needed, no request, nothing written)
```bash
uv run python -m dataops_ai.cli eval live --plan --include-comparison
uv run python -m dataops_ai.cli eval live --rehearsal --run-name rehearsal-1     # offline end-to-end, cost 0
```
`--plan` prints requests per phase and the **worst-case cost** computed with the same arithmetic as the reservation (every input token uncached, output at the cap). As of 2026-12-22 list prices and the current corpus it printed about **0.48 USD** for everything including the comparison (about 0.15 USD default-model generation, 0.33 USD comparison), **0.96 USD** if every item were sent twice. Expected actual cost is much lower. The evaluation cap is 3 USD.

## 4. Smoke test (2 requests, a fraction of a cent) — a separate run
```bash
uv run python -m dataops_ai.cli eval live --smoke --i-approve-live-spend
```
One embedding request (`smoke test`) and one chat request with a trivial strict schema (`max_output_tokens` 300). It proves: the model ids are accepted, the key works, usage fields parse, and the ledger settles a real cost. **If it stops or the output is not `{"ok": true}`, do not continue; report the exact error.** Check `llm usage list` afterwards: both rows should be `settled`.

## 5. The evaluation (default model first)
```bash
uv run python -m dataops_ai.cli eval live --i-approve-live-spend --run-name live-eval-1
```
Phases, in order: index embeddings, query embeddings, generation on the 42 scenario cases with the default model (6 abstention cases are answered by the sufficiency gate with no request). Add `--include-comparison` (only meaningful with a run that has not started) to append 4 cases for `gpt-6.2-sol`; they start only after **every** default-model item is done or skipped.
Options: `--max-requests N` (default 200), `--max-usd X` (default 3, per run), `--chat-model ID`, `--comparison-model ID`, `--max-input-tokens` (12000), `--max-output-tokens` (8000, includes reasoning). Changing any of them after the run was created is refused.

Results: `eval/live_results/<run-name>.json` (synthetic content only), plus the console summary and `eval live-status`.

## 6. Pause, resume, interruption, uncertain charges
- **Resume** = run the same command again. Finished items are never sent again; the unique key (`run`, `item`) makes a second row impossible.
- **Daily limit reached**: the run **pauses** and prints `resume after <next UTC midnight>`. Run the same command after that time; it continues without duplicates. (Exit code 3.) If you raise the daily limit instead, resume works at once because the pause time only prevents *early* resumes.
- **Monthly / evaluation / run cap, request cap, a provider spend-limit error, two consecutive transport failures, a smoke failure, a cost above its reservation, more than two invalid citations**: the run **stops** with a stable reason (`eval live-status`). Nothing restarts it automatically.
- **Process killed or network lost after a request was sent**: on resume that item becomes `uncertain`, its reservation stays charged, and the runner **refuses to continue** until you decide per item: `--retry-uncertain ITEM_KEY` (accept a possible second charge) or `--skip-uncertain ITEM_KEY`. Then run the command again. Use `llm usage list --status uncertain` and, after reading the real charge in the OpenAI dashboard, `llm usage reconcile --id ID --actual-usd X`.
- Two terminals cannot resume the same run: a lease is taken atomically; the second one is refused.
- This system never claims exactly-once delivery to the provider: a request that was sent and not acknowledged may have been processed, which is why such an item is `uncertain` and charged.

## 7. After the evaluation: switch live AI off
```bash
unset OPENAI_API_KEY
export LLM_LIVE_ENABLED=false LLM_PROVIDER=offline
uv run python -m dataops_ai.cli llm settings set --eval-budget-usd 0 --daily-budget-usd 0 --monthly-budget-usd 0
uv run python -m dataops_ai.cli kb index --offline --synthetic     # restores offline vectors (the run replaced them)
```
Then **revoke the project key** in the OpenAI dashboard and, if you want, delete the project. Compare the dashboard's usage with `llm usage list` and tell me the numbers; I will record them in `eval/RESULTS.md` next to the ledger totals.

## What the live run does NOT establish
Synthetic cases written by the same author, small samples (6 cases per scenario), no retrieved references in the generation prompts (retrieval is measured separately with the real embeddings), keyword-based root-cause scoring plus manual reading, and a single model version on a single day. The thresholds in `eval/thresholds.json` are unchanged and every miss is reported as a miss.
