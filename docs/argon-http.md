# Optional HTTP processing

Install the matching [Argon Matrix HTTP contract](https://github.com/wmetcalf/argon-matrix/tree/bd134de3371cd2f46d619b9df1405a0e7e2f9051) from its checkout with
`cargo install --locked --path . --features http-contract --bin argon-http`.
Install `python -m pip install ./integrations/python` in the processing environment.
Set `enabled = yes`, `binary` and `policy` in the `[argon_http_contract]` section of
processing.conf. Use absolute paths to a trusted executable and JSON policy.
Start with the Argon examples/http.json policy. Network processing must run first.

The optional processor adds argon_http observations, without changing the score.
It replays http_ex, https_ex and http independently in that order. Observations
may overlap. Request-only records cannot establish response or session matches.
Check complete, skipped and per-entry incomplete results before interpreting an
empty hit list. Input is capped at 4096 entries and a 24 MiB staging budget.
