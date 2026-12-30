# Lean AI Metering

Reconcile an AI gateway's streaming attempts, provider statement and customer ledger with Lean 4.

[中文说明](README.zh-CN.md) · [Bring your own exports](#bring-your-own-exports) · [Live capture](#reproduce-the-live-capture) · [LeanFactory](https://github.com/shencebebetterme/LeanFactory)

**Both SQLite runs posted 3,360,000 nanodollars. One moved 480,000 from tenant 7's bill to tenant 9's.** The same two requests succeeded in both runs. Their provider statements match down to the cached token.

## Replay the incident

Use [Lean 4.35.0](lean-toolchain) and Python 3.11+ from the repository root. Offline replay uses only the Python standard library and Lean's bundled libraries.

```sh
lake build
python3 -S scripts/verify.py examples/good.json

# Expected exit 1. Inspect shifted, unexpected and missing.
python3 -S scripts/verify.py examples/bad.json

# Expected exit 1. The customer ledger matches but attempt 11 is pending.
python3 -S scripts/verify.py examples/pending.json
```

The [gateway](examples/source/good/attempts.jsonl) received a stop on attempt 11. The connection broke before the usage chunk. Request 102 finished before the retry of request 101. The [provider](examples/source/good/statement.csv) billed all three attempts. Our illustrative retail contract bills only the attempt whose delivery was confirmed.

| Attempt | Request · tenant | Prompt / cached / output | Provider cost | Customer charge |
|---|---|---:|---:|---:|
| 11 · interrupted | 101 · 7 | 1,408 / 0 / 48 | 3,200,000 | 0 |
| 12 · delivered | 102 · 9 | 1,152 / 1,024 / 24 | 960,000 | 1,440,000 |
| 13 · retry delivered | 101 · 7 | 1,408 / 1,280 / 48 | 1,280,000 | 1,920,000 |
| Total | | | **5,440,000** | **3,360,000** |

Values are integer nanodollars, 10⁹ per USD. [Rates](examples/source/good/rates.json) are test inputs. The missing stream tail accounts for 3,200,000 nanodollars in the complete provider statement.

The [good join](examples/source/good/ledger.csv) matches the billing record to the request by request ID. The [injected SQL fault](scripts/capture.py) matches the **position** of each order sorted by request ID to the position of each delivery sorted by attempt ID. In the [bad ledger](examples/source/bad/ledger.csv), request 101 references attempt 12 and request 102 references attempt 13. Both uniqueness constraints and the total still hold. Match by request ID and check the attempt, tenant and amount on every line.

## Read the result

| Exit | Status | Action |
|---|---|---|
| 0 | `closed` | All observed attempts have matching provider lines and the customer ledger reconciles. |
| 1 | `mismatch` | Investigate a specific conflict. Inspect `conflict`, `badAttempts`, `badExpenses`, `duplicateExpenses`, `unexpected`, `missing` and `shifted` when present. |
| 1 | `pending` | The available rows agree. Obtain the missing provider lines in `pending` before closing. |
| 2 | No verdict | Correct an invalid input, stale certificate, I/O error or failed kernel replay. |

A mismatch takes precedence if an invoice line is also missing. `verified: true` means kernel replay succeeded. `providerObservedNanoUSD` adds only the submitted expense lines. `retailDueNanoUSD` and the charge comparison fields are null for inconsistent attempt histories. Each excess or missing row type is shown with all its occurrences on the side with higher multiplicity.

```sh
work=$(mktemp -d)
python3 -S scripts/verify.py examples/good.json --write "$work/Good.lean"
python3 -S scripts/verify.py examples/good.json --verify "$work/Good.lean"
python3 -S scripts/verify.py examples/baseline.json
python3 -S scripts/verify.py examples/alternate.json
```

[Baseline](examples/baseline.json) has a single successful call. [Alternate](examples/alternate.json) drops a stream before the stop. Its provider line survives even though that request was never retried. Both certificate modes preserve the original exit code, including for [a conflict](examples/bad.json) and [an unresolved invoice](examples/pending.json). The [verifier](scripts/verify.py) binds the raw JSON digest and the typed record, regenerates the proof from scratch, compares exact bytes, then sends only the regenerated source to `lean --trust=0`. Use a fresh destination for `--write`.

## Bring your own exports

Prepare a directory like [examples/source/good](examples/source/good). Use stable, opaque integer IDs across the three sources. Keep prompts, answers and API keys out of the projections.

| File | Contract |
|---|---|
| [rates.json](examples/source/good/rates.json) | One provider and one retail price table, each with integer prices per uncached input, cached input and output token. |
| [attempts.jsonl](examples/source/good/attempts.jsonl) | One gateway event per physical attempt in chronological order. `id` is unique. Retries share `request` and `tenant`. Supply boolean `stop` and `delivered`, and either null or a reduced SDK `usage` object. |
| [statement.csv](examples/source/good/statement.csv) | Provider lines by physical attempt, including explicit zero-cost lines. Provide the four token counts and observed amount. |
| [ledger.csv](examples/source/good/ledger.csv) | Actual debits by request, tenant, attempt and amount. Include zero-value rows for confirmed deliveries at zero price. |

Use the exact field sets and CSV headers in the sample. Select a single text tariff and a closed customer posting window. Count cached tokens within prompt tokens. A confirmed delivery requires a stop and usage. An interrupted attempt may retain usage. The calculator uses `input × (prompt − cached) + cachedRate × cached + output × completion` separately at both rates.

```sh
work=$(mktemp -d)
python3 -S scripts/export.py examples/source/good "$work/day1.json"
python3 -S scripts/export.py examples/source/reopened "$work/day2.json"
python3 -S scripts/verify.py "$work/day1.json"
python3 -S scripts/verify.py "$work/day2.json"
python3 -S scripts/export.py examples/source/good "$work/both.json" --then examples/source/reopened

# Expected exit 1, retryAfterDelivery. Attempt 14 repeats request 101 after delivery 13.
python3 -S scripts/verify.py "$work/both.json"
```

**Two windows can pass individually and fail when joined.** Preserve request IDs across exports. The [exporter](scripts/export.py) concatenates rows at identical rates without reordering or deduplicating. The [append theorem](AIMetering.lean) proves the exact condition for combining two valid windows. No physical ID may repeat. A request spanning both windows must retain its tenant and have no delivery in the earlier one.

The `ai-metering-v1` JSON checker covers 1–64 attempts, up to 64 statement lines and 64 ledger debits. IDs and line amounts range from 0 to 2⁶³−1, counts through 2³¹−1 and rates through 10⁹. A single mismatched request can invalidate an entire export. Include all retries of the request in a bounded investigation.

## Reproduce the live capture

Tested with CPython 3.13.2 and SQLite 3.47.1 on Linux. Installation needs the [pinned packages](requirements.txt). Capture uses a loopback server with a dummy key.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements.txt
work=$(mktemp -d)
.venv/bin/python scripts/capture.py "$work/data" --sources "$work/source"
cmp examples/good.json "$work/data/good.json"
scripts/check.sh
scripts/check.sh --live
```

[Capture](scripts/capture.py) sends synthetic text to a local HTTP fixture using OpenAI Python 3.76.1. The [streaming API](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events) can lose the usage chunk on interruption. The fixture closes early with a short HTTP body. The SDK observes a transport failure and the gateway explicitly schedules a retry in the retry scenario.

The fixture counts message and answer content with tiktoken 0.14.0, using the bundled `cl100k_base` vocabulary. Its local cache recognizes complete 256-token prefix pages per tenant and starts with two warm prefixes. [LiteLLM](https://github.com/BerriAI/litellm/blob/main/litellm/cost/dispatch.py) 1.116.0 prices the provider usage through `cost_per_token` under a local model entry. Conversion to the nearest nanodollar requires a difference below 0.000001 nanodollar. SQLite computes retail amounts independently with integer operations. The capture reopens both database files to export the committed rows. It withholds the last invoice row for the pending sample.

## Proof scope

[Model](AIMetering/Model.lean) defines the executable checker and the obligations. [Soundness and completeness](AIMetering.lean) relate the checker to `Valid`. For every accepted attempt, exactly one provider line exists. Each delivered logical request is charged exactly once at the retail rate, each interrupted attempt has zero customer rows, and per-tenant sums agree. A separate theorem shows that any coherent usage count can complete a single missing expense when the usage tail is also absent. The [joint proof](tests/Window.lean.in) compares the two SQLite joins, the incomplete window and a repeated delivery across windows. [Tests](tests/test_offline.py) exercise all statement and ledger orderings of the main example, changed counts, malformed inputs, proof substitutions and the 64-row bound.

The proof assumes truthful and complete gateway events, faithful export, consistent IDs, a fixed tariff, and a complete customer ledger. It cannot detect an attempt missing from every source. The model excludes tax, refunds, tiered pricing, tools and multimodal usage. The demonstration uses real SDK, tokenizer, pricing and database code with a synthetic server and injected application error. It makes no claim about a production bill, an upstream defect or the correctness of the tokenizer, storage engine or network.
