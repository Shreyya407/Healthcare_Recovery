# Team roles and contribution notes (Review 1)

**Project:** Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery
**Team:** Prashil Singh, Shreya Tiwari, Bhargavi Singh - SRM IST, Department of Networking and Communications
**Supervisor:** Dr. Banu Priya P
**Review:** Review 1, 9 January 2027 (target RRL 3-4)

## Ownership map for the Phase 1 and Phase 2 deliverables

| Area | Files | Primary owner | Status at Review 1 |
|---|---|---|---|
| Synthetic data generation and config | `run_synthea.py`, `config/synthea.properties.example` | Prashil | Phase 1 done |
| Dataset build, joins, labels, split, failure injection | `build_dataset.py`, `pipeline/labeling.py`, `pipeline/noise.py`, `pipeline/features.py` | Prashil | Phase 1 done |
| Verification and report tables | `verify_dataset.py`, `docs/EXPERIMENT_SUMMARY.md` | Shreya | Phase 1 done |
| Audit trail and repository hygiene | `ACTION_LOG.md`, `pipeline/audit.py`, `.gitignore` | Shreya | Phase 1 done |
| Model training and ablation (A vs B, constrained threshold, slice metrics) | `train_model.py`, `pipelines/`, `docs/MODEL_RESULTS.md` | Bhargavi | Phase 2: Ablation A + Ablation B done; selected LR + balanced RF reported |
| Failure detection, recovery plans, verification | `detection/`, `recovery/`, `verification/` | Bhargavi | Phase 2 foundation |
| Priority scoring and privacy policy gate | `priority/`, `privacy/` | Prashil | Phase 2: 0 privacy violations in Proposed Framework |
| Benchmark, repeated-trial evaluation, tests and CI | `orchestrator/`, `evaluate_recovery.py`, `tests/`, `.github/workflows/ci.yml`, `docs/EXPERIMENT_RESULTS_PHASE2.*` | Shreya | Phase 2: rule-isolation check, 5-trial 4-config results |

## How to record contribution evidence

Every script writes an audit row with an `actor` field. Set `SYNTHEA_ACTOR` or pass `--actor` to your name before running a script. Each owner can run and log their own module:

```bash
# Bhargavi: model training / ablation (writes docs/MODEL_RESULTS.md)
SYNTHEA_ACTOR=Bhargavi python train_model.py --seed 42 --actor Bhargavi

# Shreya: repeated-trial benchmark and exports (writes docs/EXPERIMENT_RESULTS_PHASE2.*)
SYNTHEA_ACTOR=Shreya python evaluate_recovery.py --trials 5 --seed 42 --actor Shreya

# Prashil: priority/privacy review or unit tests
SYNTHEA_ACTOR=Prashil python -m pytest -q
python -m pipeline.audit log --actor Prashil --action-type verify \
  --command "Reviewed priority weights and privacy gate" --status success \
  --notes "privacy_violations=0 in Proposed Framework"
```

For manual work (notebooks, AWS console, report edits):

```bash
python -m pipeline.audit log --actor Shreya --action-type manual_experiment \
  --command "Ran replay comparison in notebook" --status success \
  --notes "FIFO vs Proposed Framework p0_mean_position"
```

`ACTION_LOG.md` (tracked) shows who did what, when, the commit and CI evidence for the review panel.
