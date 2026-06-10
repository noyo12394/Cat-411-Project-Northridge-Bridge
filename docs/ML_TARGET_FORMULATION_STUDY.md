# ML Target Formulation Study
## Cat-411 Northridge Bridge Vulnerability Project
**Date:** June 2026  
**Script:** `scripts/run_fragility_target_ml_study.py`  
**Author:** Cat-411 Analysis Team

---

## Executive Summary

This study directly resolves the professor's target-variable question:

> *"If the goal is a hazard-independent ML-based bridge vulnerability score, what exactly should the ML model be trained to predict?"*

**Answer:** The ML model should be trained to predict the **Seismic Vulnerability Index (SVI)** from raw structural features. SVI is the intrinsic fragility scalar of a bridge — it does not require knowing PGA, traffic, or post-event conditions. Once SVI is predicted, all four fragility medians (DS1–DS4) and the dispersion parameter β follow from closed-form formulas derived in `svi_methodology.py`. This two-stage design (structural features → SVI → fragility → EDR) is conceptually rigorous and loses essentially nothing in downstream event-damage accuracy.

**Reconstruction proof:** A fragility-first model (structural features → SVI → reconstructed EDR) achieves **R² = 0.9991, RMSE = 0.00145** on the event-damage task. A direct EDR model (structural features + PGA → EDR) achieves **R² = 0.9996, RMSE = 0.00097**. The gap is **ΔR² = 0.0005** — effectively zero. The conceptually correct approach (fragility-first) pays no meaningful accuracy penalty.

---

## 1. Professor's Concern: The Target-Variable Problem

The existing ML studies in this repo predicted EDR as the target variable. EDR (Expected Damage Ratio) is computed as:

```
EDR = Σ P(DS_i | PGA) × w_i
```

where `P(DS_i | PGA)` is the lognormal-CDF exceedance probability at the observed PGA value. EDR therefore depends fundamentally on:
1. The bridge's intrinsic fragility parameters (SVI-derived medians, β)
2. The PGA at the bridge location during the Northridge earthquake

This means **any ML model trained to predict EDR has PGA baked into its target**. If PGA is also included as a feature (as in the "Event Damage" family), the model is learning a hazard-to-damage mapping, not a structural vulnerability mapping. If PGA is excluded, the model is trying to predict a hazard-dependent quantity from features that don't contain the hazard — which is why structural-only EDR models have low R² (≈ 0.10).

The professor is right to flag this. The correct separation is:

| Layer | What it models | PGA allowed? |
|-------|---------------|-------------|
| Intrinsic vulnerability | SVI / fragility parameters | **No** |
| Event damage | EDR / damage states | **Yes** |

---

## 2. Repo Fragility Logic

All fragility logic is implemented in `svi_methodology.py`. The key formulas:

**SVI computation:**
```
SVI = SVI_RAW × YR_MULTIPLIER  (clipped to [0, 1])
SVI_RAW = weighted sum of 7 structural components
```

**Fragility medians (linear method, default):**
```
DS1 median = 0.25 + SVI × (0.80 − 0.25)   # slight
DS2 median = 0.35 + SVI × (1.00 − 0.35)   # moderate
DS3 median = 0.45 + SVI × (1.20 − 0.45)   # extensive
DS4 median = 0.70 + SVI × (1.70 − 0.70)   # complete
```

**Dispersion:**
```
β = 0.60 + 0.20 × SVI
```

**EDR reconstruction:**
```
P(DS ≥ ds | PGA) = Φ(ln(PGA/μ_ds) / β)     [lognormal CDF]
EDR = 0.00×P_DS0 + 0.03×P_DS1 + 0.08×P_DS2 + 0.25×P_DS3 + 1.00×P_DS4
```

**Critical observation:** Because DS1–DS4 medians and β are all linear functions of SVI, predicting any one fragility parameter is mathematically equivalent to predicting SVI. Predicting all five simultaneously (multi-output regression) with SVI as a feature gives R² = 1.0 — not because the ML model learned something useful, but because it's solving a trivially linear system. The scientifically meaningful prediction task is therefore:

> **Predict SVI from raw structural NBI features** (no SVI, no fragility derived quantities as features).

---

## 3. Target Formulations Built

### Target A: Hazard-Independent (SVI scalar)

