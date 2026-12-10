# Postmortem 0002 — Prompt revision increased ungrounded answers

- **Incident:** prompt regression drill (P2), detected by the evaluation gate
- **Drill:** `python scripts/drill_prompt_regression.py --suite customer-support-v1`
- **Date:** 2026-12-06
- **Status:** closed
- **Suite:** `customer-support-v1` (fault-injected target; no external model required)

## Summary

A prompt revision dropped the instruction to answer only from retrieved evidence and to cite
passages. The evaluation gate on the same golden set detected the regression before
promotion: expected-answer success fell from 60% to 8%, citation accuracy from 60% to 0%, and
faithfulness from 96% to 0%. The prompt was reverted and the gate passed again.

## Impact (measured)

| Metric | Baseline prompt | Regressed prompt | Delta |
|---|---|---|---|
| Success rate | 0.6000 | 0.0800 | −0.5200 |
| Citation accuracy | 0.6000 | 0.0000 | −0.6000 |
| Faithfulness | 0.9600 | 0.0000 | −0.9600 |
| Recall@5 | 1.0000 | 0.0800 | −0.9200 |
| Gate verdict | PASS | BLOCKED | — |

## Timeline

| Step | Event | Detail |
|---|---|---|
| T+0 | Prompt revision proposed | grounding + citation instruction removed in the drill target |
| T+1 | Eval gate run | `success_rate` 0.08, `citation_accuracy` 0.00, `faithfulness` 0.00 |
| T+1 | Promotion blocked | gate `BLOCKED`, no artifact published |
| T+2 | Revert | baseline prompt restored |
| T+3 | Re-verification | baseline metrics pass the gate |

## Root cause

The prompt lost two constraints: “answer only from retrieved passages” and “cite every
factual claim as [n]”. Without them the system answered from a distractor passage and returned
no citations. The evaluation gate caught the behavioural change because the golden set scores
citation coverage and faithfulness, not just lexical overlap.

## Detection

- Offline: `scripts/drill_prompt_regression.py` runs baseline and regressed targets on the
  same suite and exits non-zero when success or citation accuracy drops.
- CI: `.github/workflows/eval-gate.yml` blocks a release when the same metrics regress.
- Online: sampled evaluation plus citation-rate monitoring would catch drift after release.

## Remediation

The prompt was reverted before release. No production traffic used the regressed prompt in
this drill.

## Improvement items

| Item | Owner | Deadline | Status |
|---|---|---|---|
| Add a prompt lint that requires the grounding and citation phrases | prompts | 2026-12-13 | open |
| Make citation accuracy a blocking gate for every prompt change | evals | 2026-12-13 | open |
| Track per-version citation rate on sampled production traffic | observability | 2026-12-27 | open |
| Add the regressed case to the golden set as a permanent regression test | evals | 2026-12-20 | open |

## Lessons

- Quality regressions are often prompt regressions; the gate must compare against a pinned
  baseline, not an absolute threshold only.
- Citation coverage is a cheap, deterministic proxy for groundedness and caught this
  immediately.
- The drill is reproducible without a model provider, so it can run on every pull request.