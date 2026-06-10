#!/usr/bin/env python3
"""
run_fragility_target_ml_study.py

Resolves the target-variable problem for the Cat-411 Northridge Bridge
vulnerability project.

TWO target formulations compared:
  A. HAZARD-INDEPENDENT (Fragility):
       Predict intrinsic fragility parameters (SVI scalar + DS1-DS4 medians
       + beta) from structural features only.  No PGA, no ADT, no NDVI in
       the core model.
  B. EVENT-SPECIFIC (Direct EDR):
       Predict EDR from structural features + PGA.  This model is intentionally
       hazard-inclusive and serves as the comparison / event-damage branch.

Answers the professor's question:
  "What should the ML model be trained to predict?"

Usage:
  python scripts/run_fragility_target_ml_study.py

Outputs (data/processed/ and figures/):
  ml_fragility_target_model_comparison.csv
  ml_fragility_target_predictions.csv
  ml_fragility_target_feature_importance.csv
  ml_direct_edr_model_comparison.csv
  ml_target_strategy_summary.csv
  ml_target_strategy_overview.png
  ml_fragility_model_comparison.png
  ml_fragility_actual_vs_predicted.png
  ml_fragility_reconstruction_vs_edr.png
  ml_target_ablation.png
  ml_target_feature_importance.png
  ml_ndvi_context_role.png
  ml_fragility_curves.png
  ml_partial_dependence.png
  ml_residual_diagnostics.png
  ml_top5_models.png
  ml_framework_summary.png
"""

import os
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
import matplotlib.patches as mpatches
from matplotlib.lines import Line2D
import seaborn as sns
from scipy.stats import norm as sp_norm

from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler, OrdinalEncoder
from sklearn.compose import ColumnTransformer
from sklearn.model_selection import train_test_split, cross_validate, KFold
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.multioutput import MultiOutputRegressor
from sklearn.inspection import permutation_importance

from sklearn.linear_model import LinearRegression, Ridge, Lasso, ElasticNet
from sklearn.tree import DecisionTreeRegressor
from sklearn.ensemble import (
    RandomForestRegressor,
    ExtraTreesRegressor,
    GradientBoostingRegressor,
    HistGradientBoostingRegressor,
    AdaBoostRegressor,
)
from sklearn.neighbors import KNeighborsRegressor
from sklearn.svm import LinearSVR
from sklearn.neural_network import MLPRegressor

warnings.filterwarnings("ignore")

# ──────────────────────────────────────────────────────────────────────────────
# Paths
# ──────────────────────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent
PROC = ROOT / "data" / "processed"
FIGS = ROOT / "figures"
FIGS.mkdir(parents=True, exist_ok=True)

PLOT_STYLE = {
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "grid.alpha": 0.3,
    "font.size": 11,
}

# ──────────────────────────────────────────────────────────────────────────────
# Constants (from svi_methodology.py)
# ──────────────────────────────────────────────────────────────────────────────
FRAGILITY_MU_BOUNDS = {
    "DS1": (0.25, 0.80),   # slight
    "DS2": (0.35, 1.00),   # moderate
    "DS3": (0.45, 1.20),   # extensive
    "DS4": (0.70, 1.70),   # complete
}
DAMAGE_WEIGHTS = {0: 0.00, 1: 0.03, 2: 0.08, 3: 0.25, 4: 1.00}
REFERENCE_YEAR = 2025

# ──────────────────────────────────────────────────────────────────────────────
# Fragility / EDR reconstruction
# ──────────────────────────────────────────────────────────────────────────────

def reconstruct_edr(pga, mu1, mu2, mu3, mu4, beta):
    """Lognormal-CDF EDR reconstruction (replicates svi_methodology.py logic)."""
    pga = np.asarray(pga, dtype=float)
    safe_pga = np.where(pga > 0, pga, np.nan)

    def pexc(mu):
        return sp_norm.cdf(np.log(safe_pga / np.maximum(mu, 1e-6)) / np.maximum(beta, 0.01))

    p1 = np.where(np.isfinite(safe_pga), pexc(mu1), 0.0)
    p2 = np.where(np.isfinite(safe_pga), pexc(mu2), 0.0)
    p3 = np.where(np.isfinite(safe_pga), pexc(mu3), 0.0)
    p4 = np.where(np.isfinite(safe_pga), pexc(mu4), 0.0)

    pd0 = np.maximum(0.0, 1 - p1)
    pd1 = np.maximum(0.0, p1 - p2)
    pd2 = np.maximum(0.0, p2 - p3)
    pd3 = np.maximum(0.0, p3 - p4)
    pd4 = np.maximum(0.0, p4)
    tot = pd0 + pd1 + pd2 + pd3 + pd4
    tot = np.where(tot > 0, tot, 1.0)
    return (0.00 * pd0 + 0.03 * pd1 + 0.08 * pd2 + 0.25 * pd3 + 1.00 * pd4) / tot


# ──────────────────────────────────────────────────────────────────────────────
# Data loading + feature engineering
# ──────────────────────────────────────────────────────────────────────────────

def load_data():
    """Load ml_disciplined_training_dataset.csv (has all engineered features)."""
    src = PROC / "ml_disciplined_training_dataset.csv"
    if not src.exists():
        src = PROC / "bridges_with_edr.csv"
    print(f"[load]  reading {src.name} …", flush=True)
    df = pd.read_csv(src, low_memory=False)
    print(f"[load]  {len(df):,} rows, {df.shape[1]} columns", flush=True)
    return df


def engineer_features(df: pd.DataFrame) -> pd.DataFrame:
    """Add / repair feature columns needed for the study."""
    # ── year / age
    if "age_years" not in df.columns:
        yb = pd.to_numeric(df.get("YEAR_BUILT_027", df.get("year")), errors="coerce")
        df["age_years"] = REFERENCE_YEAR - yb.clip(1800, REFERENCE_YEAR)

    if "reconstructed_flag" not in df.columns:
        yr = pd.to_numeric(df.get("YEAR_RECONSTRUCTED_106", df.get("yr_recon")), errors="coerce")
        df["reconstructed_flag"] = (~yr.isna()).astype(int)

    if "time_since_rehab" not in df.columns:
        yr = pd.to_numeric(df.get("YEAR_RECONSTRUCTED_106", df.get("yr_recon")), errors="coerce")
        df["time_since_rehab"] = np.where(
            yr.notna(), REFERENCE_YEAR - yr.clip(1800, REFERENCE_YEAR), df["age_years"]
        )

    # ── geometric
    if "max_span_log1p" not in df.columns:
        ms = pd.to_numeric(df.get("MAX_SPAN_LEN_MT_048", df.get("max_span")), errors="coerce").fillna(0)
        df["max_span_log1p"] = np.log1p(ms)

    if "deck_area_log1p" not in df.columns:
        dw = pd.to_numeric(df.get("DECK_WIDTH_MT_052"), errors="coerce").fillna(0)
        sl = pd.to_numeric(df.get("STRUCTURE_LEN_MT_049"), errors="coerce").fillna(0)
        da = pd.to_numeric(df.get("DECK_AREA"), errors="coerce").fillna(dw * sl)
        df["deck_area_log1p"] = np.log1p(da)

    # ── design era
    if "design_era_1989" not in df.columns:
        yb_raw = pd.to_numeric(df.get("YEAR_BUILT_027", df.get("year")), errors="coerce")
        df["design_era_1989"] = pd.cut(
            yb_raw,
            bins=[-np.inf, 1970, 1989, np.inf],
            labels=["pre-1971", "1971-1989", "1990+"],
        ).astype(str)

    # ── condition
    if "cond" not in df.columns:
        c1 = pd.to_numeric(df.get("SUBSTRUCTURE_COND_060"), errors="coerce")
        c2 = pd.to_numeric(df.get("LOWEST_RATING"), errors="coerce")
        df["cond"] = c1.fillna(c2)

    # ── spans
    if "spans" not in df.columns:
        df["spans"] = pd.to_numeric(df.get("MAIN_UNIT_SPANS_045"), errors="coerce")

    # ── skew
    if "skew" not in df.columns:
        df["skew"] = pd.to_numeric(df.get("DEGREES_SKEW_034"), errors="coerce")

    # ── operating rating
    if "operating_rating" not in df.columns:
        df["operating_rating"] = pd.to_numeric(df.get("OPERATING_RATING_064"), errors="coerce")

    # ── HWB_CLASS  (fallback string)
    if "HWB_CLASS" not in df.columns:
        df["HWB_CLASS"] = "HWB14"

    # ── NDVI (optional; filled with 0 if missing)
    for col in ["ndvi_change", "ndvi_loss"]:
        if col not in df.columns:
            df[col] = 0.0

    # ── SVI
    if "SVI" not in df.columns:
        df["SVI"] = np.nan

    # ── fragility targets (must be present; derived from SVI in pipeline)
    for col in ["MU_DS1_LINEAR", "MU_DS2_LINEAR", "MU_DS3_LINEAR", "MU_DS4_LINEAR", "BETA_SVI"]:
        if col not in df.columns:
            df[col] = np.nan

    # ── EDR / pga
    if "EDR" not in df.columns:
        df["EDR"] = np.nan
    if "pga" not in df.columns:
        df["pga"] = np.nan

    return df


