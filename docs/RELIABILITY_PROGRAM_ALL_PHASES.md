# DEMA / Fluxo — Reliability Program v1 (all Loeis phases)

**Status:** implementation batch complete, **Codex review + empirical validation pending**.

This batch intentionally separates three things that are easy to confuse:

1. code completeness;
2. internal benchmark evidence;
3. a global 97–98% client-ready claim.

Only (1) is claimed by this bundle. `data/reliability_program_v1_manifest.json` keeps every empirical phase gate false until an explicit report is reviewed. Internal gates can never switch the global 97–98 claim to true; that remains owned by a sealed external blind holdout.

## P0 — canonical reliability benchmark

Files:

- `eval/reliability_taxonomy.py`
- `eval/reliability_benchmark.py`
- `data/reliability_benchmark_v1_manifest.json`
- `docs/RELIABILITY_BENCHMARK_V1.md`

The benchmark normalizes old/new harness rows into four terminal outcomes: `engine_success`, `needs_user_input`, `unsupported_or_experimental`, `engine_failure`. Engine failures use a closed root-cause taxonomy and `UNKNOWN` stays explicit.

Normalized rows now retain model IDs, strategy, runtime, difficulty, app count, cost/tokens/latency/repairs and pre-deployment validation signals needed by later shadow models. Summary economics include average, p50 and p95. Client-ready is never invented when the harness does not independently prove it.

## P0 — paid baseline harness repair

Files:

- `eval/benchmark_session.py`
- patched `eval/campaign.py`
- `tools/fluxo_dev.py`
- `fluxo-dev`

The 17 August pilot exposed a harness regression: `/api/build` and other business routes now require the HttpOnly `fluxo_session` cookie, while `campaign.py` sent no cookie. The old harness therefore produced repeated `401` incidents before any engine build.

The fix does **not** weaken `site/server.py`. A benchmark session is created through the existing identity/session implementation only for an explicit HTTP loopback URL. The raw token is stored in a mode-0600 local file and is refused for remote transmission. `campaign.py` preflights `/api/auth/me` before any paid build and stops on 401/402/403 harness prerequisites rather than contaminating benchmark results.

`fluxo-dev` reduces future operator work to one command after Codex review. The paid `pilot` command is explicit and capped at <=5 EUR at the wrapper layer; `campaign.py` still owns the cooperative observed-spend cancellation.

The frozen pilot remains 12 dev cases (4 simple / 4 medium / 4 hard), policy `current`, no `--live`, no `--ai-answers`. **It has not been rerun in this bundle.**

## P1 — unseen-app generalization

Files:

- `eval/unseen_app_benchmark.py`

The builder creates a private unseen-app selection from the provider candidate catalog only after scanning model-influencing development surfaces for contamination. Already-certified or development-mentioned apps are excluded. The selection is deterministic from a seed and committed with SHA-256 before outcomes are inspected.

Documentation quality is stratified into `openapi_clean`, `textual_docs`, and `partial_docs`. Grading separately records capability resolution, action correctness, parameters, auth contract, artifact, sandbox, business contract and safety. `contract_ready` is distinct from `client_ready`; real execution evidence is mandatory for the latter.

No unseen application is automatically promoted into the execution authority by this benchmark.

## P2 — calibrated client-ready verifier

Files:

- `eval/ml_core.py`
- `eval/client_ready_verifier.py`

The verifier is an interpretable standardized logistic model with optional isotonic calibration. It accepts client-ready labels only when they carry independent provenance (or can be recomputed from the full hidden-holdout contract). A naked boolean from the generator is ignored.

Train, calibration and final evaluation are disjoint temporal case groups. Isotonic calibration is never fit on the same rows used to report Brier/ECE. The model remains `shadow_only` unless conservative sample-size, calibration, high-confidence prediction and zero-false-ready gates are met.

Operational outputs are `deploy`, `extra_test`, `repair_replan`, `escalate`, but an untrusted model always returns `shadow_only`.