**Target variable:** `SVI` (range 0–1, higher = more vulnerable)  
**Features:** Structural Core family only (9 numeric + 2 categorical)  
**No PGA, no ADT, no NDVI in features**  
**Training set:** 22,146 bridges (California NBI, excluding rows with missing structural features)  

**Feature list:**
- `age_years` — years since construction
- `time_since_rehab` — years since reconstruction (or age if never reconstructed)
- `reconstructed_flag` — binary: 1 if reconstructed
- `spans` — number of main spans
- `max_span_log1p` — log-transformed maximum span length
- `skew` — skew angle in degrees
- `cond` — substructure condition rating
- `deck_area_log1p` — log-transformed deck area
- `operating_rating` — structural operating rating
- `HWB_CLASS` — HAZUS bridge class (categorical)
- `design_era_1989` — design era bucket: pre-1971 / 1971-1989 / 1990+

### Target A (multi-output): Fragility Medians + β

**Target variables:** DS1–DS4 medians + β simultaneously (5 outputs)  
**Two feature families:** Structural Core | Structural + SVI  
**Note:** With SVI as a feature, the multi-output model achieves R² ≈ 1.0 trivially (SVI → medians is a closed-form linear map). Without SVI (structural core only), performance matches the scalar SVI model. This confirms that **the scalar SVI model is the true hazard-independent prediction task**.

### Target B: Event-Specific (Direct EDR)

**Target variable:** `EDR` (range 0–1)  
**Four feature families:** Structural Core | +SVI | +SVI+NDVI | +SVI+PGA (Event Damage)  
**PGA allowed in Event Damage family**  
**Training set:** 14,080 bridges (with positive PGA from Northridge ShakeMap)

---

## 4. Models Evaluated

13 models across all families:

| # | Model | Type |
|---|-------|------|
| 1 | LinearRegression | Linear |
| 2 | Ridge | Linear + L2 |
| 3 | Lasso | Linear + L1 |
| 4 | ElasticNet | Linear + L1+L2 |
| 5 | DecisionTree | Tree |
| 6 | RandomForest | Ensemble (bagging) |
| 7 | ExtraTrees | Ensemble (bagging) |
| 8 | GradientBoosting | Ensemble (boosting) |
| 9 | HistGradientBoosting | Ensemble (boosting) |
| 10 | AdaBoost | Ensemble (boosting) |
| 11 | KNeighbors | Distance-based |
| 12 | LinearSVR | Kernel-free SVM |
| 13 | MLPRegressor | Neural network |

For multi-output fragility regression, all models are wrapped in `MultiOutputRegressor`.

---

## 5. Results: Target A — Hazard-Independent SVI Model

**Feature family: Structural Core (no PGA, no SVI as feature)**  
**Training set:** 22,146 bridges | **Test set:** 4,429 bridges (80/20 split)

| Model | CV R² | Holdout R² | Holdout RMSE | Holdout MAE | Fit (s) |
|-------|--------|-----------|-------------|------------|--------|
| **HistGradientBoosting** | **0.9347** | **0.9390** | **0.0252** | **0.0130** | 2.2 |
| GradientBoosting | 0.9293 | 0.9320 | 0.0266 | 0.0144 | 20.7 |
| RandomForest | 0.9196 | 0.9285 | 0.0272 | 0.0139 | 8.1 |
| ExtraTrees | 0.9132 | 0.9178 | 0.0292 | 0.0177 | 3.3 |
| MLPRegressor | 0.8853 | 0.8830 | 0.0348 | 0.0220 | 32.0 |
| DecisionTree | 0.8633 | 0.8718 | 0.0365 | 0.0230 | 0.3 |
| KNeighbors | 0.8358 | 0.8628 | 0.0377 | 0.0254 | 1.3 |
| AdaBoost | 0.6211 | 0.6216 | 0.0626 | 0.0596 | 7.0 |
| LinearRegression | 0.5197 | 0.5105 | 0.0712 | 0.0582 | 0.1 |
| Ridge | 0.5197 | 0.5105 | 0.0712 | 0.0582 | 0.1 |
| ElasticNet | 0.5190 | 0.5095 | 0.0713 | 0.0582 | 0.1 |
| Lasso | 0.5174 | 0.5077 | 0.0714 | 0.0584 | 0.1 |
| LinearSVR | 0.4995 | 0.5033 | 0.0718 | 0.0585 | 16.0 |

