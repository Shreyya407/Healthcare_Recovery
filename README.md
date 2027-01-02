# Healthcare_Recovery - Synthea Synthetic Data Pipeline

**Major Project MVP:** *Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery*
**Team:** Prashil, Shreya, Bhargavi - SRM IST, Department of Networking and Communications
**Target:** RRL 3-4, review on 9 January 2027. AWS baseline pipeline with SQS / Lambda / S3-style storage; FIFO vs AI-prioritized recovery evaluation.

This folder is the reproducible data package: Synthea generation -> validated joins -> ground-truth urgency and sensitivity labels -> patient-grouped split -> failure injection -> ML feature tables + research subset + SQS-style replay backlog -> action audit -> verification.

All patient data is **synthetic** (Synthea). No real PHI is used.

---

## 1. Repository layout

```
Healthcare_Recovery/
|-- README.md                          this file
|-- ACTION_LOG.md                      human-readable action audit (tracked, auto-regenerated)
|-- requirements.txt                   pandas, numpy, pyarrow (+ optional scikit-learn)
|-- .gitignore                         ignores outputs/PHI/binaries/secrets; tracks code+docs
|-- config/
|   `-- synthea.properties.example     verified Synthea config template
|-- pipeline/
|   |-- audit.py                       audit logger, @audited decorator, CLI wrapper, ACTION_LOG.md renderer
|   |-- labeling.py                    urgency rules, vital thresholds, PHI counting, de-identification helpers
|   |-- noise.py                       deterministic failure/corruption injection (test split only)
|   `-- features.py                    payload builder, derived features, model feature list, queue columns
|-- run_synthea.py                     reproducible Synthea runner (downloads jar if missing, logs audit)
|-- build_dataset.py                   join -> label -> split -> noise -> export pipeline
|-- verify_dataset.py                  hard checks + writes docs/EXPERIMENT_SUMMARY.md
|-- docs/
|   `-- EXPERIMENT_SUMMARY.md          paste-ready tables for Excel log and Word spec (generated)
|-- logs/                              gitignored: action_audit_log.jsonl + .csv
|-- vendor/                            gitignored: synthea-with-dependencies.jar
|-- fixtures/                          optional small schema fixtures allowed by .gitignore
`-- output/                            gitignored: all generated data
    |-- synthea_csv_p1000_s42/csv/     Synthea CSV export (primary)
    |-- synthea_fhir_p25_s42/fhir/     small FHIR JSON sample (schema / payload realism)
    `-- processed/
        |-- features_train.parquet|.csv
        |-- features_test.parquet|.csv
        |-- research_deidentified.csv
        |-- phi_key_map.csv            local audit mapping only - never commit
        |-- queue_backlog.jsonl|.csv
        `-- dataset_manifest.json
```

---

## 2. Environment and configuration (OS-agnostic)

### 2.1 Prerequisites

| Tool | Version used / tested | Notes |
|---|---|---|
| Java | OpenJDK 27 tested; JDK 17+ required | `java -version`. Set `JAVA_HOME` or pass `--java` if `java` is not on PATH. |
| Python | 3.14 tested; 3.10+ works | `pandas`, `numpy`, `pyarrow` (`requirements.txt`); `scikit-learn` optional. |
| Synthea | `synthea-with-dependencies.jar` (master-branch-latest, 197 MB) | Prebuilt jar. No Maven/Gradle needed. |

### 2.2 Setup steps (same on Windows Git Bash/PowerShell, macOS, Linux)

```bash
# 1. Optional virtual environment
python -m venv .venv
# Windows Git Bash: source .venv/Scripts/activate ; macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# 2. Get the Synthea jar (gitignored)
mkdir -p vendor
curl -L -o vendor/synthea-with-dependencies.jar \
  https://github.com/synthetichealth/synthea/releases/download/master-branch-latest/synthea-with-dependencies.jar
# or let the runner download it:  python run_synthea.py --download ...

# 3. Check
java -version
python -c "import pandas, pyarrow; print('ok')"
```