# ──────────────────────────────────────────────────────────────────────────────
# Feature family definitions
# ──────────────────────────────────────────────────────────────────────────────

STRUCTURAL_NUM = [
    "age_years", "time_since_rehab", "reconstructed_flag",
    "spans", "max_span_log1p", "skew", "cond",
    "deck_area_log1p", "operating_rating",
]
STRUCTURAL_CAT = ["HWB_CLASS", "design_era_1989"]

FEATURE_FAMILIES = {
    "Structural Core":        {"num": STRUCTURAL_NUM,               "cat": STRUCTURAL_CAT},
    "Structural + SVI":       {"num": STRUCTURAL_NUM + ["SVI"],     "cat": STRUCTURAL_CAT},
    "Structural+SVI+NDVI":    {"num": STRUCTURAL_NUM + ["SVI", "ndvi_change", "ndvi_loss"],
                               "cat": STRUCTURAL_CAT},
    "Event Damage (w/ PGA)":  {"num": STRUCTURAL_NUM + ["SVI", "pga"],
                               "cat": STRUCTURAL_CAT},
}

# Feature families for each target group:
# - SVI target: only Structural Core (SVI is the target — using it as a feature is leakage)
# - Fragility multi: Structural Core + Structural+SVI (SVI is an additive feature, not target)
# - EDR target: all families (PGA allowed in Event family)
SVI_TARGET_FAMILIES = {
    "Structural Core": FEATURE_FAMILIES["Structural Core"],
}
FRAGILITY_MULTI_FAMILIES = {
    "Structural Core":   FEATURE_FAMILIES["Structural Core"],
    "Structural + SVI":  FEATURE_FAMILIES["Structural + SVI"],
}
EDR_TARGET_FAMILIES = {
    k: v for k, v in FEATURE_FAMILIES.items()
}

FRAGILITY_TARGETS = ["MU_DS1_LINEAR", "MU_DS2_LINEAR", "MU_DS3_LINEAR", "MU_DS4_LINEAR", "BETA_SVI"]
SVI_TARGET = "SVI"
EDR_TARGET = "EDR"


# ──────────────────────────────────────────────────────────────────────────────
# Model catalogue (13 models)
# ──────────────────────────────────────────────────────────────────────────────

def get_models():
    return {
        "LinearRegression":      LinearRegression(),
        "Ridge":                 Ridge(alpha=1.0, max_iter=5000),
        "Lasso":                 Lasso(alpha=0.001, max_iter=5000),
        "ElasticNet":            ElasticNet(alpha=0.001, l1_ratio=0.5, max_iter=5000),
        "DecisionTree":          DecisionTreeRegressor(max_depth=8, random_state=42),
        "RandomForest":          RandomForestRegressor(n_estimators=200, max_depth=12,
                                                       random_state=42, n_jobs=-1),
        "ExtraTrees":            ExtraTreesRegressor(n_estimators=200, max_depth=12,
                                                     random_state=42, n_jobs=-1),
        "GradientBoosting":      GradientBoostingRegressor(n_estimators=200, max_depth=5,
                                                           learning_rate=0.05, random_state=42),
        "HistGradientBoosting":  HistGradientBoostingRegressor(max_iter=200, max_depth=8,
                                                               learning_rate=0.05, random_state=42),
        "AdaBoost":              AdaBoostRegressor(n_estimators=100, random_state=42),
        "KNeighbors":            KNeighborsRegressor(n_neighbors=15, n_jobs=-1),
        "LinearSVR":             LinearSVR(max_iter=5000, C=1.0),
        "MLPRegressor":          MLPRegressor(hidden_layer_sizes=(128, 64), max_iter=500,
                                              early_stopping=True, random_state=42),
    }


# ──────────────────────────────────────────────────────────────────────────────
# Pipeline builder
# ──────────────────────────────────────────────────────────────────────────────

def build_pipeline(model, num_feats, cat_feats):
    """Wrap estimator in a preprocessing + model pipeline."""
    transformers = [("num", StandardScaler(), num_feats)]
    if cat_feats:
        transformers.append(
            ("cat", OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=-1), cat_feats)
        )
    pre = ColumnTransformer(transformers, remainder="drop")
    return Pipeline([("pre", pre), ("mdl", model)])


def build_multi_pipeline(model, num_feats, cat_feats):
    """Wrap estimator in MultiOutputRegressor for fragility multi-output."""
    transformers = [("num", StandardScaler(), num_feats)]
    if cat_feats:
        transformers.append(
            ("cat", OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=-1), cat_feats)
        )
    pre = ColumnTransformer(transformers, remainder="drop")
    return Pipeline([("pre", pre), ("mdl", MultiOutputRegressor(model, n_jobs=-1))])


# ──────────────────────────────────────────────────────────────────────────────
# Evaluation utilities
# ──────────────────────────────────────────────────────────────────────────────

def eval_single(y_true, y_pred):
    mae  = mean_absolute_error(y_true, y_pred)
    rmse = np.sqrt(mean_squared_error(y_true, y_pred))
    r2   = r2_score(y_true, y_pred)
    return mae, rmse, r2


def eval_multi(y_true, y_pred, names):
    """Per-output metrics for multi-output regression; also returns mean."""
    rows = {}
    for i, n in enumerate(names):
        mae, rmse, r2 = eval_single(y_true[:, i], y_pred[:, i])
        rows[n] = {"MAE": mae, "RMSE": rmse, "R2": r2}
    # mean over outputs
    rows["_mean"] = {
        "MAE":  np.mean([rows[n]["MAE"]  for n in names]),
        "RMSE": np.mean([rows[n]["RMSE"] for n in names]),
        "R2":   np.mean([rows[n]["R2"]   for n in names]),
    }
    return rows


# ──────────────────────────────────────────────────────────────────────────────
# Prepare a clean feature/target matrix
# ──────────────────────────────────────────────────────────────────────────────

def prepare_xy(df, num_feats, cat_feats, target_cols, require_pga=False):
    """Return (X, y, valid_mask) dropping rows with missing values."""
    target_list = target_cols if isinstance(target_cols, list) else [target_cols]
    # Deduplicate: keep only columns that exist, avoid duplicate names
    feat_cols = list(dict.fromkeys(num_feats + cat_feats))  # preserve order, dedupe
    needed = list(dict.fromkeys(feat_cols + target_list + (["pga"] if require_pga else [])))
    # Only keep columns that exist in df
    needed = [c for c in needed if c in df.columns]
    feat_cols = [c for c in feat_cols if c in df.columns]
    num_feats_clean = [c for c in num_feats if c in df.columns]
    cat_feats_clean = [c for c in cat_feats if c in df.columns]
    target_list_clean = [c for c in target_list if c in df.columns]

    sub = df[needed].copy()
    # for categorical: fill with "Unknown"
    for c in cat_feats_clean:
        sub[c] = sub[c].fillna("Unknown").astype(str)
    # drop rows where any numeric or target is NaN
    num_and_target = [c for c in needed if c not in cat_feats_clean]
    mask = sub[num_and_target].notna().all(axis=1)
    if require_pga:
        mask = mask & (df.loc[sub.index, "pga"].fillna(0) > 0)
    sub = sub[mask]

    X = sub[num_feats_clean + cat_feats_clean]
    if isinstance(target_cols, list):
        y = sub[target_list_clean].values
    else:
        y = sub[target_list_clean[0]].values
    return X, y, mask


