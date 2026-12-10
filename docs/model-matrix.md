# Model matrix

Generated: 2026-12-06T13:37:29.624554+00:00

Suite: `customer-support-v1` · up to 3 golden cases per alias · temperature 0 · cache disabled.

| Alias | Model | Expected-answer hit rate | p50 / p95 latency | Avg tokens | Avg cost/request | Notes |
|---|---|---|---|---|---|---|
| `cheap` | - | unavailable | - | - | - | UpstreamError: All model candidates failed for alias 'cheap' |
| `balanced` | - | unavailable | - | - | - | UpstreamError: All model candidates failed for alias 'balanced' |
| `powerful` | - | unavailable | - | - | - | UpstreamError: All model candidates failed for alias 'powerful' |

## Method

- One completion per golden question through `ModelGateway.complete` (alias routing,
  quota, metering and fallback included).
- Hit rate is a **lexical proxy**: the dataset's `expected` string must appear in the
  answer (case-insensitive). It is not an LLM-as-judge score; run
  `scripts/eval_regression.py` for the judge-calibrated metrics.
- Cost comes from the model registry unit price and the gateway's usage metering.
- Rows marked `unavailable` mean the provider was not reachable; no numbers are
  fabricated. Start Ollama (`ollama serve`) or set an OpenAI-compatible endpoint and
  re-run this command.

Reproduce:

```bash
python scripts/seed_dev.py
python scripts/model_matrix.py --suite customer-support-v1 --max-cases 20
```