**Build from source (only if you need to patch Synthea):**

```bash
git clone https://github.com/synthetichealth/synthea.git
cd synthea && ./gradlew build checkstyleMain test installDist    # Windows: gradlew.bat
# jar is produced under build/libs/synthea-with-dependencies-<version>.jar
```

### 2.3 `synthea.properties` and CLI overrides

The template is `config/synthea.properties.example` (keys checked against the installed jar). Key settings:

| Property | Value | Why |
|---|---|---|
| `exporter.csv.export` | `true` | CSV is the primary format for pandas/ML. |
| `exporter.csv.append_mode` / `folder_per_run` | `false` / `false` | Each run writes a clean `csv/` folder; no appended duplicates. |
| `exporter.csv.excluded_files` | `patient_expenses.csv,claims.csv,claims_transactions.csv,payer_transitions.csv,supplies.csv` | Claims are ~90% of disk size and unused by the MVP. |
| `exporter.csv.include_quality_of_life_observations` | `false` | Removes patient-level QALY/DALY/QOLS survey rows (they have no `ENCOUNTER`). |
| `exporter.fhir.export` (main run) | `false` | FHIR JSON only for a small 25-patient sample. |
| `exporter.hospital.fhir.export`, `exporter.practitioner.fhir.export` | `false` | Not needed for the payload sample. |
| `exporter.cpcds.export` | `false` | Not used. |
| `generate.timestep` | `604800000` | 7-day step, Synthea default, deterministic timing. |
| `generate.thread_pool_size` | `1` | Byte-stable output order across machines. Use `-1` for large 2,000+ patient runs. |

CLI overrides use the form `--<property>=<value>` and must come **after** `-c`. `run_synthea.py` builds the exact command; the important rule (verified by test): **do not use a `--config.` prefix**. A `--config.exporter.baseDirectory=...` argument is treated as an unknown property and the properties-file value wins silently.

### 2.4 Cohort parameters

| Parameter | Default | Range / notes |
|---|---|---|
| Patients (`-p`) | 1000 | 500-2000. Synthea treats this as a target: `-p 1000` produced **1133** patients with seed 42. |
| Seed (`-s`) | 42 | Fixed. Clinician seed (`-cs`) = same value. |
| Reference date (`-r`) | 20260101 | Fixed so record ages are reproducible. |
| Location (positional) | `Massachusetts Boston` | Any Synthea state/city pair, e.g. `Texas Houston`. |
| CSV export | on | Primary. |
| FHIR sample | 25 patients | `--fhir-sample 25`; schema/payload realism check only. |

Resulting volume at seed 42 (measured on the shipped run): **1133 patients -> 68,840 encounters -> 768,018 observations -> 39,561 conditions**, in ~110-150 s with `-Xmx2g`, `thread_pool_size=1`. That is well above the 5,000-20,000 record target. For weak-label experiments with 10k-50k message batches, raise `-p` to 2000 (about 1.4M observations) or sample the queue backlog (`--queue-size 5000`). 500 patients gives about 34k encounters.

Synthea treats `-p` as a target and may overshoot: `-p 1000` produced 1133 patients, `-p 25` produced 26 FHIR bundles, and `-p 3` produced 3 patients. Two 1000-patient runs at seed 42 differed by 1 encounter (68,839 vs 68,840), so expect tiny +/- differences in generated row counts; the split, labels, noise and sampling logic itself is deterministic.

Build at these settings (`python build_dataset.py --patients 1000 --seed 42`): 68,840 encounter rows; train 57,035 (906 patients) / test 11,805 (227 patients); 1,417 corrupted test rows (12.00%); urgency P0 5.0% / P1 12.6% / P2 82.4%; research subset 283 patients / 17,069 records (25.0%); queue backlog 3000 messages (600 P0 / 900 P1 / 1500 P2); 15,944 encounters (23%) carry at least one vital sign; 205 exact-duplicate observation rows removed; 0 observations lack an ENCOUNTER (QALY/DALY/QOLS rows are off).