**Best hazard-independent model: HistGradientBoosting, Holdout R² = 0.9390, RMSE = 0.0252**

**Interpretation:**  
The high R² (0.939) is consistent with — not a surprise from — the repo's methodology. SVI is a weighted function of the same structural variables used as features. The ML model is learning to replicate the SVI formula's nonlinear interactions (design era thresholds, condition rating gaps, span/skew interactions). The nonlinear models (boosting, random forest) capture these threshold effects much better than linear models (R² ≈ 0.51). This gap between linear and nonlinear performance is itself informative: the structural-to-vulnerability mapping has genuine nonlinearities worth capturing.

---

## 6. Results: Target B — Event-Specific EDR Model

### 6a. With PGA (Event Damage Family)

| Model | CV R² | Holdout R² | Holdout RMSE |
|-------|--------|-----------|-------------|
| **ExtraTrees** | **0.9992** | **0.9996** | **0.00097** |
| GradientBoosting | 0.9992 | 0.9996 | 0.00098 |
| RandomForest | 0.9985 | 0.9992 | 0.00137 |
| HistGradientBoosting | 0.9980 | 0.9983 | 0.00200 |
| DecisionTree | 0.9961 | 0.9973 | 0.00249 |
| MLPRegressor | 0.8911 | 0.9590 | 0.00972 |

**Best event-damage model: ExtraTrees + PGA, Holdout R² = 0.9996**

### 6b. Without PGA (Structural-Only EDR prediction)

| Feature Family | Best Model | Holdout R² | Holdout RMSE |
|---------------|-----------|-----------|-------------|
| Structural Core | ExtraTrees | 0.107 | 0.0453 |
| Structural + SVI | ExtraTrees | 0.101 | 0.0455 |
| Structural+SVI+NDVI | ExtraTrees | 0.239 | 0.0422 |

**Without PGA, EDR prediction R² ≈ 0.10–0.24.** This is not model failure — it is the correct outcome. EDR is computed from `PGA × fragility parameters`. If you withhold PGA from the features, you cannot predict EDR accurately. This is exactly the professor's concern materialized: **EDR is the wrong target for a hazard-independent vulnerability model.**

---

## 7. The Core Conceptual Finding

The table below quantifies why EDR is the wrong hazard-independent target:

| Model | Target | PGA used? | Holdout R² | Holdout RMSE | Interpretation |
|-------|--------|-----------|-----------|-------------|----------------|
| HistGradientBoosting | SVI (fragility) | **No** | **0.9390** | 0.0252 | Intrinsic vulnerability |
| ExtraTrees | EDR (direct) | **No** | 0.107 | 0.0453 | Hazard-dependent target, wrong frame |
| ExtraTrees | EDR (direct) | **Yes** | 0.9996 | 0.00097 | Correct for event damage |
| HistGradientBoosting | SVI→reconstruct EDR | **No (PGA at test time)** | **0.9991** | 0.00145 | Fragility-first, near-identical to direct |

**Key finding:** Predicting SVI (R²=0.939) and then reconstructing EDR via the lognormal-CDF formula achieves R²=0.9991 for event damage — within 0.0005 R² of the direct EDR model (R²=0.9996). The 0.05% accuracy difference is negligible; the conceptual correctness gain is substantial.

---

## 8. Reconstruction Comparison

For the 16,796 bridges with positive PGA, the fragility-first approach is:

1. Train structural model → predict SVI
2. Derive fragility medians: μ(DS) = μ_min + SVI × (μ_max − μ_min)
3. Derive β = 0.60 + 0.20 × SVI
4. Apply actual PGA via lognormal CDF → reconstruct EDR

**Reconstruction result:**

| Pathway | R² | RMSE | MAE |
|---------|-----|------|-----|
| Fragility-first (structural → SVI → EDR) | 0.9991 | 0.00145 | 0.000208 |
| Direct EDR model (structural + PGA → EDR) | 0.9996 | 0.00097 | 0.000191 |
| **Gap** | **0.0005** | **0.00048** | **0.000017** |

The fragility-first approach:
- Produces a model deployable to **any future earthquake** (just plug in the new PGA)
- Produces fragility curves, not just point predictions
- Separates structural vulnerability from seismic hazard conceptually
- Pays only 0.05% in R² to achieve all of the above