# ──────────────────────────────────────────────────────────────────────────────
# Core model comparison runner
# ──────────────────────────────────────────────────────────────────────────────

def run_single_target_comparison(df, target_col, feature_families,
                                 label="single", n_splits=3, test_size=0.2):
    """
    For each feature family × each of 13 models, run CV + holdout.
    Returns a list of result dicts.
    """
    results = []
    kf = KFold(n_splits=n_splits, shuffle=True, random_state=42)

    for family_name, fam in feature_families.items():
        num_f = fam["num"]
        cat_f = fam["cat"]
        require_pga = ("pga" in num_f)

        # Skip NDVI family for Event target (conceptually wrong) – but allow
        # Skip PGA family for fragility target
        if target_col in (FRAGILITY_TARGETS + [SVI_TARGET]) and require_pga:
            continue

        X, y, _ = prepare_xy(df, num_f, cat_f, target_col, require_pga=require_pga)
        if len(X) < 100:
            continue

        X_tr, X_te, y_tr, y_te = train_test_split(X, y, test_size=test_size,
                                                    random_state=42)

        print(f"  [{label}] {family_name} n={len(X):,}", flush=True)

        for mname, base_mdl in get_models().items():
            pipe = build_pipeline(base_mdl, num_f, cat_f)
            t0 = time.time()
            try:
                cv = cross_validate(pipe, X_tr, y_tr, cv=kf,
                                    scoring=["neg_mean_absolute_error",
                                             "neg_root_mean_squared_error",
                                             "r2"],
                                    return_train_score=False, n_jobs=1)
                pipe.fit(X_tr, y_tr)
                fit_time = time.time() - t0
                y_pred = pipe.predict(X_te)
                h_mae, h_rmse, h_r2 = eval_single(y_te, y_pred)

                results.append({
                    "Target":         label,
                    "Feature Family": family_name,
                    "Model":          mname,
                    "CV_MAE":         -cv["test_neg_mean_absolute_error"].mean(),
                    "CV_MAE_std":     cv["test_neg_mean_absolute_error"].std(),
                    "CV_RMSE":        -cv["test_neg_root_mean_squared_error"].mean(),
                    "CV_RMSE_std":    cv["test_neg_root_mean_squared_error"].std(),
                    "CV_R2":          cv["test_r2"].mean(),
                    "CV_R2_std":      cv["test_r2"].std(),
                    "Holdout_MAE":    h_mae,
                    "Holdout_RMSE":   h_rmse,
                    "Holdout_R2":     h_r2,
                    "Fit_seconds":    fit_time,
                    "N_train":        len(X_tr),
                    "N_test":         len(X_te),
                })
            except Exception as exc:
                print(f"    SKIP {mname}: {exc}", flush=True)
                results.append({
                    "Target": label, "Feature Family": family_name,
                    "Model": mname, "CV_MAE": np.nan, "CV_RMSE": np.nan,
                    "CV_R2": np.nan, "Holdout_MAE": np.nan,
                    "Holdout_RMSE": np.nan, "Holdout_R2": np.nan,
                    "Fit_seconds": np.nan, "N_train": 0, "N_test": 0,
                    "CV_MAE_std": np.nan, "CV_RMSE_std": np.nan, "CV_R2_std": np.nan,
                })

    return results


def run_multi_target_comparison(df, target_cols, feature_families,
                                label="multi", n_splits=3, test_size=0.2):
    """
    Multi-output regression for fragility medians + beta.
    Returns list of result dicts (one row per model per family, using mean-over-outputs).
    Also returns the best_pipe and holdout predictions for reconstruction.
    """
    results = []
    best_holdout_r2 = -np.inf
    best_info = None
    kf = KFold(n_splits=n_splits, shuffle=True, random_state=42)

    for family_name, fam in feature_families.items():
        num_f = fam["num"]
        cat_f = fam["cat"]
        require_pga = "pga" in num_f
        if require_pga:
            continue  # fragility targets must not use PGA

        X, y, valid_mask = prepare_xy(df, num_f, cat_f, target_cols,
                                      require_pga=False)
        if len(X) < 100:
            continue

        X_tr, X_te, y_tr, y_te = train_test_split(X, y, test_size=test_size,
                                                    random_state=42)

        print(f"  [{label}] {family_name} n={len(X):,}", flush=True)

        for mname, base_mdl in get_models().items():
            pipe = build_multi_pipeline(base_mdl, num_f, cat_f)
            t0 = time.time()
            try:
                pipe.fit(X_tr, y_tr)
                fit_time = time.time() - t0
                y_pred = pipe.predict(X_te)

                per_out = eval_multi(y_te, y_pred, target_cols)
                mean_r = per_out["_mean"]

                results.append({
                    "Target":         label,
                    "Feature Family": family_name,
                    "Model":          mname,
                    "CV_MAE":         np.nan,
                    "CV_RMSE":        np.nan,
                    "CV_R2":          np.nan,
                    "Holdout_MAE":    mean_r["MAE"],
                    "Holdout_RMSE":   mean_r["RMSE"],
                    "Holdout_R2":     mean_r["R2"],
                    "Fit_seconds":    fit_time,
                    "N_train":        len(X_tr),
                    "N_test":         len(X_te),
                    "CV_MAE_std":     np.nan,
                    "CV_RMSE_std":    np.nan,
                    "CV_R2_std":      np.nan,
                    **{f"H_R2_{n}": per_out[n]["R2"] for n in target_cols},
                })
                if mean_r["R2"] > best_holdout_r2:
                    best_holdout_r2 = mean_r["R2"]
                    best_info = {
                        "pipe": pipe, "X_te": X_te, "y_te": y_te,
                        "y_pred": y_pred, "family": family_name,
                        "model": mname, "num_f": num_f, "cat_f": cat_f,
                        "valid_mask": valid_mask, "X": X, "y": y,
                    }
            except Exception as exc:
                print(f"    SKIP {mname}: {exc}", flush=True)

    return results, best_info


# ──────────────────────────────────────────────────────────────────────────────
# Permutation importance helper
# ──────────────────────────────────────────────────────────────────────────────

def get_feat_importance(pipe, X_te, y_te, feat_names, n_repeats=10, is_multi=False):
    """Compute permutation importance; return DataFrame."""
    if is_multi:
        # use mean over outputs as scorer
        def scorer(est, X, y):
            yp = est.predict(X)
            return -np.sqrt(mean_squared_error(y, yp))
    else:
        def scorer(est, X, y):
            return -np.sqrt(mean_squared_error(y, est.predict(X)))

    res = permutation_importance(pipe, X_te, y_te,
                                 scoring=scorer,
                                 n_repeats=n_repeats, random_state=42, n_jobs=-1)
    df_imp = pd.DataFrame({
        "Feature":    feat_names,
        "Importance": res.importances_mean,
        "Std":        res.importances_std,
    }).sort_values("Importance", ascending=False)
    return df_imp


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE GENERATION
# ══════════════════════════════════════════════════════════════════════════════

def save(name):
    p = FIGS / name
    plt.savefig(p, dpi=150, bbox_inches="tight")
    plt.close()
    print(f"  [fig]  {p.name}", flush=True)


# ── Figure 1: Target strategy overview (conceptual diagram) ──────────────────