### 2.5 Exact run commands

```bash
# Main CSV cohort + FHIR sample (what produced the shipped results)
python run_synthea.py --patients 1000 --seed 42 --fhir-sample 25 --download

# What the runner executes for the CSV cohort (java -Xmx2g -jar ...):
#   -c config/synthea.properties.example -p 1000 -s 42 -cs 42 -r 20260101
#   --exporter.baseDirectory=<abs>/output/synthea_csv_p1000_s42
#   --exporter.csv.export=true  --exporter.csv.append_mode=false  --exporter.csv.folder_per_run=false
#   --exporter.csv.excluded_files=patient_expenses.csv,claims.csv,claims_transactions.csv,payer_transitions.csv,supplies.csv
#   --exporter.csv.include_quality_of_life_observations=false
#   --exporter.fhir.export=false  --exporter.hospital.fhir.export=false  --exporter.practitioner.fhir.export=false
#   --exporter.cpcds.export=false  --generate.timestep=604800000  --generate.thread_pool_size=1
#   Massachusetts Boston

# Plain java command, without the runner:
java -Xmx2g -jar vendor/synthea-with-dependencies.jar -c config/synthea.properties.example \
  -p 1000 -s 42 -r 20260101 --exporter.baseDirectory=./output/synthea_csv_p1000_s42 \
  --exporter.csv.export=true --exporter.fhir.export=false \
  --exporter.hospital.fhir.export=false --exporter.practitioner.fhir.export=false \
  --exporter.cpcds.export=false Massachusetts Boston

# Then build and verify
python build_dataset.py --patients 1000 --seed 42
python verify_dataset.py
```

Other useful runs:

```bash
python run_synthea.py --patients 500  --seed 42                 # smaller cohort (~34k encounters)
python run_synthea.py --patients 2000 --seed 42 --threads -1    # large run for weak-label experiments
python run_synthea.py --fhir-sample 25 --seed 42                # FHIR JSON only
python build_dataset.py --patients 1000 --seed 42 --noise-fraction 0.15 --research-fraction 0.30 --queue-size 5000
```

---

## 3. Data generation and table merging (`build_dataset.py`)

1. **Load + validate**: reads `patients`, `encounters`, `conditions`, `observations` (required) and `medications`, `procedures`, `careplans` (optional, counts only). Required columns are checked; missing table or column stops the run.
2. **Clean**: drop rows with null keys; drop duplicate `Id` (patients, encounters) keeping the first; drop encounters whose `PATIENT` is unknown; exact-duplicate rows in conditions/observations are removed.
3. **Join without row explosions** - every join is logged (rows before -> after) and guarded:
   - `conditions` -> grouped per `ENCOUNTER` (`condition_count`, `condition_text`), left-joined `encounters.Id = conditions.ENCOUNTER` with `validate="many_to_one"`.
   - `observations` -> vitals extracted by LOINC code (last value per vital per encounter), `observation_count` per encounter; merged one row per encounter. Observations with no `ENCOUNTER` (patient-level survey rows) are counted and kept out of the join, not silently dropped.
   - `medications`, `procedures`, `careplans` -> counts per encounter.
   - The merge helper raises on duplicate right-side keys, on overlapping column names (which would create `_x`/`_y`), and asserts `len(after) == len(before)`.
4. **Timestamps**: all Synthea timestamps are UTC (`...Z`), parsed with `ISO8601`; exported as `YYYY-MM-DDTHH:MM:SSZ`. `record_age_hours` = anchor - encounter start, where the anchor defaults to **00:00 UTC of the day after the latest encounter start** (override with `--anchor`).
5. **Payload**: one compact sorted-key JSON per encounter (encounter core fields, vitals, condition descriptions up to 20, activity counts, patient block). `payload_size_bytes` = UTF-8 byte length of that JSON. `schema_valid` = whether it parses as JSON.

---

## 4. Ground-truth labels

### 4.1 Urgency tiers (deterministic, first matching rule wins)

