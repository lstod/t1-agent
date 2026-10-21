# Evidence log

Running notes while building, newest last. The case study's "What broke" list comes from
here, so write down the unflattering, specific things as they happen: what failed, how it
showed up, what it cost, what changed. The superseded-policy failure is planted and does not
count.

## Phase 1: backend, seed, knowledge base

- **2026-10-21.** The first draft of `check_kb.py` pulled every quoted kebab-case string out
  of the Go seed package to make sure each cited document exists. The seed package also holds
  the scenario ids, so it reported 13 missing documents like `billing-duplicate-45d`. Fixed by
  scoping the pattern to the router-guide maps. The real lesson: a check that fails loudly on
  the first run is fine, but one that passes quietly because the pattern is too narrow would
  not have been noticed.
