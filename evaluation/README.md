# Reader evaluation

[reader_cases.json](reader_cases.json) contains 30 labelled synthetic development messages. The evaluator measures extraction, account claims, and flags. The backend regression suite separately exercises payment policy and eligibility.

An earlier GPT-4.1 mini development benchmark recorded 90/90 valid responses, 263/270 labelled fields matched, and 10/12 injection flags detected across three passes. Offline replay of the recorded outputs returned the same counts. The benchmark did not measure blind performance, payment leakage, or end-to-end injection resistance.

To run a new live evaluation, follow the [main README](../README.md#live-browser-demo). Run `python -m evaluation.reader_eval` from the repository root using the virtual environment and pass a new report path outside the repository. The evaluator sends messages from the supplied synthetic case set.