| Order | Tier | Rule |
|---|---|---|
| 1 | **P0** Critical | `encounter_class` in {emergency, inpatient} |
| 2 | **P0** Critical | any **critical** vital (score = 1.0) |
| 3 | **P0** Critical | critical condition keyword in `REASONDESCRIPTION` or linked condition descriptions |
| 4 | **P1** Urgent | `encounter_class` in {urgentcare, snf, hospice} |
| 5 | **P1** Urgent | any **abnormal** vital (0 < score < 1.0) |
| 6 | **P1** Urgent | urgent condition keyword |
| 7 | **P2** Routine | everything else (ambulatory, outpatient, wellness, virtual, ...) |

Tie-breaking: highest tier wins; within a tier the order above decides the reported `urgency_reason`. Missing values never trigger a rule. `outpatient` is treated as routine because in Synthea it is mostly vaccines, check-ups and consultations.

**Vital thresholds** (`pipeline/labeling.py::VITAL_SPECS`):

| Vital | LOINC | Normal | Critical (P0) | Score scaling |
|---|---|---|---|---|
| Heart rate | 8867-4 | 50-100 /min | <= 40 or >= 130 | distance outside normal / distance to critical bound, clipped 0-1 |
| Systolic BP | 8480-6 | 90-140 mmHg | <= 70 or >= 180 | same |
| Diastolic BP | 8462-4 | 60-90 mmHg | <= 40 or >= 120 | same |
| Respiratory rate | 9279-1 | 12-20 /min | <= 8 or >= 30 | same |
| SpO2 | 2708-6, 59408-5 | >= 95 % | < 90 | (95 - x) / 5, clipped 0-1 |
| Temperature | 8310-5 | 36.1-38.0 C | <= 35.0 or >= 40.0 | same |

`vital_abnormality_score` = max vital score in the record (0..1); `vital_abnormality_sum` = sum; `critical_vital_count`, `abnormal_vital_count` count the vitals in each state.

**Condition keywords**: full lists are at the top of `pipeline/labeling.py` (`CRITICAL_CONDITION_KEYWORDS`: myocardial infarction, cardiac arrest, sepsis, stroke, pulmonary embolism, respiratory failure, anaphylaxis, gunshot wound, appendicitis, ...; `URGENT_CONDITION_KEYWORDS`: fracture, sprain, concussion, asthma, pneumonia, urinary tract infection, chest pain, seizure, ...). They are plain lowercase substring matches on `REASONDESCRIPTION` + linked condition descriptions; edit the tuples to tune and rerun. The first keyword in tuple order is reported in `urgency_reason`.

### 4.2 Sensitivity labels and the research subset

- **`phi_field_count`** = number of present fields among:
  - direct identifiers: `SSN, DRIVERS, PASSPORT, FIRST, MIDDLE, LAST, MAIDEN, PREFIX, SUFFIX, ADDRESS, ZIP, LAT, LON, BIRTHDATE, DEATHDATE`
  - quasi-identifiers: `CITY, STATE, COUNTY, FIPS, RACE, ETHNICITY, GENDER, BIRTHPLACE, MARITAL, INCOME, HEALTHCARE_EXPENSES, HEALTHCARE_COVERAGE`
  - plus **distinct** free-text PHI observation fields (`Address`, `Phone number`), counted once per patient.
- **`sensitivity_label`** = `PHI` when `phi_field_count > 0`, else `De-identified`.
- **Research subset** = 25% of patients (`--research-fraction`, deterministic `sha256("research:seed:patient_id")` order). For these patients:
  - payload `patient` block keeps only `patient_key` (HMAC-SHA256, 16 hex), `age_band`, `gender` -> `phi_field_count = 0`, label `De-identified`;
  - `research_deidentified.csv` has: `patient_key, encounter_key, age_band, gender, encounter_class_observed, encounter_date (YYYY-MM-DD), vitals, vital_abnormality_score, completeness_ratio, urgency_label, sensitivity_label, phi_field_count`. No names, SSN, address, ZIP, coordinates, birth date, or raw IDs;
  - `phi_key_map.csv` (local only, gitignored) maps hashed keys back to Synthea IDs for audit.