def fig_target_strategy_overview():
    fig, ax = plt.subplots(figsize=(14, 5))
    ax.set_xlim(0, 10); ax.set_ylim(0, 4); ax.axis("off")
    ax.set_title("ML Target Formulation Strategies – Northridge Bridge Vulnerability",
                 fontsize=14, fontweight="bold", pad=12)

    def box(ax, x, y, w, h, text, color, fontsize=9):
        rect = mpatches.FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.1",
                                       linewidth=1.4, edgecolor="black", facecolor=color, zorder=3)
        ax.add_patch(rect)
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
                fontsize=fontsize, fontweight="bold", wrap=True,
                multialignment="center", zorder=4)

    def arrow(ax, x1, y1, x2, y2, label="", color="black"):
        ax.annotate("", xy=(x2, y2), xytext=(x1, y1),
                    arrowprops=dict(arrowstyle="->", color=color, lw=1.5), zorder=5)
        if label:
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            ax.text(mx, my + 0.08, label, ha="center", fontsize=8, color=color)

    # Pathway A (top)
    box(ax, 0.2, 2.5, 1.8, 0.8, "Structural\nFeatures\n(no PGA)", "#cce5ff")
    box(ax, 2.5, 2.5, 2.0, 0.8, "ML Model A\npredict\nFragility (SVI,\nDS1-4, β)", "#99ccff")
    box(ax, 5.1, 2.5, 1.8, 0.8, "Fragility\nParameters\n(intrinsic)", "#66b3ff")
    box(ax, 7.1, 2.5, 1.8, 0.8, "Apply any\nPGA scenario\n→ EDR", "#3399ff")

    arrow(ax, 2.0, 2.9, 2.5, 2.9, "learn")
    arrow(ax, 4.5, 2.9, 5.1, 2.9, "predict")
    arrow(ax, 6.9, 2.9, 7.1, 2.9, "+PGA")

    # Pathway B (bottom)
    box(ax, 0.2, 1.0, 1.8, 0.8, "Structural\nFeatures\n+ PGA", "#ffe0cc")
    box(ax, 2.5, 1.0, 2.0, 0.8, "ML Model B\npredict EDR\ndirectly", "#ffb380")
    box(ax, 5.1, 1.0, 1.8, 0.8, "Event-specific\nEDR\n(hazard mixed)", "#ff8c40")

    arrow(ax, 2.0, 1.4, 2.5, 1.4, "learn")
    arrow(ax, 4.5, 1.4, 5.1, 1.4, "predict")

    # labels
    ax.text(0.05, 3.0, "A (Recommended):", fontsize=10, color="#003380",
            fontweight="bold", transform=ax.transData)
    ax.text(0.05, 1.5, "B (Event Branch):", fontsize=10, color="#803000",
            fontweight="bold", transform=ax.transData)

    ax.text(5.0, 0.4, "Key difference: Model A separates vulnerability from hazard.\n"
                      "Model B conflates structural vulnerability with PGA — correct for "
                      "event damage, wrong for intrinsic scoring.",
            ha="center", fontsize=9, style="italic", color="gray")

    plt.tight_layout()
    save("ml_target_strategy_overview.png")


# ── Figure 2: Model comparison (RMSE / R²) ───────────────────────────────────

def fig_model_comparison(df_res, title, fname):
    """Grouped bar chart of holdout RMSE and R² across models and families."""
    df = df_res.dropna(subset=["Holdout_RMSE", "Holdout_R2"]).copy()
    families = df["Feature Family"].unique()
    models   = df["Model"].unique()

    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(1, 2, figsize=(16, 6))
        fig.suptitle(title, fontsize=13, fontweight="bold")

        palette = sns.color_palette("tab10", len(families))
        x = np.arange(len(models))
        w = 0.8 / max(len(families), 1)

        for ax, metric in zip(axes, ["Holdout_RMSE", "Holdout_R2"]):
            for i, (fam, col) in enumerate(zip(families, palette)):
                sub = df[df["Feature Family"] == fam].set_index("Model")
                vals = [sub.loc[m, metric] if m in sub.index else np.nan for m in models]
                ax.bar(x + i * w - (len(families) - 1) * w / 2,
                       vals, width=w * 0.9, label=fam, color=col, alpha=0.85)

            ax.set_xticks(x)
            ax.set_xticklabels(models, rotation=45, ha="right", fontsize=9)
            ax.set_ylabel(metric.replace("Holdout_", ""))
            ax.set_title(metric.replace("Holdout_", "Holdout "))
            if "R2" in metric:
                ax.axhline(0, color="black", lw=0.7, ls="--")
            ax.legend(fontsize=8, loc="upper right")

    plt.tight_layout()
    save(fname)


# ── Figure 3: Top-5 models ────────────────────────────────────────────────────

def fig_top5(df_res, title, fname):
    df = df_res.dropna(subset=["Holdout_R2"]).copy()
    df = df.sort_values("Holdout_R2", ascending=False).head(5)

    with plt.rc_context(PLOT_STYLE):
        fig, ax = plt.subplots(figsize=(10, 4))
        colors = sns.color_palette("Blues_r", 5)
        bars = ax.barh(
            [f"{r['Model']}\n({r['Feature Family']})" for _, r in df.iterrows()],
            df["Holdout_R2"], color=colors
        )
        for bar, (_, row) in zip(bars, df.iterrows()):
            ax.text(bar.get_width() + 0.005, bar.get_y() + bar.get_height() / 2,
                    f"R²={row['Holdout_R2']:.3f}  RMSE={row['Holdout_RMSE']:.4f}",
                    va="center", fontsize=9)
        ax.set_xlabel("Holdout R²")
        ax.set_title(title, fontweight="bold")
        ax.set_xlim(0, max(df["Holdout_R2"]) * 1.25)
    plt.tight_layout()
    save(fname)


# ── Figure 4: Actual vs Predicted (multi-panel for fragility targets) ─────────

def fig_actual_vs_predicted_multi(y_te, y_pred, target_names, title, fname):
    n = len(target_names)
    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(1, n, figsize=(4 * n, 4))
        if n == 1:
            axes = [axes]
        for i, (ax, name) in enumerate(zip(axes, target_names)):
            yt = y_te[:, i] if y_te.ndim > 1 else y_te
            yp = y_pred[:, i] if y_pred.ndim > 1 else y_pred
            ax.scatter(yt, yp, alpha=0.25, s=8, color="#2171b5")
            lo, hi = min(yt.min(), yp.min()), max(yt.max(), yp.max())
            ax.plot([lo, hi], [lo, hi], "r--", lw=1)
            _, _, r2 = eval_single(yt, yp)
            ax.set_title(f"{name}\nR²={r2:.3f}", fontsize=9)
            ax.set_xlabel("Actual"); ax.set_ylabel("Predicted")
        fig.suptitle(title, fontsize=12, fontweight="bold")
    plt.tight_layout()
    save(fname)


# ── Figure 5: Residual diagnostics ───────────────────────────────────────────

def fig_residuals(y_te, y_pred, title, fname, target_idx=0):
    if y_te.ndim > 1:
        yt = y_te[:, target_idx]; yp = y_pred[:, target_idx]
    else:
        yt = y_te; yp = y_pred
    resid = yt - yp

    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(1, 3, figsize=(14, 4))
        fig.suptitle(title, fontsize=12, fontweight="bold")

        axes[0].scatter(yp, resid, alpha=0.25, s=8, color="#41ab5d")
        axes[0].axhline(0, color="red", lw=1)
        axes[0].set_xlabel("Predicted"); axes[0].set_ylabel("Residual")
        axes[0].set_title("Residuals vs Fitted")

        axes[1].hist(resid, bins=50, color="#41ab5d", edgecolor="white", alpha=0.8)
        axes[1].set_xlabel("Residual"); axes[1].set_title("Residual Distribution")

        from scipy.stats import probplot
        probplot(resid, plot=axes[2])
        axes[2].set_title("Q-Q Plot")

    plt.tight_layout()
    save(fname)


# ── Figure 6: Reconstruction vs direct EDR ────────────────────────────────────