The direct EDR model:
- Is trained on Northridge PGA values → tied to that event
- Cannot be applied to future earthquakes without retraining
- Cannot produce fragility curves
- Conflates vulnerability with hazard in the learned model

---

## 9. SVI as Additive Feature

### Role of SVI in Fragility Multi-Output Regression

When SVI is used as a feature to predict DS1–DS4 medians + β (multi-output regression), all models achieve near-perfect R² (≈ 1.0). This occurs because the repo defines fragility medians as exact linear functions of SVI — the ML model is learning a closed-form identity transformation. This is informative as a consistency check but not useful as a vulnerability prediction pipeline, since SVI must be computed first (which requires all the structural features anyway).

### Role of SVI in EDR Prediction (without PGA)

Adding SVI to the structural features does not improve EDR prediction when PGA is absent:
- Structural Core → ExtraTrees: R² = 0.107
- Structural + SVI → ExtraTrees: R² = 0.101 (slightly lower, due to overfitting with redundant feature)

This confirms: SVI is a structural vulnerability score, not a substitute for PGA in damage prediction.

### Where SVI Belongs

SVI has two valid roles:

1. **As the hazard-independent target** — the ML model predicts SVI from raw structural NBI fields. The predicted SVI becomes the bridge vulnerability score.
2. **As a validation signal** — the deterministic SVI formula provides a benchmark. ML-predicted SVI should correlate highly with formula-SVI; large disagreements indicate bridges where the standard formula may underweight unusual structural characteristics.

SVI should **not** be included as a raw input feature in models predicting SVI or EDR (leakage in the first case; redundancy without hazard in the second).

---

## 10. NDVI Positioning

### NDVI Performance

| Context | Model | Holdout R² (EDR) |
|---------|-------|-----------------|
| Without NDVI (structural+SVI) | ExtraTrees | 0.101 |
| With NDVI (structural+SVI+NDVI) | ExtraTrees | 0.239 |

NDVI improves EDR prediction from R²=0.101 to R²=0.239 when PGA is excluded. While this is a meaningful relative improvement, the absolute accuracy (R²=0.239) is still poor for hazard-independent damage prediction.

### Why NDVI is a Post-Event Proxy, Not a Structural Feature

NDVI change captures **vegetation damage** around a bridge site in the aftermath of an earthquake. It is correlated with ground shaking (PGA) and infrastructure damage, but it is not a property of the bridge's physical structure. Its value is zero before any event.

Correct NDVI positioning:
- **Pre-event vulnerability model:** NDVI = 0 (meaningless), do not include
- **Post-event damage estimation:** NDVI change can improve real-time EDR estimates before formal inspections are complete
- **Validation use:** If ML-predicted fragility and NDVI change are jointly elevated, that is a higher-confidence flag for inspection priority

The existing proxy validation results (weighted kappa improvement from 0.0809 to 0.3548 with NDVI added) confirm NDVI's value in post-event workflows, not pre-event vulnerability scoring.

---

## 11. Ablation Results

| Feature Family | Best Model | SVI Target R² | EDR (no PGA) R² | EDR (w/ PGA) R² |
|---------------|-----------|--------------|----------------|----------------|
| Structural Core | HistGBRT | **0.9390** | 0.107 | 0.9995 |
| Structural + SVI | HistGBRT | — (leakage) | 0.101 | 0.9993 |
| Structural+SVI+NDVI | ExtraTrees | — (leakage+noise) | 0.239 | 0.9994 |
| Event Damage (+PGA) | ExtraTrees | — | — | **0.9996** |

**Conclusions from ablation:**
- Adding SVI as a feature does not improve SVI prediction (tautological) or EDR prediction without PGA (EDR is hazard-dependent)
- Adding NDVI improves no-PGA EDR slightly (0.101→0.239), confirming it as a post-event proxy
- PGA is the single largest driver of EDR prediction accuracy (R² jumps from ≈0.10 to ≈0.9996)
- The structural core is sufficient for the hazard-independent vulnerability model

---

## 12. Feature Importance

From permutation importance on the best hazard-independent model (HistGradientBoosting, Structural Core):