- The salt is `DEFAULT_DEID_SALT` in `pipeline/labeling.py`. Change it (`--salt`) for any real PHI.

---

## 5. Failure and noise simulation (test split only)

- **Split**: grouped by `PATIENT`, 80/20, stratified by each patient's highest tier (`sha256("split:seed:patient_id")` ordering). `verify_dataset.py` asserts zero patient overlap and one split per patient.
- **Injection**: 12% of test rows (`--noise-fraction`, target 10-15%). Rows and types are chosen by `sha256("noise-select:seed:type:encounter_id")`; type quotas apply to the corrupted rows.

| corruption_type | simulated_failure_class | Target share of corrupted | Effect on the record | Feature that moves |
|---|---|---|---|---|
| `masked_encounter_class` | processing | 35% | `encounter_class_observed = "unknown"`, payload class null | class feature missing; ML must use vitals/conditions |
| `vital_dropout` | storage_dependency | 20% (rows with >= 1 vital only) | 1-2 present vitals set to NULL | `completeness_ratio` drops, `vital_count` drops |
| `stale_timestamp` | ingestion | 25% | encounter start moved 72-240 h earlier | `record_age_hours` grows |
| `format_anomaly` | invalid_format | 20% | payload JSON truncated at 60% | `schema_valid = False`, `payload_size_bytes` drops |

Measured mix at seed 42 (1,417 corrupted rows): masked 496, stale 355, vital_dropout 283, format_anomaly 283. If too few test rows have vitals, the `vital_dropout` shortfall is filled with masked rows.

Ground-truth labels are **not** changed; features are recomputed from the degraded record. Train rows stay clean (asserted).

Note on `record_age_hours`: Synthea history spans ~2006-2026, and the anchor is the day after the latest encounter, so clean records are 0 to ~230k hours old (a backfill view). A stale record is 72-240 h older than its clean value.

---

## 6. Exports

### 6.1 ML feature tables (`features_train|test.parquet` and `.csv`)

One row per encounter. Columns:

| Group | Columns |
|---|---|
| IDs | `encounter_id`, `patient_id`, `split` |
| Observed metadata | `encounter_class_observed`, `encounter_start_utc`, `encounter_duration_min` |
| Vitals | `heart_rate`, `systolic_bp`, `diastolic_bp`, `respiratory_rate`, `spo2`, `temperature`, `vital_count` |
| Vital features | `vital_abnormality_score`, `vital_abnormality_sum`, `abnormal_vital_count`, `critical_vital_count` |
| Activity | `condition_count`, `critical_condition_flag`, `urgent_condition_flag`, `observation_count`, `medication_count`, `procedure_count`, `careplan_count` |
| Operational | `record_age_hours`, `completeness_ratio`, `phi_field_count`, `payload_size_bytes`, `schema_valid` |
| Sensitivity | `sensitivity_label` |
| Ground truth | `urgency_label`, `urgency_id` (P0=0, P1=1, P2=2), `urgency_reason` |
| Simulation | `is_corrupted`, `corruption_type`, `simulated_failure_class`, `in_research_subset` |

`MODEL_FEATURE_COLUMNS` in `pipeline/features.py` lists the 25 allowed model inputs. **Do not** train on `urgency_reason`, IDs, split, sensitivity label, or simulation columns.

### 6.2 Queue backlog (`queue_backlog.jsonl` + `.csv`)

3000 messages (`--queue-size`, 1000-5000), deterministic sample with a 20% P0 / 30% P1 / 50% P2 target (P0 oversampled so the prioritization metric has support). One JSON object per line:

