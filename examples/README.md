# testtruth Examples

Self-contained offline example comparing a weak smoke test suite against a strong business-invariant test suite on a synthetic `pricing.py` module.

## Files

| File | Purpose |
|---|---|
| `pricing.py` | Small discount calculation helper with minimum threshold, 50% cap, and negative-amount guard |
| `test_weak.py` | Weak smoke test that passes `unittest` but fails `testtruth check` and catches only 1/13 mutations |
| `test_strong.py` | Strong invariant test suite passing `testtruth check` and catching boundary bugs |

## Commands and Expected Exit Codes

1. Check the weak suite (expected exit code: `1`, flags `TT002`):

```bash
testtruth check examples/test_weak.py
```

2. Check the strong suite (expected exit code: `0`, `PASS`):

```bash
testtruth check examples/test_strong.py
```

3. Diff strong vs weak tests (expected exit code: `1`, flags `TT101` removed assertions):

```bash
testtruth diff examples/test_strong.py examples/test_weak.py
```

4. Run mutation testing in `markdown` format on the weak suite (expected exit code: `1`, 12/13 survived):

```bash
testtruth mutate --root examples --src examples/pricing.py --tests examples/test_weak.py --format markdown
```

5. Run mutation testing in `sarif` format on the strong suite (expected exit code: `1`, emits SARIF 2.1.0 report):

```bash
testtruth mutate --root examples --src examples/pricing.py --tests examples/test_strong.py --format sarif
```