## P2 — learned routing

Files:

- `eval/learned_routing.py`
- deterministic fallback remains `eval/model_routing.py`

The learned router chooses among observed route profiles using request-only structural features and compares mean regret against the current deterministic tier heuristic. Quality dominates cost/latency in the utility function.

Unproven `client_ready_success` booleans do not count as client-ready evidence. Engine completion can still inform shadow exploration at a weaker quality grade, but active routing requires enough training and validation cases where every compared route has independent client-ready evidence. Even then, active routing is allowed only when learned regret is no worse than the heuristic. Otherwise the deterministic router stays active.

The CLI supports joining frozen case/corpus metadata to campaign outcomes so request features are not silently lost by normalized result files.

## P2 — active learning

Files:

- `eval/active_learning.py`

The selector ranks cases by uncertainty, failure-cluster frequency, failure severity/cost and novelty. A 64-bit SimHash-like fingerprint is stored instead of raw prompts for deduplication. Selection is budgeted by estimated value/euro with cluster caps and is compared to a deterministic random-budget baseline.

Teacher material is accepted only with an independent validation flag, an independent validator identifier and an exact SHA-256 artifact commitment. Teacher free-form output is not copied into accepted metadata.

This module selects work; it does not spend frontier budget by itself.

## P3 — distillation pilot

Files:

- `eval/distillation_pilot.py`

The first pilot is deliberately narrow: failure root-cause classification. No model is downloaded or trained by this code. It exports a metadata-only SFT/LoRA contract from canonical, independently validated failure labels, with case-group-safe temporal/class splits and a stable dataset commitment.

Prompts, answers, raw logs, provider payloads, arbitrary messages and URLs are excluded from the distillation input. Model ID and license review are external required fields; training is not authorized while the model is `UNSELECTED` or the license is unreviewed.

Externally produced student predictions can be scored on accuracy, macro-F1, critical-class false negatives, cost and latency. Passing the pilot allows at most further shadow evaluation; it does not generalize authorization to a fleet of specialist models.

## Dependency-free ML core

`eval/ml_core.py` contains only the small primitives needed for these experiments: standardized binary logistic regression, multiclass softmax, isotonic calibration, Brier/ECE/reliability curve and macro-F1. It rejects non-finite features and validates serialized model shapes. Duplicate isotonic probabilities are grouped before pooled-adjacent-violators fitting.

This is intentionally not a new heavy production dependency.

## Operator commands after Codex review

```bash
./fluxo-dev doctor
./fluxo-dev test-reliability
./fluxo-dev pilot
./fluxo-dev report
```

`doctor` emits booleans/counts only, never secret values. `pilot` is the only command above that triggers paid builds.

## What remains empirical, not code

- rerun the frozen paid baseline after the 401 harness repair;
- generate/seal a real private unseen-app pool before inspecting its outcomes;
- collect enough independently proved client-ready route/outcome data for verifier/router gates;
- run active-learning teacher calls under a separate budget and validate their artifacts;
- choose a distillation student only after model/license review, then train and benchmark it;
- run a sealed external blind holdout before any global 97–98% claim.

Until those are done, all ML modules are shadow/offline and the deterministic/current engine remains the authority.

## Validation performed in this batch

- Focused Reliability Program suite: **87 passed**.
- New/modified reliability Python modules compile successfully.
- A broader repository run excluding the already-known direct-runtime migration test family progressed through **27% with no additional failure** before the 180-second execution cap.
- The first full-suite failure when that family is included remains the pre-existing direct-runtime app-detection regression owned by the integrations/runtime rail; this batch does not patch planner/runtime behavior to hide it.
- One unrelated test-environment collision was hardened in `eval/improvement_pipeline.py`: Fluxo now loads its own `eval/coverage.py` by explicit file path so the third-party PyPI `coverage` package cannot shadow it under pytest.

These checks are implementation evidence only. They do not replace paid provider runs, unseen-app execution, or a sealed external holdout.
