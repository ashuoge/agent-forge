# Evaluation report — customer-support-v1

- Dataset: **customer-support-v1**  ·  samples: **50**  ·  run: `aa208674fdc64098aa2a5cd4f5a36c66`

## Metric table

| Metric | Value | Baseline | Δ |
| --- | ---: | ---: | ---: |
| recall_at_1 | 0.6400 | 0.6400 | +0.0000 |
| recall_at_5 | 1.0000 | 1.0000 | +0.0000 |
| recall_at_10 | 1.0000 | 1.0000 | +0.0000 |
| mrr | 0.8100 | 0.8100 | +0.0000 |
| hit_rate | 1.0000 | 1.0000 | +0.0000 |
| correctness | 0.6000 | 0.6000 | +0.0000 |
| rule_correctness | 0.6000 | 0.6000 | +0.0000 |
| faithfulness | 0.9600 | 0.9600 | +0.0000 |
| refusal_accuracy | 0.9600 | 0.9600 | +0.0000 |
| citation_accuracy | 0.6000 | 0.6000 | +0.0000 |
| success_rate | 0.6000 | 0.6000 | +0.0000 |
| avg_turns | 0.9600 | 0.9600 | +0.0000 |
| p50_latency_ms | 1.0000 | 1.0000 | +0.0000 |
| p95_latency_ms | 1.0000 | 1.0000 | +0.0000 |
| avg_cost | 0.0000 | 0.0000 | +0.0000 |
| p95_usd | 0.0000 | 0.0000 | +0.0000 |
| trajectory_pass_rate | 1.0000 | 1.0000 | +0.0000 |

## Gate results

**Overall: PASS**

| Gate | Metric | Value | Reference | Δ | Result |
| --- | --- | ---: | ---: | ---: | --- |
| B | recall_at_5 | 1.0000 | 0.8000 | +0.2000 | pass |
| B | success_rate | 0.6000 | 0.5000 | +0.1000 | pass |


## Bad-case attribution

- answer_wrong: 18
- refusal_error: 2

## Top 10 bad cases

| # | Attribution | Question | Trace |
| ---: | --- | --- | --- |
| 1 | answer_wrong | what is the refund window | [ccaa446eaac640a8a136224ee7ed3092](/traces/ccaa446eaac640a8a136224ee7ed3092) |
| 2 | answer_wrong | what is the warranty period | [c57aa329f0d8483295c261e76380b21d](/traces/c57aa329f0d8483295c261e76380b21d) |
| 3 | answer_wrong | how do i reset my password | [953a6920c5af4809bd8d9e029e381200](/traces/953a6920c5af4809bd8d9e029e381200) |
| 4 | answer_wrong | what is the expense limit for meals | [b9a701dff59e43bcb0ead25a8b70d514](/traces/b9a701dff59e43bcb0ead25a8b70d514) |
| 5 | answer_wrong | how many remote days per week | [748c911c82a2434089673b446d54a786](/traces/748c911c82a2434089673b446d54a786) |
| 6 | answer_wrong | how is overtime paid | [668298483b6a4ae498e35865e1652ba4](/traces/668298483b6a4ae498e35865e1652ba4) |
| 7 | answer_wrong | what is the uptime sla | [29be5a3c23d244b0aa29fb2d04d3f91e](/traces/29be5a3c23d244b0aa29fb2d04d3f91e) |
| 8 | answer_wrong | how do i request a laptop | [220e53fcc9d742aa85311f766bfac593](/traces/220e53fcc9d742aa85311f766bfac593) |
| 9 | answer_wrong | when are invoices issued | [76f04450af4240b2885f683c57a04d03](/traces/76f04450af4240b2885f683c57a04d03) |
| 10 | answer_wrong | how do i make a privacy request | [391ed59ca36b4a53b624d0a85da506ff](/traces/391ed59ca36b4a53b624d0a85da506ff) |