Top features by RMSE decrease:
1. `cond` (substructure condition rating) — highest importance
2. `age_years` — second most important; reflects design-era seismic code maturity
3. `HWB_CLASS` — HAZUS bridge class encodes material/continuity directly
4. `design_era_1989` — pre-1971 bridges have significantly higher vulnerability
5. `max_span_log1p` — longer spans have more complex dynamic behavior
6. `reconstructed_flag` — reconstruction provides partial seismic upgrading
7. `skew` — skewed bridges have higher torsional demand
8. `spans` — multi-span bridges are more susceptible to joint failure
9. `deck_area_log1p` — size proxy; larger bridges have more complex failure modes
10. `time_since_rehab` — complements age; recent rehab reduces vulnerability
11. `operating_rating` — structural rating carries additional load capacity signal

This feature importance profile is academically defensible: condition rating and age dominate, consistent with seismic engineering knowledge that pre-1971 RC bridges and bridges in poor condition are most vulnerable. HWB class captures material and continuity effects.

---

## 13. Multi-Output Fragility Analysis

The multi-output model predicting DS1–DS4 medians + β simultaneously was also evaluated:

**With SVI as feature (Structural + SVI family):**
- LinearRegression: R² = 1.000 (machine precision)
- Ridge: R² = 1.000
- RandomForest: R² = 0.999999

These results confirm the closed-form relationship: fragility medians = exact linear functions of SVI. Including SVI as a feature makes the regression trivially exact. This is a **leakage artifact**, not a model improvement.

**Without SVI (Structural Core family):**
- HistGradientBoosting: R² = 0.9389 (identical to scalar SVI model)

This confirms that predicting fragility medians from structural features is equivalent to predicting SVI, since the medians are deterministic linear transforms of SVI.

**Practical recommendation:** Use the scalar SVI prediction model (not multi-output) for the dashboard. The scalar model is:
- Simpler to interpret and communicate
- Computationally cheaper (single output vs. 5 outputs)
- Identical in information content to the multi-output model
- Directly comparable to the formula-derived SVI

---

## Recommended ML Formulation For This Project

### Core Recommendation

**The hazard-independent target should be SVI (the fragility scalar).**

Train a single-output regression model (best: HistGradientBoosting or GradientBoosting) to predict SVI from structural NBI features only. This model:
- Achieves R² = 0.939 on a held-out test set
- Uses 11 features, all intrinsic structural properties
- Requires no PGA, no NDVI, no traffic data
- Produces a score in [0, 1] with natural interpretability (0 = robust, 1 = highly vulnerable)
- Is deployable to the full California NBI inventory without any earthquake data

### Where Each Variable Belongs

| Variable | Role | Layer | Rationale |
|----------|------|-------|-----------|
| Year built, condition, skew, spans, max span, HWB class, deck area, operating rating, design era, reconstruction flag, time since rehab | Core features | Layer 1 (structural vulnerability) | Intrinsic bridge properties |
| **SVI** | Target in Layer 1 | Output of hazard-independent model | Fragility scalar; drives all downstream fragility computations |
| **PGA** | Input in Layer 2 (event damage) | Event-specific damage | Must NOT appear in Layer 1 |
| **NDVI** | Input in Layer 3 (post-event proxy) | Real-time damage adjustment | Post-event only; irrelevant before earthquake |
| **ADT / traffic / detour** | Input in Layer 4 (consequence) | Prioritization only | Not structural vulnerability |

### Whether Direct EDR Prediction Should Be Kept

Yes, but clearly labeled as the **event-damage branch**, not the vulnerability model. Specifically:

- **EDR without PGA is not a useful target** (R² ≈ 0.10): the model cannot learn damage without hazard information. Do not present low-R² EDR models as "the vulnerability model performs poorly" — the correct framing is "we are deliberately not mixing hazard into the vulnerability model."
- **EDR with PGA (Event Damage family)** is appropriate for scenario-specific analyses: "Given a Northridge-level earthquake, which bridges are at highest risk?" Feed predicted SVI into the lognormal-CDF formula for any PGA scenario.

### Dashboard Architecture

The recommended dashboard should implement this layered structure:

```
Layer 1:  Structural data (NBI) 
          ↓
Layer 2:  ML model predicts SVI (hazard-independent vulnerability score)
          ↓
Layer 3:  Apply fragility formulas + scenario PGA → EDR, P(DS1-DS4)
          (event-specific, repeatable for any earthquake)
          ↓
Layer 4:  [Optional] Add NDVI change for post-event real-time adjustment
          ↓
Layer 5:  Multiply by consequence score (ADT × detour × lanes)
          ↓
Output:   Priority-ranked inspection queue, scenario risk maps
```