def fig_reconstruction_vs_edr(df_pga, y_actual_edr, y_reconstructed_edr,
                               y_direct_edr, fname):
    """
    Scatter plot: reconstructed EDR (from predicted fragility + actual PGA)
    vs actual HAZUS EDR, compared to direct EDR model predictions.
    Also shows mean per PGA bin.
    """
    pga = df_pga["pga"].values
    # PGA bins
    bins = np.percentile(pga[pga > 0], np.linspace(0, 100, 11))
    bin_ids = np.digitize(pga, bins) - 1
    bin_ids = np.clip(bin_ids, 0, 9)
    bin_centers = [(bins[i] + bins[i + 1]) / 2 for i in range(10)]

    def bin_rmse(y_true, y_pred):
        out = []
        for b in range(10):
            idx = bin_ids == b
            if idx.sum() > 5:
                out.append(np.sqrt(mean_squared_error(y_true[idx], y_pred[idx])))
            else:
                out.append(np.nan)
        return out

    rmse_recon  = bin_rmse(y_actual_edr, y_reconstructed_edr)
    rmse_direct = bin_rmse(y_actual_edr, y_direct_edr)

    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(1, 3, figsize=(16, 5))
        fig.suptitle("Reconstruction Comparison: Fragility-First vs Direct EDR",
                     fontsize=12, fontweight="bold")

        # panel 1: scatter reconstructed
        axes[0].scatter(y_actual_edr, y_reconstructed_edr, alpha=0.2, s=6,
                        color="#2171b5", label="Reconstructed")
        lo = min(y_actual_edr.min(), y_reconstructed_edr.min())
        hi = max(y_actual_edr.max(), y_reconstructed_edr.max())
        axes[0].plot([lo, hi], [lo, hi], "r--", lw=1)
        _, _, r2 = eval_single(y_actual_edr, y_reconstructed_edr)
        axes[0].set_title(f"Fragility → EDR (Reconstructed)\nR²={r2:.4f}")
        axes[0].set_xlabel("Actual EDR"); axes[0].set_ylabel("Reconstructed EDR")

        # panel 2: scatter direct
        axes[1].scatter(y_actual_edr, y_direct_edr, alpha=0.2, s=6,
                        color="#d94701", label="Direct")
        lo2 = min(y_actual_edr.min(), y_direct_edr.min())
        hi2 = max(y_actual_edr.max(), y_direct_edr.max())
        axes[1].plot([lo2, hi2], [lo2, hi2], "r--", lw=1)
        _, _, r2d = eval_single(y_actual_edr, y_direct_edr)
        axes[1].set_title(f"Direct EDR Model\nR²={r2d:.4f}")
        axes[1].set_xlabel("Actual EDR"); axes[1].set_ylabel("Predicted EDR")

        # panel 3: RMSE by PGA bin
        axes[2].plot(bin_centers, rmse_recon, "o-", color="#2171b5",
                     label="Fragility→EDR (recon)")
        axes[2].plot(bin_centers, rmse_direct, "s--", color="#d94701",
                     label="Direct EDR model")
        axes[2].set_xlabel("PGA (g)"); axes[2].set_ylabel("Bin RMSE")
        axes[2].set_title("RMSE by PGA Bin")
        axes[2].legend(fontsize=9)

    plt.tight_layout()
    save(fname)


# ── Figure 7: Feature importance ─────────────────────────────────────────────

def fig_feature_importance(df_imp_frag, df_imp_edr, fname):
    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(1, 2, figsize=(14, 5))
        fig.suptitle("Permutation Feature Importance", fontsize=12, fontweight="bold")

        for ax, df_imp, title in [
            (axes[0], df_imp_frag, "Fragility Target (SVI)\nStructural Core"),
            (axes[1], df_imp_edr,  "Event EDR Target\nStructural + SVI + PGA"),
        ]:
            top = df_imp.head(12)
            colors = ["#d62728" if v > 0 else "#aec7e8" for v in top["Importance"]]
            ax.barh(top["Feature"][::-1], top["Importance"][::-1],
                    xerr=top["Std"][::-1], color=colors[::-1], alpha=0.85,
                    capsize=3)
            ax.axvline(0, color="black", lw=0.7)
            ax.set_title(title, fontsize=10)
            ax.set_xlabel("Mean |RMSE decrease|")

    plt.tight_layout()
    save(fname)


# ── Figure 8: Ablation comparison ────────────────────────────────────────────

def fig_ablation(df_frag_res, df_edr_res, fname):
    """Compare structural-only vs +SVI vs +SVI+NDVI vs Event for best model."""
    families = ["Structural Core", "Structural + SVI",
                "Structural+SVI+NDVI", "Event Damage (w/ PGA)"]
    colors = ["#4292c6", "#2171b5", "#084594", "#d94701"]

    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(1, 2, figsize=(14, 5))
        fig.suptitle("Ablation Study: Feature Family Impact",
                     fontsize=12, fontweight="bold")

        # fragility (SVI scalar)
        ax = axes[0]
        df = df_frag_res.copy()
        # best model per family
        best = df.loc[df.groupby("Feature Family")["Holdout_R2"].idxmax()]
        xs = [f for f in families if f in best["Feature Family"].values
              and f != "Event Damage (w/ PGA)"]
        ys_rmse = [best[best["Feature Family"] == f]["Holdout_RMSE"].values[0]
                   for f in xs]
        ys_r2   = [best[best["Feature Family"] == f]["Holdout_R2"].values[0]
                   for f in xs]
        c = [colors[families.index(f)] for f in xs]
        ax.bar(range(len(xs)), ys_rmse, color=c, alpha=0.85)
        ax.set_xticks(range(len(xs)))
        ax.set_xticklabels([f.replace(" + ", "\n+\n") for f in xs], fontsize=9)
        ax.set_ylabel("Best Model Holdout RMSE")
        ax.set_title("Fragility Target (SVI scalar)\n– best model per family")
        for i, (rmse, r2) in enumerate(zip(ys_rmse, ys_r2)):
            ax.text(i, rmse + rmse * 0.02, f"R²={r2:.3f}", ha="center", fontsize=8)

        # EDR ablation
        ax = axes[1]
        df2 = df_edr_res.copy()
        best2 = df2.loc[df2.groupby("Feature Family")["Holdout_R2"].idxmax()]
        xs2 = [f for f in families if f in best2["Feature Family"].values]
        ys_rmse2 = [best2[best2["Feature Family"] == f]["Holdout_RMSE"].values[0]
                    for f in xs2]
        ys_r22   = [best2[best2["Feature Family"] == f]["Holdout_R2"].values[0]
                    for f in xs2]
        c2 = [colors[families.index(f)] for f in xs2]
        ax.bar(range(len(xs2)), ys_rmse2, color=c2, alpha=0.85)
        ax.set_xticks(range(len(xs2)))
        ax.set_xticklabels([f.replace(" + ", "\n+\n") for f in xs2], fontsize=9)
        ax.set_ylabel("Best Model Holdout RMSE")
        ax.set_title("EDR Target (event-specific)")
        for i, (rmse, r2) in enumerate(zip(ys_rmse2, ys_r22)):
            ax.text(i, rmse + rmse * 0.02, f"R²={r2:.3f}", ha="center", fontsize=8)

    plt.tight_layout()
    save(fname)


# ── Figure 9: NDVI context role ───────────────────────────────────────────────

def fig_ndvi_context_role(df, fname):
    """Show NDVI distribution and its relationship to PGA / EDR."""
    ndvi_valid = df[df["ndvi_change"].notna() & (df["ndvi_change"] != 0)]

    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(1, 3, figsize=(15, 4))
        fig.suptitle("NDVI Role: Post-Event Proxy, Not Structural Vulnerability",
                     fontsize=12, fontweight="bold")

        # Distribution
        axes[0].hist(ndvi_valid["ndvi_change"].dropna(), bins=50,
                     color="#41ab5d", edgecolor="white", alpha=0.8)
        axes[0].set_xlabel("NDVI Change"); axes[0].set_ylabel("Count")
        axes[0].set_title("NDVI Change Distribution\n(detects vegetation damage)")

        # NDVI vs PGA
        has_pga = ndvi_valid[ndvi_valid["pga"].notna() & (ndvi_valid["pga"] > 0)]
        if len(has_pga) > 10:
            axes[1].scatter(has_pga["pga"], has_pga["ndvi_change"],
                            alpha=0.3, s=8, color="#41ab5d")
            axes[1].set_xlabel("PGA (g)"); axes[1].set_ylabel("NDVI Change")
            axes[1].set_title("NDVI Change vs PGA\n(NDVI responds to shaking, not structure)")
        else:
            axes[1].text(0.5, 0.5, "Insufficient PGA+NDVI overlap",
                         ha="center", va="center", transform=axes[1].transAxes)
            axes[1].set_title("NDVI Change vs PGA")

        # NDVI vs EDR
        has_edr = ndvi_valid[ndvi_valid["EDR"].notna() & (ndvi_valid["EDR"] > 0)]
        if len(has_edr) > 10:
            axes[2].scatter(has_edr["EDR"], has_edr["ndvi_change"],
                            alpha=0.3, s=8, color="#d94701")
            axes[2].set_xlabel("EDR (HAZUS)"); axes[2].set_ylabel("NDVI Change")
            axes[2].set_title("NDVI Change vs EDR\n(post-event signal, not pre-event predictor)")
        else:
            axes[2].text(0.5, 0.5, "Insufficient EDR+NDVI overlap",
                         ha="center", va="center", transform=axes[2].transAxes)
            axes[2].set_title("NDVI Change vs EDR")

    plt.tight_layout()
    save(fname)


# ── Figure 10: Fragility curves (low / median / high vulnerability) ────────────

