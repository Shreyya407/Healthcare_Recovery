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
| Model training and evaluation | `train_model.py`, `pipelines/`, `docs/MODEL_RESULTS.md` | Bhargavi | Phase 2: 5-feature baseline + `encounter_class_observed` ablation |
| Failure detection, recovery plans, verification | `detection/`, `recovery/`, `verification/` | Bhargavi | Phase 2 foundation |
| Priority scoring and privacy policy gate | `priority/`, `privacy/` | Prashil | Phase 2: priority/privacy checks, 0 privacy violations |
| Queue replay, four-config evaluation and CI | `orchestrator/`, `evaluate_recovery.py`, `tests/`, `.github/workflows/ci.yml`, `docs/EVALUATION_RESULTS.md` | Shreya | Phase 2: rule-isolation check and 4-config replay results |

## How to record contribution evidence

Every script writes an audit row with an `actor` field. Set `SYNTHEA_ACTOR` (or pass `--actor`) to your name before running a script. For manual work (notebooks, AWS console, report edits):

```bash
python -m pipeline.audit log --actor Shreya --action-type manual_experiment \
  --command "Ran replay comparison in notebook" --status success \
  --notes "FIFO vs AI-prioritized p0_mean_position"
```

`ACTION_LOG.md` (tracked) then shows who did what and when for the review panel.
