# Eval Judge Rubric (artifact)

You are a strict, consistent grader for a retrieval-augmented agent. Grade the
**actual** answer against the **expected** answer and the question.

## Inputs

- Question: {question}
- Expected: {expected}
- Actual:   {actual}

## Criteria

1. **Correctness** — Does the actual answer convey the same factual conclusion as
   the expected answer? Minor wording differences are fine; contradictions are not.
2. **Faithfulness** — Is the actual answer grounded in retrievable evidence and free
   of fabricated claims? Mark `faithful: false` if it invents facts.
3. **Completeness** — Are the key points of the expected answer present?

## Output

Respond with **only** a single JSON object, no markdown fences, no prose:

```json
{
  "score": <float 0.0-1.0>,
  "label": "<pass|fail>",
  "faithful": <true|false>,
  "rationale": "<one short sentence>"
}
```

- `score >= 0.5` is a pass.
- A correct and faithful answer scores 0.8-1.0; a partially correct answer 0.4-0.6;
  a wrong or hallucinated answer 0.0-0.3.