def fig_fragility_curves(df, best_pipe_fragility, best_frag_info, fname):
    """
    Plot fragility curves for 3 vulnerability tiers using repo pipeline
    medians vs ML-predicted medians.
    """
    valid = df[df["SVI"].notna() & df["MU_DS1_LINEAR"].notna()].copy()
    if len(valid) < 30:
        return

    q25, q50, q75 = valid["SVI"].quantile([0.25, 0.50, 0.75])
    tiers = {
        "Low Vulnerability\n(SVI≤Q25)":    valid[valid["SVI"] <= q25],
        "Median Vulnerability\n(SVI~Q50)":  valid[(valid["SVI"] >= q50 - 0.05) &
                                                    (valid["SVI"] <= q50 + 0.05)],
        "High Vulnerability\n(SVI≥Q75)":   valid[valid["SVI"] >= q75],
    }

    pga_vals = np.linspace(0.01, 2.0, 200)

    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(1, 3, figsize=(15, 5))
        fig.suptitle("Fragility Curves: HAZUS Pipeline vs ML-Predicted",
                     fontsize=12, fontweight="bold")
        colors_ds = ["#74c476", "#41ab5d", "#238b45", "#005a32"]
        ds_labels = ["DS1 (Slight)", "DS2 (Moderate)", "DS3 (Extensive)", "DS4 (Complete)"]

        for ax, (tier_name, sub) in zip(axes, tiers.items()):
            if len(sub) < 3:
                ax.text(0.5, 0.5, "Too few bridges", ha="center", va="center",
                        transform=ax.transAxes)
                ax.set_title(tier_name, fontsize=9)
                continue

            # Pipeline mean fragility medians
            mu1_p = sub["MU_DS1_LINEAR"].mean()
            mu2_p = sub["MU_DS2_LINEAR"].mean()
            mu3_p = sub["MU_DS3_LINEAR"].mean()
            mu4_p = sub["MU_DS4_LINEAR"].mean()
            beta_p = sub["BETA_SVI"].mean()

            for mu, col, lbl in zip([mu1_p, mu2_p, mu3_p, mu4_p],
                                    colors_ds, ds_labels):
                p_exc = sp_norm.cdf(np.log(pga_vals / mu) / beta_p)
                ax.plot(pga_vals, p_exc, color=col, lw=2, label=lbl + " (pipeline)")

            # ML prediction if best_pipe_fragility is available
            if best_pipe_fragility is not None and len(sub) > 0:
                try:
                    num_f = best_frag_info["num_f"]
                    cat_f = best_frag_info["cat_f"]
                    needed = num_f + cat_f
                    sub2 = sub[[c for c in needed if c in sub.columns]].copy()
                    for c in cat_f:
                        sub2[c] = sub2[c].fillna("Unknown").astype(str)
                    sub2 = sub2.dropna()
                    if len(sub2) > 0:
                        preds = best_pipe_fragility.predict(sub2[needed])
                        # preds: shape (n, 5) = [DS1, DS2, DS3, DS4, beta]
                        mu1_ml = preds[:, 0].mean()
                        mu2_ml = preds[:, 1].mean()
                        mu3_ml = preds[:, 2].mean()
                        mu4_ml = preds[:, 3].mean()
                        beta_ml = preds[:, 4].mean()
                        for mu, col in zip([mu1_ml, mu2_ml, mu3_ml, mu4_ml], colors_ds):
                            p_ml = sp_norm.cdf(np.log(pga_vals / mu) / beta_ml)
                            ax.plot(pga_vals, p_ml, color=col, lw=1.5, ls="--", alpha=0.7)
                except Exception:
                    pass

            solid = Line2D([0], [0], color="gray", lw=2, label="Pipeline (solid)")
            dashed = Line2D([0], [0], color="gray", lw=1.5, ls="--", label="ML predicted (dashed)")
            ax.legend(handles=[solid, dashed], fontsize=7, loc="upper left")
            ax.set_xlabel("PGA (g)"); ax.set_ylabel("P(DS ≥ ds | PGA)")
            ax.set_title(tier_name, fontsize=9)
            ax.set_xlim(0, 2); ax.set_ylim(0, 1)

    plt.tight_layout()
    save(fname)


# ── Figure 11: Partial dependence approximation ───────────────────────────────

def fig_partial_dependence(df, pipe, num_f, cat_f, target_label, fname):
    """Manual 1D partial dependence for top structural variables."""
    key_vars = [v for v in ["age_years", "max_span_log1p", "skew", "cond", "SVI"]
                if v in num_f][:5]
    if not key_vars:
        return

    needed = num_f + cat_f
    sub = df[[c for c in needed if c in df.columns]].copy()
    for c in cat_f:
        sub[c] = sub[c].fillna("Unknown").astype(str)
    sub = sub.dropna()
    if len(sub) < 50:
        return

    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(1, len(key_vars), figsize=(4 * len(key_vars), 4))
        fig.suptitle(f"Partial Dependence – {target_label}", fontsize=11, fontweight="bold")
        if len(key_vars) == 1:
            axes = [axes]

        for ax, var in zip(axes, key_vars):
            grid = np.linspace(sub[var].quantile(0.02), sub[var].quantile(0.98), 50)
            preds = []
            for val in grid:
                tmp = sub.copy()
                tmp[var] = val
                y_pred = pipe.predict(tmp[needed])
                if y_pred.ndim > 1:
                    preds.append(y_pred[:, 0].mean())  # DS1 for multi-output
                else:
                    preds.append(y_pred.mean())
            ax.plot(grid, preds, lw=2, color="#2171b5")
            ax.set_xlabel(var); ax.set_ylabel(f"Mean predicted {target_label}")
            ax.set_title(var)

    plt.tight_layout()
    save(fname)


# ── Figure 12: Framework summary diagram ────────────────────────────────────

def fig_framework_summary(fname):
    """Layered architecture diagram for dashboard."""
    fig, ax = plt.subplots(figsize=(12, 7))
    ax.set_xlim(0, 10); ax.set_ylim(0, 8); ax.axis("off")
    ax.set_title("Recommended End-to-End ML Framework – Cat-411 Northridge Bridge Dashboard",
                 fontsize=13, fontweight="bold", pad=14)

    layer_data = [
        (0.3, 6.6, 9.4, 0.9, "LAYER 1 – STRUCTURAL DATA  (NBI + bridge inventory)", "#e8f4f8", "#08519c"),
        (0.3, 5.5, 9.4, 0.9, "LAYER 2 – HAZARD-INDEPENDENT VULNERABILITY MODEL\n"
                              "  ML predicts: SVI (scalar) + DS1–DS4 fragility medians + β  |  No PGA, No ADT, No NDVI",
                              "#e5f5e0", "#238b45"),
        (0.3, 4.3, 9.4, 0.9, "LAYER 3 – EVENT DAMAGE BRANCH  (optional, for specific earthquakes)\n"
                              "  Apply predicted fragility → lognormal CDF → P(DS|PGA) → EDR  |  PGA enters here",
                              "#fff7bc", "#8c6d31"),
        (0.3, 3.1, 9.4, 0.9, "LAYER 4 – POST-EVENT PROXY EXTENSION  (optional)\n"
                              "  Add NDVI change to adjust real-time damage estimates  |  Not structural vulnerability",
                              "#fee8c8", "#d94701"),
        (0.3, 1.9, 9.4, 0.9, "LAYER 5 – CONSEQUENCE & PRIORITIZATION\n"
                              "  Multiply vulnerability score × consequence (ADT, detour, lanes)  |  ADT enters here",
                              "#f2f0f7", "#6a51a3"),
        (0.3, 0.7, 9.4, 0.9, "DASHBOARD OUTPUT:  Priority-ranked bridge list by county  |  Scenario maps  |  Inspection queue",
                              "#fff5eb", "#7f2704"),
    ]

    for x, y, w, h, text, fc, ec in layer_data:
        rect = mpatches.FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.1",
                                       linewidth=1.5, edgecolor=ec, facecolor=fc, zorder=3)
        ax.add_patch(rect)
        ax.text(x + 0.2, y + h / 2, text, ha="left", va="center",
                fontsize=8.5, fontweight="normal", zorder=4)

    # arrows
    for ystart in [6.6, 5.5, 4.3, 3.1, 1.9]:
        ax.annotate("", xy=(5.0, ystart), xytext=(5.0, ystart - 0.05),
                    arrowprops=dict(arrowstyle="->", color="gray", lw=1.5))

    plt.tight_layout()
    save(fname)