`message_id`, `fifo_sequence` (1..N in arrival order), `enqueue_ts`, `encounter_id`, `patient_key`, `recommended_queue` (`critical`/`urgent`/`standard`), `priority_rank` (0/1/2), `sensitivity_label`, `is_corrupted`, `simulated_failure_class`, `sqs_fifo` (`MessageGroupId = patient_key`, `MessageDeduplicationId = payload_sha256`), `payload_sha256`, `payload` (JSON **text**; malformed on `invalid_format` rows on purpose), `features` (inference-time subset), `ground_truth` (**evaluation only**).

Replay: FIFO baseline consumes in `fifo_sequence` order from one queue; AI-prioritized recovery routes by `recommended_queue` / `priority_rank`, deduplicates on `MessageDeduplicationId`, and uses the same payloads. Compare P0 wait time / P0 completion before P1-P2, and handling of corrupted messages.

---

## 7. Action audit log

- `ACTION_LOG.md` (tracked, human-readable) and `logs/action_audit_log.jsonl` + `.csv` (ignored, machine-readable).
- Every script step logs: `timestamp_utc, run_id, actor, action_type, command_or_function, input_artifacts, output_artifacts, row_counts_before_after, sha256_checksums, status, notes`.
- Actor: `SYNTHEA_ACTOR` env var, else OS user (`--actor` on every script).
- Manual entry:

```bash
python -m pipeline.audit log --actor Prashil --action-type manual_setup \
  --command "Installed Temurin JDK 21 and verified java -version" --status success \
  --notes "Rollback: uninstall JDK"
python -m pipeline.audit summary --last 15     # console table
python -m pipeline.audit render                # rebuild ACTION_LOG.md + CSV from JSONL
```

- In code, wrap a function with `@audited("action_type")` (see `verify_dataset.py`) or call `AuditLogger().log(...)`.
- Machine paths are removed before writing: the repo root becomes `<repo>`, the user home becomes `~`, and other absolute paths become `<local>`. Logs stay portable and safe to commit.

---

## 8. Repository hygiene (`.gitignore`)

Ignored: `output/`, `vendor/` + `*.jar`, all data dumps (`*.csv`, `*.json`, `*.jsonl`, `*.parquet`, `*.xlsx`, ...), `logs/`, `phi_key_map.csv`, secrets/`.env`/AWS credentials, JVM/Maven/Gradle build dirs, virtualenvs, OS/IDE files, caches and DB files. Database files (`*.db`, `*.sqlite*`, `*.duckdb`, `*.sql`, dumps, `pgdata/`, `local_db/`, ...) are ignored, but migration and schema SQL stay trackable (`!**/migrations/**`, `!**/schema*.sql`). Tracked: `*.py`, `README.md`, `ACTION_LOG.md`, `docs/`, `config/synthea.properties.example`, `requirements.txt`, `.gitignore`, and small fixtures under `fixtures/` if added.

`logs/action_audit_log.jsonl` is **ignored on purpose**: it holds local paths and run IDs. `ACTION_LOG.md` carries the same information in readable form and is committed. To share the JSONL/CSV with the team, attach it to the review mail.

---

## 9. Verification

```bash
python verify_dataset.py      # hard checks + docs/EXPERIMENT_SUMMARY.md
```

Hard checks: all artifacts exist; unique encounter IDs; no encounter or patient shared between train and test; labels valid; rules reproduce labels on all uncorrupted rows; train has no corrupted rows and always `schema_valid`; 10-15% of test corrupted; research subset 20-30% of patients with zero identifier columns and `phi_field_count = 0`; queue JSONL schema, order, queue mapping, malformed payloads == `invalid_format` count. The report also includes class balance, label rule breakdown, sensitivity table, failure-injection table, feature summary by tier, null rates, and sample P0/P1/P2 rows.

Result at seed 42: 24/24 checks pass. Re-applying the static rule to the **degraded** features disagrees with the preserved label on 4.16% of corrupted test rows (59 rows); this is the gap the ML model and recovery agent must close.

One-off learnability check (not part of the repo; scikit-learn `HistGradientBoostingClassifier` on `MODEL_FEATURE_COLUMNS`, class = `urgency_id`): clean test rows macro-F1 0.987 (accuracy 0.995); corrupted test rows only macro-F1 0.879, P0 recall 0.62. So the exported features are learnable and failure injection really degrades the P0 signal.