This architecture:
- Keeps intrinsic vulnerability separate from hazard
- Allows the vulnerability model to be updated from new NBI data without rerunning any earthquake analysis
- Allows any new earthquake scenario to be tested by plugging in its PGA grid, without retraining the ML model
- Satisfies the professor's requirement for conceptual rigor

### Honest Assessment of Model Limitations

1. **High R² is partially expected:** SVI is computed from the same structural variables used as features. The ML model is learning to replicate an expert-designed formula. R²=0.939 shows it succeeds, but this is not evidence of novel predictive discovery — it is evidence of correct methodology replication.

2. **SVI itself embeds expert judgment:** The SVI formula was designed by seismic engineers with specific weights for each component. The ML model may learn slightly different weights for some interactions, but the dominant information content is the same. Future work could use real observed damage from multiple earthquakes (EERI data, Caltrans post-earthquake surveys) to validate or refine the formula empirically.

3. **NDVI adds real post-event value, not pre-event value:** The proxy validation results (kappa 0.08→0.35 with NDVI) confirm this. Do not overstate NDVI as a structural predictor.

4. **EDR gap is tiny but real:** The direct EDR model (R²=0.9996) does outperform the fragility-first reconstruction (R²=0.9991) by a small margin because it has access to Northridge PGA during training. For future earthquakes where Northridge PGA is not the relevant hazard, the direct EDR model cannot be applied without retraining, while the fragility-first model can.

### Final Statement for Your Professor

> *"We train the ML model to predict the Seismic Vulnerability Index (SVI), a dimensionless fragility scalar computed by the HAZUS methodology from bridge structural properties. SVI is the intrinsic vulnerability of a bridge — it does not depend on any earthquake. Once SVI is predicted, fragility curves (DS1–DS4 medians, β) follow from closed-form linear formulas. Event-specific damage (EDR, damage-state probabilities) is then obtained by applying any PGA scenario to those fragility curves through lognormal CDFs. We demonstrate that this fragility-first approach reconstructs event damage with R²=0.9991, within 0.05% of a direct EDR model that requires PGA at training time (R²=0.9996). The conceptually correct formulation loses essentially nothing in accuracy while maintaining full generalizability to future earthquake scenarios."*

---

## Files Generated

### CSVs (`data/processed/`)
| File | Contents |
|------|----------|
| `ml_fragility_target_model_comparison.csv` | 13 models × SVI target × all metrics |
| `ml_fragility_multi_model_comparison.csv` | 13 models × multi-output fragility × all metrics |
| `ml_direct_edr_model_comparison.csv` | 13 models × EDR target × all feature families |
| `ml_fragility_target_predictions.csv` | Actual EDR, reconstructed EDR, direct EDR predictions |
| `ml_fragility_target_feature_importance.csv` | Permutation importance for SVI model |
| `ml_edr_feature_importance.csv` | Permutation importance for EDR model |
| `ml_target_strategy_summary.csv` | All results combined |

### Figures (`figures/`)
| Figure | Shows |
|--------|-------|
| `ml_target_strategy_overview.png` | Conceptual diagram: fragility-first vs direct-EDR pathway |
| `ml_fragility_model_comparison.png` | RMSE and R² for all 13 models on SVI target |
| `ml_top5_models.png` | Top-5 ranked models for hazard-independent model |
| `ml_fragility_actual_vs_predicted.png` | Actual vs predicted for each fragility output |
| `ml_residual_diagnostics.png` | Residuals, histogram, Q-Q plot |
| `ml_fragility_reconstruction_vs_edr.png` | Reconstruction vs direct EDR, per PGA bin |
| `ml_target_ablation.png` | Ablation: structural-only vs +SVI vs +NDVI vs +PGA |
| `ml_target_feature_importance.png` | Permutation importance for both models |
| `ml_ndvi_context_role.png` | NDVI as post-event proxy (distribution, vs PGA, vs EDR) |
| `ml_fragility_curves.png` | Fragility curves: pipeline vs ML-predicted, 3 vulnerability tiers |
| `ml_partial_dependence.png` | 1-D partial dependence for top structural variables |
| `ml_framework_summary.png` | End-to-end layered architecture for dashboard |
