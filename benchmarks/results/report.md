# CortexKG token benchmark

Provider: **Ollama (Local)** · Model: **gemma3:4b**

## Per-question prompt tokens

| Context | Baseline prompt | CortexKG prompt | Graph ctx | Reduction | Baseline acc | CortexKG acc |
|---|---|---|---|---|---|---|
| 166 | 191 | 234 | 171 | -22.5% | 1 | 1 |
| 559 | 605 | 712 | 670 | -17.7% | 1 | 1 |
| 1044 | 1068 | 1519 | 1518 | -42.2% | 1 | 0 |

## Including one-time graph extraction (total tokens = prompt + completion)

| Context | Ingestion tokens | Break-even (questions) | Saving @1q | @10q | @100q |
|---|---|---|---|---|---|
| 166 | 1323 | never | -536.5% | -64.0% | -16.8% |
| 559 | 3740 | never | -580.8% | -70.8% | -19.8% |
| 1044 | 7809 | never | -745.6% | -110.7% | -47.3% |