## 10. Phase 2 foundation (branch `feat/phase2-ml-recovery-orchestrator`)

Phase 2 adds model training (`train_model.py`), failure detection (7 classes), deterministic priority scoring, a hard privacy policy gate, recovery plans, post-recovery verification, repeated-trial four-configuration evaluation, and CI (`pytest` + GitHub Actions). See `docs/PHASE2_ARCHITECTURE.md`, `docs/MODEL_RESULTS.md`, `docs/EXPERIMENT_RESULTS_PHASE2.md` and `docs/CONTRIBUTIONS.md`..

- Model protocol: Ablation A (metadata-only baseline), Ablation B (+ observed `encounter_class_observed`) and Ablation C (masked-aware indicators), with calibration, per-tier thresholds, per-tier precision/recall/F1, PR-AUC and ECE on clean, corrupted, full and corruption-subtype slices. Thresholds use a validation constraint of P0 recall >= 0.75, then maximise P0 F1.
- Selection: within Ablation C, maximise corrupted P0 F1, then macro-F1, then P0 recall. The selected precision-weighted decision tree (corrupted P0 precision 1.000, recall 0.607, F1 0.755) has few false P0 alerts, so replay P0 placement and deadline success are better. The recall-first two-stage model (recall 0.836, precision 0.141, F1 0.241) is kept as an ablation alternative only; its false P0 alerts on masked-class rows lower replay P0 placement and deadline success.
- Trade-off (replay, 3 seeds, 5 trials; synthetic data only):

| Model | Role | Corrupted P0 precision | Corrupted P0 recall | Corrupted P0 F1 | Overall deadline success | P0 deadline success | P0 in first 100 | Mean MTTR overall (sim min) | P99 MTTR overall (sim min) | Privacy violations |
|---|---|---|---|---|---|---|---|---|---|---|
| `decision_tree` (isotonic) | Selected (precision-weighted) | 1.000 | 0.607 | 0.755 | 0.929 (seed 42: 0.9292) | 0.965 (seed 42: 0.9667) | 98 | 44.0 | 66.9 | 0 |
| `two_stage_lr_rf` | Recall-first alternative (ablation only) | 0.141 | 0.836 | 0.241 | 0.878 | 0.951 | 80 | 32.8 | 53.7 | 0 |
- The Logistic Regression screener in `two_stage_lr_rf` can print a convergence warning (`max_iter=3000`). The warning is non-blocking and does not change the reported metrics or the selected model.
- Replay configurations: FIFO baseline, generic self-healing, clinical-priority-only, and Proposed Framework. Only the Proposed Framework enforces the hard privacy gate. Routing never reads ground truth, benchmark truth or Phase 1 rule outputs.
- Benchmark: 5 repeated trials on the 3,000-message backlog with all 7 failure classes and injected unauthorized-destination/unencrypted payloads.

```bash
python train_model.py --seed 42     # needs output/processed/features_*.parquet
python evaluate_recovery.py --trials 5 --seed 42   # needs queue_backlog.jsonl + model artifact
python -m pytest -q                 # unit tests, no data needed
```

Model artifacts, metrics and plots go to `artifacts/` (gitignored). The tracked summaries are `docs/MODEL_RESULTS.md`, `docs/EXPERIMENT_RESULTS_PHASE2.md`, `docs/EXPERIMENT_RESULTS_PHASE2.csv` and `docs/EXPERIMENT_RESULTS_PHASE2.jsonl`.

## 11. Reproducibility note

Synthea with a fixed jar, seed, reference date and `thread_pool_size=1` reproduces the same cohort scale; small +/- differences in generated row counts are possible (observed: 68,839 vs 68,840 encounters between two runs). All sampling in this repo uses SHA-256 ordering on `(purpose, seed, id)`, so given the same CSV input, `build_dataset.py` and `verify_dataset.py` reproduce the same split, noise set, research subset and queue batch on any OS.
