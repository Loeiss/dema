# Codex review checklist — Reliability Program v1

Review this batch as one reliability/evaluation change set. The desired result is **not** “make tests green at any cost”; flag any data leakage, security weakening, optimistic metric, hidden production authority change or benchmark contamination.

## 1. Security / campaign authentication

Inspect:

- `eval/benchmark_session.py`
- `eval/campaign.py`
- `tools/fluxo_dev.py`
- `.gitignore`

Verify:

- automatic benchmark session creation is HTTP loopback-only;
- a local session cookie can never be attached to a remote base URL;
- session files require regular-file + mode-0600 semantics and reject symlinks;
- `site/server.py` authentication has **not** been bypassed or relaxed;
- campaign auth preflight runs before paid builds/results are created;
- 401/402/403 are harness/operator incidents, not engine benchmark failures;
- no secret value is printed by `doctor`, reports, tests or docs;
- `data/fluxo_benchmark_session.cookie` and local ML/holdout artifacts are gitignored.

## 2. P0 benchmark semantics

Inspect `eval/reliability_taxonomy.py` and `eval/reliability_benchmark.py`.

Check that expected `needs_user_input` and unsupported/certification states are not counted as true engine failures; that all true failures map to a closed class or explicit `UNKNOWN`; and that `client_ready_success` is only reported when actually available. Validate p50/p95 math and client-ready label provenance.

Do not accept any patch that changes planner/runtime behavior merely to improve Phase 0 scores.

## 3. Holdout leakage

Inspect `eval/unseen_app_benchmark.py` and existing hidden-holdout code.

Adversarially test app-name normalization and boundary matching. Confirm selection excludes development mentions and certified apps, uses a pre-outcome commitment, remains private, and does not grant execution authority. Try near-collisions such as `box` vs `inbox`, aliases, separators and case/diacritics.

## 4. Verifier label leakage + calibration

Inspect `eval/ml_core.py` and `eval/client_ready_verifier.py`.

Verify outcome fields cannot enter features. A naked generator/self-reported client-ready boolean must not become a label. Train/calibration/evaluation case IDs must be disjoint and temporal. Isotonic calibration must be fit only on calibration rows; Brier/ECE/false-ready must be measured only on untouched evaluation rows.

Try malformed serialized models, NaN/Inf features, single-class datasets, replayed case IDs and unseen categorical values.

## 5. Learned routing

Inspect `eval/learned_routing.py` and compare with `eval/model_routing.py`.

Verify production authority stays with the deterministic router unless explicit trust gates pass. The learned model may use only request/case structure for prediction. Outcome quality is for training labels/utility only. Unproven client-ready booleans must not unlock active mode. Check utility scaling so a cheap failure cannot beat an independently proved success, and validate regret vs the heuristic baseline.

## 6. Active learning

Inspect `eval/active_learning.py`.

Check budget selection cannot exceed estimated budget, semantic dedupe is deterministic, raw prompts are not persisted in selected metadata, and teacher outputs cannot self-certify. Accepted teacher metadata must require independent validation + artifact SHA-256. Confirm random-budget baseline is actually independent of priority ranking.

## 7. Distillation

Inspect `eval/distillation_pilot.py`.

Verify the first task stays narrow. Dataset inputs must be metadata-only and exclude prompt/answers/log/provider bodies. Same case must never cross train/validation. Labels must be canonical and independently validated/re-derived. No model download/training should occur here. `training_authorized` must require explicit model ID + license review. Passing internal metrics may authorize only shadow follow-up, never a global reliability claim.

## 8. Program-level claim safety

Inspect `eval/reliability_program.py` and `data/reliability_program_v1_manifest.json`.

Code completeness and empirical gate completion must remain separate. Even if every internal phase is manually marked passed, `global_97_98_claim_allowed` must remain false; only the existing sealed external blind evaluation process can own that product claim.

## Suggested local review commands

```bash
./fluxo-dev test-reliability
python3 -m py_compile eval/*.py tools/fluxo_dev.py
python3 eval/reliability_program.py --output /tmp/reliability-program.json
```

Then run the broader repository suite in the actual configured DEMA environment. If the full suite cannot finish because provider/integration services are absent, report the exact incomplete boundary rather than calling the repo green.

## Paid validation after code review

Only after the code/security review:

```bash
./fluxo-dev doctor
./fluxo-dev pilot
./fluxo-dev report
```

The frozen P0 pilot uses `current`, 12 dev cases, one worker, no `--live`, no `--ai-answers`, with a <=5 EUR operator cap and the campaign's tighter observed-spend threshold configured by the wrapper.

## Known review boundary from the offline batch

The focused reliability suite passed **87 tests**. A broader suite was also started. With `tests/test_direct_runtime_migration.py` included, the first failure is the already-known direct-runtime application-detection regression (the integrations/runtime rail, not this reliability batch). Excluding that file, the suite progressed through 27% without a new failure before the 180-second local cap.

Also inspect the small package-import hardening in `eval/improvement_pipeline.py`; it deliberately loads the repository's `eval/coverage.py` by path because pytest commonly has the third-party `coverage` package preloaded under the same top-level module name. This should not alter product logic.

Do **not** “fix” the known direct-runtime migration regression inside this review by weakening reliability gates or by changing benchmark labels. Report it separately for the integration/runtime rail.