# ══════════════════════════════════════════════════════════════════════════════
# MAIN STUDY
# ══════════════════════════════════════════════════════════════════════════════

def main():
    print("\n" + "=" * 72)
    print("  CAT-411 FRAGILITY TARGET ML STUDY")
    print("  Resolving the target-variable problem")
    print("=" * 72 + "\n")

    # ── Load and prepare data ─────────────────────────────────────────────────
    df_raw = load_data()
    df = engineer_features(df_raw)

    # Subset: valid structural targets (fragility medians present)
    frag_valid = df[df["MU_DS1_LINEAR"].notna() & df["SVI"].notna()].copy()
    edr_valid  = df[df["EDR"].notna() & (df["pga"].fillna(0) > 0)].copy()
    print(f"[data]  fragility-valid rows: {len(frag_valid):,}", flush=True)
    print(f"[data]  edr-valid (PGA>0) rows: {len(edr_valid):,}", flush=True)

    all_results = []

    # ══════════════════════════════════════════════════════════════════════════
    # TARGET A – HAZARD-INDEPENDENT
    # ══════════════════════════════════════════════════════════════════════════

    # A1: Scalar SVI prediction (single-output, faster, interpretable)
    # SVI_TARGET_FAMILIES = Structural Core only (SVI as feature = leakage)
    print("\n--- TARGET A1: SVI scalar (hazard-independent) ---", flush=True)
    res_svi = run_single_target_comparison(
        frag_valid, SVI_TARGET, SVI_TARGET_FAMILIES,
        label="SVI (hazard-independent)", n_splits=3
    )
    all_results.extend(res_svi)
    df_svi_res = pd.DataFrame(res_svi)

    # A2: Multi-output fragility (DS1–DS4 medians + beta)
    # FRAGILITY_MULTI_FAMILIES = Structural Core + Structural+SVI
    print("\n--- TARGET A2: Multi-output fragility medians + beta ---", flush=True)
    res_multi, best_multi_info = run_multi_target_comparison(
        frag_valid, FRAGILITY_TARGETS, FRAGILITY_MULTI_FAMILIES,
        label="Fragility Multi-Output"
    )
    all_results.extend(res_multi)
    df_multi_res = pd.DataFrame(res_multi)

    # ══════════════════════════════════════════════════════════════════════════
    # TARGET B – EVENT-SPECIFIC (EDR with PGA)
    # ══════════════════════════════════════════════════════════════════════════

    print("\n--- TARGET B: Direct EDR (event-specific, PGA-inclusive) ---", flush=True)
    res_edr = run_single_target_comparison(
        edr_valid, EDR_TARGET, EDR_TARGET_FAMILIES,
        label="EDR (event-specific)", n_splits=3
    )
    all_results.extend(res_edr)
    df_edr_res = pd.DataFrame(res_edr)

    # ══════════════════════════════════════════════════════════════════════════
    # RECONSTRUCTION COMPARISON
    # ══════════════════════════════════════════════════════════════════════════

    print("\n--- Reconstruction: fragility → EDR vs direct EDR ---", flush=True)

    # Best structural-only model for SVI (to get fragility params)
    best_svi_row = (df_svi_res[df_svi_res["Feature Family"] == "Structural Core"]
                    .dropna(subset=["Holdout_R2"])
                    .sort_values("Holdout_R2", ascending=False))
    best_svi_model_name = best_svi_row["Model"].iloc[0] if len(best_svi_row) else "ExtraTrees"

    # Best event-damage model (structural + SVI + PGA)
    best_edr_row = (df_edr_res[df_edr_res["Feature Family"] == "Event Damage (w/ PGA)"]
                    .dropna(subset=["Holdout_R2"])
                    .sort_values("Holdout_R2", ascending=False))
    best_edr_model_name = best_edr_row["Model"].iloc[0] if len(best_edr_row) else "HistGradientBoosting"

    print(f"  Best SVI model:  {best_svi_model_name}", flush=True)
    print(f"  Best EDR model:  {best_edr_model_name}", flush=True)

    # Prepare bridges that have BOTH SVI/fragility AND positive PGA
    recon_df = df[df["SVI"].notna() &
                  df["MU_DS1_LINEAR"].notna() &
                  df["pga"].notna() &
                  (df["pga"] > 0) &
                  df["EDR"].notna()].copy()
    print(f"  Reconstruction set: {len(recon_df):,} bridges", flush=True)

    recon_svi_imp = None
    recon_edr_imp = None
    y_actual_recon = None
    y_recon_edr = None
    y_direct_edr_pred = None
    pga_te_vals = None
    pipe_svi = None
    pipe_edr = None

    if len(recon_df) > 200:
        num_f_core = FEATURE_FAMILIES["Structural Core"]["num"]
        cat_f_core = FEATURE_FAMILIES["Structural Core"]["cat"]
        num_f_event = FEATURE_FAMILIES["Event Damage (w/ PGA)"]["num"]
        cat_f_event = FEATURE_FAMILIES["Event Damage (w/ PGA)"]["cat"]

        # Build training split (exclude event PGA columns from fragility model)
        X_svi, y_svi, _ = prepare_xy(recon_df, num_f_core, cat_f_core, SVI_TARGET)
        X_tr_s, X_te_s, y_tr_s, y_te_s = train_test_split(X_svi, y_svi,
                                                             test_size=0.2, random_state=42)
        svi_models = get_models()
        best_svi_mdl = svi_models.get(best_svi_model_name,
                                       ExtraTreesRegressor(n_estimators=200, random_state=42))
        pipe_svi = build_pipeline(best_svi_mdl, num_f_core, cat_f_core)
        pipe_svi.fit(X_tr_s, y_tr_s)

        # Predict SVI on test set
        svi_pred_te = pipe_svi.predict(X_te_s)
        svi_pred_te = np.clip(svi_pred_te, 0, 1)

        # Derive fragility medians from predicted SVI
        mu1_pred = 0.25 + svi_pred_te * (0.80 - 0.25)
        mu2_pred = 0.35 + svi_pred_te * (1.00 - 0.35)
        mu3_pred = 0.45 + svi_pred_te * (1.20 - 0.45)
        mu4_pred = 0.70 + svi_pred_te * (1.70 - 0.70)
        beta_pred = 0.6  + svi_pred_te * (0.8  - 0.6)

        # Actual PGA for test rows
        te_idx = X_te_s.index
        pga_te_vals = recon_df.loc[te_idx, "pga"].values
        edr_te = recon_df.loc[te_idx, "EDR"].values

        # Reconstruct EDR from ML-predicted fragility
        edr_reconstructed = reconstruct_edr(pga_te_vals, mu1_pred, mu2_pred,
                                             mu3_pred, mu4_pred, beta_pred)

        # Direct EDR model
        X_edr, y_edr, _ = prepare_xy(recon_df, num_f_event, cat_f_event,
                                       EDR_TARGET, require_pga=True)
        X_tr_e, X_te_e, y_tr_e, y_te_e = train_test_split(X_edr, y_edr,
                                                            test_size=0.2, random_state=42)
        edr_models = get_models()
        best_edr_mdl = edr_models.get(best_edr_model_name,
                                       HistGradientBoostingRegressor(max_iter=200, random_state=42))
        pipe_edr = build_pipeline(best_edr_mdl, num_f_event, cat_f_event)
        pipe_edr.fit(X_tr_e, y_tr_e)
        edr_direct_pred = pipe_edr.predict(X_te_e)

        # Align test sets (may differ in length – use intersection of indices)
        common = list(set(te_idx) & set(X_te_e.index))
        if len(common) > 50:
            idx_map_s = {idx: i for i, idx in enumerate(te_idx)}
            idx_map_e = {idx: i for i, idx in enumerate(X_te_e.index)}
            c_s = [idx_map_s[c] for c in common]
            c_e = [idx_map_e[c] for c in common]
            y_actual_recon  = edr_te[c_s]
            y_recon_edr     = edr_reconstructed[c_s]
            y_direct_edr_pred = edr_direct_pred[c_e]

            mae_r, rmse_r, r2_r = eval_single(y_actual_recon, y_recon_edr)
            mae_d, rmse_d, r2_d = eval_single(y_actual_recon, y_direct_edr_pred)
            print(f"  Reconstruction R²:  {r2_r:.4f}  RMSE: {rmse_r:.5f}", flush=True)
            print(f"  Direct EDR R²:      {r2_d:.4f}  RMSE: {rmse_d:.5f}", flush=True)

        # Permutation importance
        try:
            feat_names_svi = num_f_core + cat_f_core
            recon_svi_imp = get_feat_importance(pipe_svi, X_te_s, y_te_s,
                                                 feat_names_svi, n_repeats=8)
        except Exception as e:
            print(f"  [warn] SVI importance failed: {e}", flush=True)

        try:
            feat_names_edr = num_f_event + cat_f_event
            recon_edr_imp = get_feat_importance(pipe_edr, X_te_e, y_te_e,
                                                 feat_names_edr, n_repeats=8)
        except Exception as e:
            print(f"  [warn] EDR importance failed: {e}", flush=True)

    # ══════════════════════════════════════════════════════════════════════════
    # SAVE CSVs
    # ══════════════════════════════════════════════════════════════════════════

    print("\n--- Saving CSVs ---", flush=True)

    df_svi_res.to_csv(PROC / "ml_fragility_target_model_comparison.csv", index=False)
    df_multi_res.to_csv(PROC / "ml_fragility_multi_model_comparison.csv", index=False)
    df_edr_res.to_csv(PROC / "ml_direct_edr_model_comparison.csv", index=False)

    if recon_svi_imp is not None:
        recon_svi_imp.to_csv(PROC / "ml_fragility_target_feature_importance.csv", index=False)
    if recon_edr_imp is not None:
        recon_edr_imp.to_csv(PROC / "ml_edr_feature_importance.csv", index=False)

    # Summary table
    all_combined = pd.DataFrame(all_results)
    all_combined.to_csv(PROC / "ml_target_strategy_summary.csv", index=False)

    # Predictions export
    if y_actual_recon is not None:
        pd.DataFrame({
            "Actual_EDR":         y_actual_recon,
            "Reconstructed_EDR":  y_recon_edr,
            "Direct_EDR":         y_direct_edr_pred,
        }).to_csv(PROC / "ml_fragility_target_predictions.csv", index=False)

    print("[csv]  saved to data/processed/", flush=True)

    # ══════════════════════════════════════════════════════════════════════════
    # FIGURES
    # ══════════════════════════════════════════════════════════════════════════

    print("\n--- Generating figures ---", flush=True)

    fig_target_strategy_overview()

    # Model comparison: SVI target (hazard-independent)
    if not df_svi_res.empty:
        fig_model_comparison(
            df_svi_res,
            "Hazard-Independent Model: SVI (Fragility Scalar) Prediction\n"
            "All feature families, 13 models",
            "ml_fragility_model_comparison.png"
        )
        fig_top5(
            df_svi_res,
            "Top-5 Models – Hazard-Independent SVI Target",
            "ml_top5_models.png"
        )

    # Actual vs predicted for best multi-output fragility model
    if best_multi_info is not None:
        fig_actual_vs_predicted_multi(
            best_multi_info["y_te"],
            best_multi_info["y_pred"],
            FRAGILITY_TARGETS,
            f"Fragility Multi-Output: Actual vs Predicted\n"
            f"Best model: {best_multi_info['model']} ({best_multi_info['family']})",
            "ml_fragility_actual_vs_predicted.png"
        )
        fig_residuals(
            best_multi_info["y_te"],
            best_multi_info["y_pred"],
            f"Residual Diagnostics – Fragility Multi-Output "
            f"({best_multi_info['model']})",
            "ml_residual_diagnostics.png",
            target_idx=0   # DS1 median residuals
        )

    # Reconstruction vs direct EDR
    if y_actual_recon is not None and y_recon_edr is not None and pga_te_vals is not None:
        n_rec = len(y_actual_recon)
        recon_sub_aligned = pd.DataFrame({
            "pga": pga_te_vals[:n_rec],
            "EDR": y_actual_recon,
        })
        fig_reconstruction_vs_edr(
            recon_sub_aligned,
            y_actual_recon,
            y_recon_edr,
            y_direct_edr_pred,
            "ml_fragility_reconstruction_vs_edr.png"
        )

    # Ablation
    if not df_svi_res.empty and not df_edr_res.empty:
        fig_ablation(df_svi_res, df_edr_res, "ml_target_ablation.png")

    # Feature importance
    if recon_svi_imp is not None and recon_edr_imp is not None:
        fig_feature_importance(recon_svi_imp, recon_edr_imp,
                               "ml_target_feature_importance.png")

    # NDVI context role
    fig_ndvi_context_role(df, "ml_ndvi_context_role.png")

    # Fragility curves
    best_frag_pipe_for_curves = None
    best_frag_info_for_curves = None
    if best_multi_info is not None:
        best_frag_pipe_for_curves = best_multi_info["pipe"]
        best_frag_info_for_curves = best_multi_info
    fig_fragility_curves(frag_valid, best_frag_pipe_for_curves,
                         best_frag_info_for_curves, "ml_fragility_curves.png")

    # Partial dependence
    if len(recon_df) > 200 and pipe_svi is not None:
        fig_partial_dependence(
            recon_df, pipe_svi,
            FEATURE_FAMILIES["Structural Core"]["num"],
            FEATURE_FAMILIES["Structural Core"]["cat"],
            "SVI (fragility scalar)",
            "ml_partial_dependence.png"
        )

    fig_framework_summary("ml_framework_summary.png")

    # ══════════════════════════════════════════════════════════════════════════
    # CONSOLE SUMMARY
    # ══════════════════════════════════════════════════════════════════════════

    print("\n" + "=" * 72)
    print("  STUDY RESULTS SUMMARY")
    print("=" * 72)

    # Best hazard-independent models
    if not df_svi_res.empty:
        best5 = (df_svi_res.dropna(subset=["Holdout_R2"])
                 .sort_values("Holdout_R2", ascending=False)
                 .head(5)[["Feature Family", "Model", "Holdout_R2", "Holdout_RMSE"]])
        print("\nTop-5 Hazard-Independent (SVI target):")
        print(best5.to_string(index=False))

    if not df_edr_res.empty:
        best_edr5 = (df_edr_res.dropna(subset=["Holdout_R2"])
                     .sort_values("Holdout_R2", ascending=False)
                     .head(5)[["Feature Family", "Model", "Holdout_R2", "Holdout_RMSE"]])
        print("\nTop-5 Event-Damage (EDR target):")
        print(best_edr5.to_string(index=False))

    if y_actual_recon is not None:
        print(f"\nReconstruction comparison (fragility → EDR vs direct EDR):")
        print(f"  Fragility-first R²  : {r2_r:.4f}  RMSE: {rmse_r:.5f}")
        print(f"  Direct EDR model R² : {r2_d:.4f}  RMSE: {rmse_d:.5f}")
        print(f"  Gap (direct - recon): ΔR²={r2_d - r2_r:.4f}  ΔRMSE={rmse_d - rmse_r:.5f}")

    print("\nSVI contribution (structural-only vs structural+SVI, best model RMSE):")
    for fam in ["Structural Core", "Structural + SVI"]:
        sub = df_svi_res[df_svi_res["Feature Family"] == fam].dropna(subset=["Holdout_RMSE"])
        if len(sub):
            best = sub.sort_values("Holdout_RMSE").iloc[0]
            print(f"  {fam:30s}  RMSE={best['Holdout_RMSE']:.5f}  R²={best['Holdout_R2']:.4f}"
                  f"  ({best['Model']})")

    print("\nNDVI contribution (structural+SVI vs structural+SVI+NDVI, best model RMSE):")
    for fam in ["Structural + SVI", "Structural+SVI+NDVI"]:
        sub = df_svi_res[df_svi_res["Feature Family"] == fam].dropna(subset=["Holdout_RMSE"])
        if len(sub):
            best = sub.sort_values("Holdout_RMSE").iloc[0]
            print(f"  {fam:30s}  RMSE={best['Holdout_RMSE']:.5f}  R²={best['Holdout_R2']:.4f}"
                  f"  ({best['Model']})")

    print("\n[done] Study complete. Check data/processed/ and figures/")
    print("=" * 72 + "\n")


if __name__ == "__main__":
    main()
