# Episodes

Each episode breaks Faultline, an AI customer-support agent for online stores, in a
way that happens in production, proves it with a failing test, fixes it and measures
the difference. Every episode has two tags: `eN-naive` (the bug, a red test) and
`eN-fixed` (the fix, green).

| Episode | What breaks | Result |
|---|---|---|
| [E1: the double refund](e1-double-refund.md) | A retry at rush hour pays the same refund twice | 35 of 100 customers overpaid → 0 |
