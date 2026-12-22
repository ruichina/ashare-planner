#!/usr/bin/env python
"""V2.3 大样本诊断 + V2.1/V2.2/V2.3 三代对比（800 只 / 全区间历史库）。

用法:
    .\\.venv\\Scripts\\python.exe scripts/run_v23_compare.py --mode diag --sample-every 2
    .\\.venv\\Scripts\\python.exe scripts/run_v23_compare.py --mode compare --workers 3
    .\\.venv\\Scripts\\python.exe scripts/run_v23_compare.py --mode all --workers 3

输出:
    data/exports/backtest/v23_diag.json / v23_diag.md
    data/exports/backtest/v23_compare.json / v23_compare.md

说明:
- 诊断口径: 用与 V2.2 实盘相同的 MainlineLeaderStrategy 打分流程，但把风险/评分/相对强度下限放宽，
  收集“通过市场/板块/趋势/硬门槛之后、被风险门槛拦截之前”的全部样本，为其补上未来 5/10/20 日收益；
  stage_raw 是未应用“首次突破限流”的原始结构阶段，用于纯形态切片。
- 对比口径:
  STRICT  = 实盘 config.yaml 原门槛（min_score 60, rr>=2, EV>=0, stop<=9, planner real_rr>=1.5）
  CAL     = V2.2 脚本同一套研究校准（rr>=0.25, EV>=-5, stop<=15, score>=45, planner real_rr>=0.25）
  V2.3 仅在回测配置副本中启用 v23 参数，不修改 config.yaml。
"""
from __future__ import annotations

import argparse
import copy
import gc
import json
import math
import os
import re
import sys
import time
import traceback
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

from ashare_planner.backtest.data import HistoryStore  # noqa: E402
from ashare_planner.backtest.engine import PortfolioBacktester  # noqa: E402
from ashare_planner.backtest.metrics import factor_ic_analysis, forward_returns_stats  # noqa: E402
from ashare_planner.backtest.runner import BacktestRunner  # noqa: E402
from ashare_planner.backtest.strategies import StrategyContext  # noqa: E402
from ashare_planner.backtest.v2_backtest import V2BacktestEngine  # noqa: E402
from ashare_planner.config import load_config  # noqa: E402

OUT = ROOT / "data" / "exports" / "backtest"
OUT.mkdir(parents=True, exist_ok=True)

# ============================================================================
# V2.3 候选参数（仅在脚本内的配置副本启用；diag 后按大样本切片调整这块）
# ============================================================================
V23_PARAMS: dict[str, Any] = {
    "enabled": True,
    "rs": {
        "mode": "hump",
        "market_weight": 85.0, "sector_weight": 15.0, "percentile_weight": 0.0,
        "market_peak_lo": 3.0, "market_peak_hi": 20.0, "market_zero_at": 45.0, "below_peak_base": 55.0,
        "sector_sat_pct": 10.0, "percentile_lo": 0.5, "min_percentile": None,
    },
    "pattern_scores": {"pullback": 95.0, "early": 82.0, "breakout": 70.0, "acceleration": 88.0},
    "stage_weights": {"acceleration": 0.90},
    "risk": {
        "enabled": True,
        "stop_mode": "closer", "atr_stop_k": 1.3, "min_stop_pct": 2.5, "max_stop_pct": 6.0,
        "target_mode": "atr", "target_atr_k": 3.0, "target_floor_pct": 4.0, "target_cap_pct": 20.0,
        "win_rate": 0.40,
    },
}

CAL_THRESHOLDS = {"min_risk_reward": 0.25, "min_expected_value_pct": -5.0, "max_stop_loss_pct": 15.0,
                  "min_score": 45.0, "min_real_risk_reward": 0.25}

VARIANTS = [
    {"name": "V21_CAL", "legacy": True, "profile": "cal", "v23": False, "label": "V2.1 基线（研究校准）"},
    {"name": "V22_CAL", "legacy": False, "profile": "cal", "v23": False, "label": "V2.2 当前（研究校准）"},
    {"name": "V23_CAL", "legacy": False, "profile": "cal", "v23": True, "label": "V2.3 候选（研究校准）"},
    {"name": "V21_STRICT", "legacy": True, "profile": "strict", "v23": False, "label": "V2.1 基线（LIVE_STRICT）"},
    {"name": "V22_STRICT", "legacy": False, "profile": "strict", "v23": False, "label": "V2.2 当前（LIVE_STRICT）"},
    {"name": "V23_STRICT", "legacy": False, "profile": "strict", "v23": True, "label": "V2.3 候选（LIVE_STRICT）"},
]


def _load_cfg() -> dict[str, Any]:
    try:
        return load_config(ROOT / "config.yaml")
    except TypeError:
        return load_config()


def _open_store(cfg: dict[str, Any]) -> HistoryStore:
    path = ROOT / str((cfg.get("backtest") or {}).get("history_db", "data/backtest/history.sqlite3"))
    for args in ((path,), (str(path),), ()):
        try:
            return HistoryStore(*args)
        except TypeError:
            continue
    raise RuntimeError("无法构造 HistoryStore")


def _config_for(base: dict[str, Any], profile: str, v23: bool) -> dict[str, Any]:
    cfg = copy.deepcopy(base)
    v2 = cfg["screener"]["strategies"]["mainline_leader_v2"]
    if profile == "cal":
        risk = v2.setdefault("risk", {})
        risk["min_risk_reward"] = CAL_THRESHOLDS["min_risk_reward"]
        risk["min_expected_value_pct"] = CAL_THRESHOLDS["min_expected_value_pct"]
        risk["max_stop_loss_pct"] = CAL_THRESHOLDS["max_stop_loss_pct"]
        v2["min_score"] = CAL_THRESHOLDS["min_score"]
        cfg.setdefault("trade_planner", {}).setdefault("take_profit", {})["min_real_risk_reward"] = CAL_THRESHOLDS["min_real_risk_reward"]
    if v23:
        v2["v23"] = copy.deepcopy(V23_PARAMS)
        for _k, _v in (V23_PARAMS.get("stage_weights") or {}).items():
            v2.setdefault("trend", {}).setdefault("stage_weights", {})[_k] = float(_v)
    return cfg


def _num(x: Any) -> float | None:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _stats(vals: list[Any]) -> dict[str, Any]:
    arr = np.array([float(v) for v in vals if _num(v) is not None], dtype=float)
    if arr.size == 0:
        return {"n": 0}
    return {"n": int(arr.size), "mean": round(float(arr.mean()), 3), "median": round(float(np.median(arr)), 3),
            "p10": round(float(np.percentile(arr, 10)), 3), "p25": round(float(np.percentile(arr, 25)), 3),
            "p75": round(float(np.percentile(arr, 75)), 3), "p90": round(float(np.percentile(arr, 90)), 3)}


def _spearman(a: list[Any], b: list[Any]) -> float | None:
    tmp = pd.DataFrame({"a": pd.to_numeric(a, errors="coerce"), "b": pd.to_numeric(b, errors="coerce")}).dropna()
    if len(tmp) < 10:
        return None
    return round(float(tmp["a"].rank().corr(tmp["b"].rank())), 4)


def _attach_forward_returns(rows: list[dict[str, Any]], panel: dict[str, pd.DataFrame], benchmark: pd.DataFrame | None) -> None:
    """为每行补未来 5/10/20 日绝对收益 fwd_N 与相对沪深300超额 exc_N（%）。"""
    if not rows:
        return
    by_code: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        by_code[r["code"]].append(i)
    bclose: dict[str, float] = {}
    bdates: list[str] = []
    if benchmark is not None and not benchmark.empty:
        b = benchmark.copy()
        b["date"] = b["date"].astype(str).str[:10]
        b = b.drop_duplicates("date", keep="last").sort_values("date")
        bdates = b["date"].tolist()
        bclose = {d: float(c) for d, c in zip(b["date"], pd.to_numeric(b["close"], errors="coerce"))}
    bidx = {d: i for i, d in enumerate(bdates)}
    for code, idxs in by_code.items():
        df = panel.get(code)
        if df is None or df.empty:
            continue
        ds = df["date"].astype(str).str[:10].tolist()
        closes = pd.to_numeric(df["close"], errors="coerce").values
        dmap = {d: i for i, d in enumerate(ds)}
        for i in idxs:
            d = rows[i]["date"]
            j = dmap.get(d)
            if j is None:
                continue
            for h in (5, 10, 20):
                if j + h < len(closes) and closes[j] > 0 and math.isfinite(float(closes[j + h])):
                    sr = (float(closes[j + h]) / float(closes[j]) - 1.0) * 100.0
                    rows[i][f"fwd_{h}"] = sr
                    bj = bidx.get(d)
                    if bj is not None and bj + h < len(bdates) and bclose.get(bdates[bj], 0.0) > 0:
                        br = (bclose[bdates[bj + h]] / bclose[bdates[bj]] - 1.0) * 100.0
                        rows[i][f"exc_{h}"] = sr - br


def _bucket_excess(x: Any) -> str:
    v = _num(x)
    if v is None:
        return "缺失"
    for hi, label in [(-1e-9, "<0"), (3, "0~3"), (6, "3~6"), (10, "6~10"), (15, "10~15"), (25, "15~25"), (40, "25~40")]:
        if v < float(hi):
            return label
    return ">=40"


def _bucket_percentile(x: Any) -> str:
    v = _num(x)
    if v is None:
        return "缺失"
    for hi, label in [(0.2, "<20%"), (0.4, "20%~40%"), (0.6, "40%~60%"), (0.8, "60%~80%"), (0.9, "80%~90%"),
                      (0.95, "90%~95%"), (1.0001, "95%~100%")]:
        if v < float(hi):
            return label
    return ">=100%"


def _bucket_ret20(x: Any) -> str:
    v = _num(x)
    if v is None:
        return "缺失"
    for hi, label in [(-1e-9, "<0"), (10, "0~10"), (20, "10~20"), (35, "20~35"), (50, "35~50"), (1e9, ">=50")]:
        if v < float(hi):
            return label
    return ">=50"


def _group_stats(rows: list[dict[str, Any]], keyfn) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[str(keyfn(r))].append(r)
    out: list[dict[str, Any]] = []
    for g, items in groups.items():
        rec: dict[str, Any] = {"group": g, "n": len(items)}
        for h in (5, 10, 20):
            fv = [_num(r.get(f"fwd_{h}")) for r in items]
            ev = [_num(r.get(f"exc_{h}")) for r in items]
            fv = [x for x in fv if x is not None]
            ev = [x for x in ev if x is not None]
            rec[f"fwd_{h}"] = round(float(np.mean(fv)), 3) if fv else None
            rec[f"exc_{h}"] = round(float(np.mean(ev)), 3) if ev else None
            rec[f"win_{h}"] = round(100.0 * sum(1 for x in fv if x > 0) / len(fv), 1) if fv else None
            rec[f"win_exc_{h}"] = round(100.0 * sum(1 for x in ev if x > 0) / len(ev), 1) if ev else None
        out.append(rec)
    order = ["<0", "0~3", "3~6", "6~10", "10~15", "15~25", "25~40", ">=40", "缺失",
             "<20%", "20%~40%", "40%~60%", "60%~80%", "80%~90%", "90%~95%", "95%~100%",
             "<0", "0~10", "10~20", "20~35", "35~50", ">=50",
             "breakout", "breakout_first", "breakout_nonfirst", "early", "pullback", "acceleration", "downtrend", "exhaustion"]
    def _key(rec):
        g = rec["group"]
        return (order.index(g) if g in order else 999, g)
    out.sort(key=_key)
    return out


def _alt_geometry(r: dict[str, Any]) -> dict[str, float] | None:
    """按 V23_PARAMS 的止损/目标规则对一条诊断样本做反事实测算（仅用于筛选门槛通过率评估）。"""
    close = _num(r.get("close")); stop0 = _num(r.get("stop_price")); atr = _num(r.get("atr"))
    atr_pct = _num(r.get("atr_pct")); t = _num(r.get("target_price"))
    if not close or close <= 0 or not atr_pct or atr_pct <= 0:
        return None
    r23 = V23_PARAMS.get("risk") or {}
    support_dist = None
    support = _num(r.get("support_price"))
    if support is not None and support > 0:
        support_dist = (close - support) / close * 100.0
    atr_dist = float(r23.get("atr_stop_k", 1.5)) * atr_pct
    mode = str(r23.get("stop_mode", "closer"))
    if mode == "atr":
        base = atr_dist
    elif mode == "support_buffer":
        base = (support_dist + float(r23.get("support_buffer_pct", 1.0))) if support_dist is not None else atr_dist
    else:
        base = min(atr_dist, support_dist) if support_dist is not None else atr_dist
    stop_pct = min(max(base, float(r23.get("min_stop_pct", 2.5))), float(r23.get("max_stop_pct", 6.0)))
    if str(r23.get("target_mode", "atr")) == "resistance2":
        tg = None
    else:
        tg = float(r23.get("target_atr_k", 2.6)) * atr_pct
        tg = min(max(tg, float(r23.get("target_floor_pct", 4.0))), float(r23.get("target_cap_pct", 20.0)))
    if tg is None:
        return None
    win = float(r23.get("win_rate", 0.40))
    return {"stop_pct": stop_pct, "target_gain_pct": tg, "rr": tg / stop_pct if stop_pct > 0 else 0.0,
            "ev": win * tg - (1.0 - win) * stop_pct - 0.35}


def run_diag(sample_every: int = 2) -> dict[str, Any]:
    t0 = time.time()
    cfg0 = _load_cfg()
    store = _open_store(cfg0)
    runner = BacktestRunner(cfg0, store)
    panel, industry_map, dates, benchmark = runner._load()
    try:
        sh_index = store.load_index("sh000001")
    except Exception:  # noqa: BLE001
        sh_index = None
    eval_dates = dates[:: max(1, int(sample_every))]
    cfg = copy.deepcopy(cfg0)
    v2 = cfg["screener"]["strategies"]["mainline_leader_v2"]
    v2["min_score"] = -1e9
    rs = v2.setdefault("relative_strength", {})
    rs["vs_market_min_excess_pct"] = -1e9
    rs["vs_sector_min_excess_pct"] = -1e9
    rs["leader_rank_percentile_min"] = 0.0
    risk = v2.setdefault("risk", {})
    risk["min_risk_reward"] = -1e9
    risk["min_expected_value_pct"] = -1e9
    risk["max_stop_loss_pct"] = 1e9
    ctx = StrategyContext(panel, industry_map, dates, cfg, benchmark)
    engine = V2BacktestEngine(cfg, ctx, regime_benchmark=sh_index)
    rows: list[dict[str, Any]] = []
    print(f"[diag] 样本 {len(panel)} 股 / {len(dates)} 交易日 / 诊断日 {len(eval_dates)}（每 {sample_every} 日）", flush=True)
    for di, d in enumerate(eval_dates):
        sigs = engine.generate(d, details=True)
        for s in sigs:
            m = s.get("metrics") or {}
            rows.append({
                "date": d, "code": s["code"], "name": s.get("name"), "industry": m.get("sw_industry"),
                "score": s.get("score"), "stage": s.get("stage"), "stage_raw": m.get("stage_raw", s.get("stage")),
                "excess_market": m.get("excess_market"), "excess_sector": m.get("excess_sector"),
                "leader_percentile": m.get("leader_percentile"), "ret5": m.get("ret5"), "ret20": m.get("ret20"),
                "ret60": m.get("ret60"), "atr_pct": m.get("atr_pct"), "stop_pct": m.get("stop_pct"),
                "target_gain_pct": m.get("target_gain_pct"), "risk_reward": m.get("risk_reward"),
                "expected_value_pct": m.get("expected_value_pct"), "stop_price": m.get("stop_price"),
                "support_price": m.get("support_price"), "atr_stop": m.get("atr_stop"), "target_price": m.get("target_price"),
                "close": m.get("price"), "atr": m.get("atr"), "volume_ratio_20": m.get("volume_ratio_20"),
                "close_position": m.get("close_position"), "distribution_days": m.get("distribution_days"),
                "divergence": m.get("divergence"), "target_basis": m.get("target_basis"),
                "breakout_blocked_reason": m.get("breakout_blocked_reason") or "",
                "sub_scores": s.get("factors"), "market_score": m.get("market_score"),
                "sector_strength_score": m.get("sector_strength_score"),
            })
        if di % 20 == 0:
            print(f"[diag] {di + 1}/{len(eval_dates)} {d} rows={len(rows)} elapsed={time.time() - t0:.1f}s", flush=True)
    print(f"[diag] 采集完成 rows={len(rows)} elapsed={time.time() - t0:.1f}s，补前向收益...", flush=True)
    _attach_forward_returns(rows, panel, benchmark)

    risk_rows = rows
    risk: dict[str, Any] = {"n": len(risk_rows)}
    for field in ("atr_pct", "stop_pct", "target_gain_pct", "risk_reward", "expected_value_pct"):
        risk[field] = _stats([r.get(field) for r in risk_rows])
    atr_dist = [((_num(r.get("close")) or 0) - (_num(r.get("atr_stop")) or 0)) / (_num(r.get("close")) or 1) * 100.0 for r in risk_rows]
    sup_dist = [((_num(r.get("close")) or 0) - (_num(r.get("support_price")) or 0)) / (_num(r.get("close")) or 1) * 100.0 for r in risk_rows]
    risk["atr_stop_dist_pct"] = _stats(atr_dist)
    risk["support_stop_dist_pct"] = _stats(sup_dist)
    atr_wider = sum(1 for a, s in zip(atr_dist, sup_dist) if a > s)
    risk["stop_binding"] = {"atr_stop_wider_n": atr_wider, "support_wider_n": len(risk_rows) - atr_wider,
                            "atr_wider_share_pct": round(100.0 * atr_wider / max(1, len(risk_rows)), 1)}
    def _basis_label(t: Any) -> str:
        t = str(t or "")
        for _k in ("20日箱体前高", "昨日20日高点", "60日波段高点", "布林上轨", "上方无技术阻力", "整数关口"):
            if _k in t:
                return _k
        return t.split(" ")[0] if t else "未知"
    risk["target_basis_counts"] = dict(Counter(_basis_label(r.get("target_basis")) for r in risk_rows))
    gates = risk_rows
    funnel = []
    for label, pred in [
        ("样本（风险门槛前）", lambda r: True),
        ("止损<=9%", lambda r: (_num(r.get("stop_pct")) or 99) <= 9.0),
        ("止损<=9% 且 rr>=2.0", lambda r: (_num(r.get("stop_pct")) or 99) <= 9.0 and (_num(r.get("risk_reward")) or 0) >= 2.0),
        ("止损<=9% 且 rr>=1.5", lambda r: (_num(r.get("stop_pct")) or 99) <= 9.0 and (_num(r.get("risk_reward")) or 0) >= 1.5),
        ("止损<=9% 且 EV>=0", lambda r: (_num(r.get("stop_pct")) or 99) <= 9.0 and (_num(r.get("expected_value_pct")) or -99) >= 0.0),
        ("三项全过（止损/rr2.0/EV）", lambda r: (_num(r.get("stop_pct")) or 99) <= 9.0 and (_num(r.get("risk_reward")) or 0) >= 2.0 and (_num(r.get("expected_value_pct")) or -99) >= 0.0),
    ]:
        n = sum(1 for r in gates if pred(r))
        funnel.append({"label": label, "n": n, "share_pct": round(100.0 * n / max(1, len(gates)), 2)})
    risk["gate_funnel"] = funnel
    alt = [x for x in (_alt_geometry(r) for r in risk_rows) if x]
    if alt:
        risk["counterfactual_v23"] = {
            "n": len(alt),
            "stop_pct": _stats([x["stop_pct"] for x in alt]), "target_gain_pct": _stats([x["target_gain_pct"] for x in alt]),
            "rr": _stats([x["rr"] for x in alt]), "ev": _stats([x["ev"] for x in alt]),
            "live_gate_pass_n": sum(1 for x in alt if x["stop_pct"] <= 9.0 and x["rr"] >= 2.0 and x["ev"] >= 0.0),
            "live_gate_pass_pct": round(100.0 * sum(1 for x in alt if x["stop_pct"] <= 9.0 and x["rr"] >= 2.0 and x["ev"] >= 0.0) / len(alt), 2),
            "rr_ge_1_5_n": sum(1 for x in alt if x["rr"] >= 1.5),
            "note": "按当前 V23_PARAMS 对每条风险门槛前样本做反事实重算；不是组合回测收益，仅看门槛放行量。",
        }

    rs_slices = {
        "excess_market": _group_stats(rows, lambda r: _bucket_excess(r.get("excess_market"))),
        "percentile": _group_stats(rows, lambda r: _bucket_percentile(r.get("leader_percentile"))),
        "excess_sector": _group_stats(rows, lambda r: _bucket_excess(r.get("excess_sector"))),
        "ret20": _group_stats(rows, lambda r: _bucket_ret20(r.get("ret20"))),
        "ic": {f"{x}_vs_exc{h}": _spearman([r.get(x) for r in rows], [r.get(f"exc_{h}") for r in rows])
               for x in ("excess_market", "excess_sector", "leader_percentile", "ret20") for h in (5, 10, 20)},
    }
    breakout_rows = [r for r in rows if r.get("stage_raw") == "breakout"]
    pattern_slices = {
        "stage_raw": _group_stats(rows, lambda r: r.get("stage_raw") or "missing"),
        "stage_v22": _group_stats(rows, lambda r: r.get("stage") or "missing"),
        "breakout_first_vs_blocked": _group_stats(breakout_rows, lambda r: "breakout_nonfirst" if str(r.get("breakout_blocked_reason") or "").strip() else "breakout_first"),
    }
    payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "meta": {"stocks": len(panel), "trading_days_total": len(dates), "diag_dates": len(eval_dates),
                 "start": dates[0], "end": dates[-1], "sample_every": sample_every, "rows": len(rows),
                 "universe_note": "通过市场/板块/趋势/硬门槛后的 V2.2 评分前置样本（放宽 rs/score/risk 门槛，用于切片）；非严格可交易信号。",
                 "elapsed_s": round(time.time() - t0, 1)},
        "risk": risk, "rs": rs_slices, "pattern": pattern_slices,
    }
    (OUT / "v23_diag.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_diag(payload)
    (OUT / "v23_diag.md").write_text(md, encoding="utf-8")
    print(md, flush=True)
    try:
        store.close()
    except Exception:  # noqa: BLE001
        pass
    return payload


def _fmt_num(x: Any, digits: int = 2, suffix: str = "") -> str:
    v = _num(x)
    if v is None:
        return "—"
    return f"{v:.{digits}f}{suffix}"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(x) for x in row) + " |")
    return "\n".join(lines)


def _slice_table(title: str, items: list[dict[str, Any]]) -> str:
    rows = [[x["group"], str(x["n"]), _fmt_num(x.get("fwd_5")), _fmt_num(x.get("exc_5")), _fmt_num(x.get("win_5"), 1, "%"),
             _fmt_num(x.get("fwd_10")), _fmt_num(x.get("exc_10")), _fmt_num(x.get("win_10"), 1, "%"),
             _fmt_num(x.get("fwd_20")), _fmt_num(x.get("exc_20")), _fmt_num(x.get("win_20"), 1, "%")] for x in items]
    return f"**{title}**\n\n" + _table(["分组", "N", "5日收益%", "5日超额%", "5日胜率", "10日收益%", "10日超额%", "10日胜率", "20日收益%", "20日超额%", "20日胜率"], rows)


def render_diag(d: dict[str, Any]) -> str:
    meta = d["meta"]; risk = d["risk"]; rs = d["rs"]; pat = d["pattern"]
    lines = ["# V2.3 大样本诊断（风险收益门槛 + RS/形态切片）", "",
             f"- 生成时间：{d['created_at']}",
             f"- 样本：{meta['stocks']} 只股票 / {meta['trading_days_total']} 交易日（{meta['start']} ~ {meta['end']}）；诊断日 {meta['diag_dates']}（每 {meta['sample_every']} 日采样），前置样本 {meta['rows']} 条，耗时 {meta['elapsed_s']}s",
             f"- 口径：{meta['universe_note']}", ""]
    lines += ["## 1. 风险收益几何：止损太宽，还是目标太近？", ""]
    metric_labels = [("atr_pct", "ATR 占价 %"), ("atr_stop_dist_pct", "ATR 止损距离 %（2.2×ATR 推算）"),
                     ("stop_pct", "V2.2 实际止损距离 %（min 取更宽）"), ("target_gain_pct", "第一目标涨幅 %（最近阻力）"),
                     ("risk_reward", "盈亏比 rr"), ("expected_value_pct", "EV %（胜率40%，成本0.35%）")]
    trs = []
    for key, label in metric_labels:
        s = risk.get(key) or {}
        trs.append([label, _fmt_num(s.get("n"), 0), _fmt_num(s.get("p25")), _fmt_num(s.get("p50")), _fmt_num(s.get("p75")), _fmt_num(s.get("p90")), _fmt_num(s.get("mean"))])
    lines.append(_table(["指标", "N", "P25", "中位数", "P75", "P90", "均值"], trs))
    sb = risk.get("stop_binding", {})
    lines += ["", f"- V2.2 止损取 min(结构支撑, 价−k×ATR)（更宽保护价）：ATR 止损更宽/成为约束的样本 {sb.get('atr_stop_wider_n', 0)} 条（{sb.get('atr_wider_share_pct', 0)}%）；结构支撑更宽 {sb.get('support_wider_n', 0)} 条。"]
    lines += [""]
    lines += ["**实盘风险门槛漏斗（风险门槛前样本）**", ""]
    lines.append(_table(["门槛", "剩余样本", "占比"], [[x["label"], str(x["n"]), f"{x['share_pct']}%"] for x in risk.get("gate_funnel", [])]))
    cf = risk.get("counterfactual_v23")
    if cf:
        lines += ["", "**反事实：按当前 V2.3 候选止损/目标口径重算（同一批前置样本）**", ""]
        trs = [[label, _fmt_num(cf.get("stop_pct", {}).get("median")), _fmt_num(cf.get("target_gain_pct", {}).get("median")),
                _fmt_num(cf.get("rr", {}).get("median")), _fmt_num(cf.get("ev", {}).get("median"))] for label in ["中位数"]]
        lines.append(_table(["指标", "止损距离 %", "目标涨幅 %", "盈亏比", "EV %"], trs))
        lines.append(f"- 反事实下同时满足 LIVE_STRICT 风险门槛（止损≤9%、rr≥2.0、EV≥0）的样本 {cf.get('live_gate_pass_n')} / {cf.get('n')} 条（{cf.get('live_gate_pass_pct')}%）；rr≥1.5 的样本 {cf.get('rr_ge_1_5_n')} 条。")
        lines.append(f"- 说明：{cf.get('note')}")
    lines += ["", "## 2. RS 原始超额 / 行业内分位切片", "", "收益为未来 N 个交易日收盘相对当日的绝对收益与相对沪深300超额（%），胜率为绝对收益>0占比。", ""]
    for k, title in [("excess_market", "按加权相对沪深300超额 excess_market（百分点）"), ("percentile", "按行业内 20 日涨幅分位 leader_percentile"), ("excess_sector", "按相对行业超额 excess_sector（百分点）"), ("ret20", "按原始 20 日涨幅 ret20（%）")]:
        lines += [_slice_table(title, rs.get(k, [])), ""]
    lines += ["**原始因子 Spearman Rank IC**", ""]
    ic_rows = [[k, _fmt_num(v, 4)] for k, v in rs.get("ic", {}).items()]
    lines.append(_table(["因子 vs 未来超额", "Rank IC"], ic_rows))
    lines += ["", "## 3. 形态 / 阶段子状态切片", ""]
    lines += [_slice_table("原始结构阶段 stage_raw（未应用首次突破限流）", pat.get("stage_raw", [])), ""]
    lines += [_slice_table("V2.2 实际阶段 stage（应用首次突破限流后）", pat.get("stage_v22", [])), ""]
    lines += [_slice_table("原始 breakout 中：首次突破 vs 非首次被限流", pat.get("breakout_first_vs_blocked", [])), ""]
    return "\n".join(lines) + "\n"


def _run_one(job: dict[str, Any], hold: int = 20, step: int = 16) -> dict[str, Any]:
    name = job["name"]
    t0 = time.time()
    try:
        cfg0 = _load_cfg()
        store = _open_store(cfg0)
        runner = BacktestRunner(cfg0, store)
        panel, industry_map, dates, benchmark = runner._load()
        try:
            sh_index = store.load_index("sh000001")
        except Exception:  # noqa: BLE001
            sh_index = None
        cfg = _config_for(cfg0, job["profile"], bool(job["v23"]))
        ctx = StrategyContext(panel, industry_map, dates, cfg, benchmark)
        engine = V2BacktestEngine(cfg, ctx, regime_benchmark=sh_index, legacy=bool(job["legacy"]))
        signals: dict[str, list[dict[str, Any]]] = {}
        eval_dates = dates[:: max(1, int(step))]
        for di, d in enumerate(eval_dates):
            sigs = engine.generate(d)
            if sigs:
                signals[d] = sigs
            if di % 100 == 0:
                print(f"[{name}] day {di + 1}/{len(eval_dates)} signals={sum(len(v) for v in signals.values())} elapsed={time.time() - t0:.0f}s", flush=True)
        bt = PortfolioBacktester(cfg, panel, dates, industry_map, benchmark)
        res = bt.run(signals, hold_days=hold)
        records = runner._forward_returns(signals, panel, dates)
        try:
            ic = factor_ic_analysis(records, horizons=(5, 10))
        except Exception as e:  # noqa: BLE001
            ic = {"error": repr(e)}
        try:
            fwd = forward_returns_stats(records)
        except Exception as e:  # noqa: BLE001
            fwd = {"error": repr(e)}
        actionable = sum(1 for sigs in signals.values() for s in sigs if (s.get("plan") or {}).get("actionable"))
        signal_count = sum(len(v) for v in signals.values())
        out = {"name": name, "label": job["label"], "legacy": bool(job["legacy"]), "profile": job["profile"], "v23": bool(job["v23"]),
               "universe": {"stocks": len(panel), "trading_days": len(dates), "start": dates[0], "end": dates[-1]},
               "eval_days": len(eval_dates), "every": int(step),
               "signal_count": signal_count, "actionable_signals": actionable, "days_with_signals": len(signals),
               "metrics": res.get("metrics") or {}, "trades": res.get("trades") or [], "equity_curve": res.get("equity_curve") or [],
               "factor_ic": ic, "forward": fwd, "elapsed_s": round(time.time() - t0, 1),
               "config_used": {"profile": job["profile"], "v23": copy.deepcopy(V23_PARAMS) if job["v23"] else None}}
        print(f"[{name}] DONE signals={signal_count} actionable={actionable} trades={len(out['trades'])} elapsed={out['elapsed_s']}s", flush=True)
        try:
            store.close()
        except Exception:  # noqa: BLE001
            pass
        return out
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return {"name": name, "label": job["label"], "error": traceback.format_exc(), "elapsed_s": round(time.time() - t0, 1)}


def _find_factor_dict(obj: Any, factor: str) -> dict[str, Any] | None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() == factor.lower() and isinstance(v, dict):
                return v
        for v in obj.values():
            r = _find_factor_dict(v, factor)
            if r is not None:
                return r
    return None


def _pick_ic(fd: dict[str, Any] | None, h: int) -> float | None:
    if not isinstance(fd, dict):
        return None
    hv = fd.get(f"{h}d")
    if isinstance(hv, dict) and _num(hv.get("rank_ic")) is not None:
        return _num(hv.get("rank_ic"))
    for k in (f"ic_{h}", f"ic_{h}d", f"rank_ic_{h}", f"rank_ic_{h}d", f"ic{h}", f"rank_ic{h}", str(h)):
        if _num(fd.get(k)) is not None:
            return _num(fd.get(k))
    for k, v in fd.items():
        if isinstance(v, (int, float)) and "ic" in str(k).lower() and str(h) in re.findall(r"\d+", str(k)):
            return float(v)
    return None


def _fmt_factor_ic(ic: Any) -> dict[str, Any]:
    out = {}
    if not isinstance(ic, dict) or "error" in ic:
        return out
    for factor, label in [("market", "大盘"), ("sector", "板块"), ("rs", "RS"), ("pattern", "形态"), ("vp", "量价"), ("rr", "风险收益")]:
        fd = _find_factor_dict(ic, factor)
        out[factor] = {"label": label, "ic_5": _pick_ic(fd, 5), "ic_10": _pick_ic(fd, 10)}
    return out


def render_compare(payload: dict[str, Any], diag: dict[str, Any] | None = None) -> str:
    variants = {v["name"]: v for v in payload["variants"]}
    meta = payload.get("meta") or {}
    lines = ["# V2.3 大样本三代对比报告（V2.1 / V2.2 / V2.3）", "",
             "> ⚠️ **样本内迭代声明**：V2.2 → V2.7 的每一版都在同一份 800 只 × 约 800 个交易日的旧样本上反复调参并按同一套指标挑选，版本间差异属于**样本内拟合**，不能当作样本外有效性证据。请看扩容后 2256 只（含退市股）报告 `backtest_latest.md` 的“时间顺序滚动验证”与“留出集单次验证”两节。", "",
             f"- 生成时间：{payload['created_at']}",
             f"- 样本：{meta.get('stocks', '—')} 只股票 / {meta.get('trading_days', '—')} 交易日（{meta.get('start', '—')} ~ {meta.get('end', '—')}）",
             "- 执行引擎：PortfolioBacktester._run_v2_plans（T+1、低吸区间/触发价、止损、三档止盈、ATR 自适应移动止盈、隔夜高开>2.5%作废 breakout 追高、时间止损、佣金/印花税/过户费/滑点）",
             "- 口径：STRICT = 实盘 config.yaml 原门槛；CAL = V2.2 对照脚本同一套研究校准。V2.3 参数只存在于回测副本，未修改 config.yaml。", ""]
    lines += ["## 1. 核心三代对比", "", "### 1.1 研究校准口径（同一套宽松风险门槛，仅比较评分与目标/止损口径）", ""]
    hdr = ["方案", "候选信号数", "可执行计划数", "有信号日", "平仓交易数", "胜率%", "盈亏比", "总收益%", "年化%", "最大回撤%", "总费用"]
    rows = []
    for name in ("V21_CAL", "V22_CAL", "V23_CAL"):
        v = variants.get(name)
        if not v or v.get("error"):
            rows.append([name] + ["ERROR"] * 10); continue
        m = v.get("metrics") or {}
        rows.append([v["label"], str(v.get("signal_count", 0)), str(v.get("actionable_signals", 0)), str(v.get("days_with_signals", 0)),
                     str(m.get("trades_closed", len(v.get("trades") or []))), _fmt_num(m.get("win_rate_pct")), _fmt_num(m.get("payoff_ratio")),
                     _fmt_num(m.get("total_return_pct")), _fmt_num(m.get("annualized_return_pct")), _fmt_num(m.get("max_drawdown_pct")), _fmt_num(m.get("total_fees"))])
    lines.append(_table(hdr, rows))
    lines += ["", "### 1.2 LIVE_STRICT 实盘口径（config.yaml 原门槛，未校准）", ""]
    rows = []
    for name in ("V21_STRICT", "V22_STRICT", "V23_STRICT"):
        v = variants.get(name)
        if not v or v.get("error"):
            rows.append([name] + ["ERROR"] * 10); continue
        m = v.get("metrics") or {}
        rows.append([v["label"], str(v.get("signal_count", 0)), str(v.get("actionable_signals", 0)), str(v.get("days_with_signals", 0)),
                     str(m.get("trades_closed", len(v.get("trades") or []))), _fmt_num(m.get("win_rate_pct")), _fmt_num(m.get("payoff_ratio")),
                     _fmt_num(m.get("total_return_pct")), _fmt_num(m.get("annualized_return_pct")), _fmt_num(m.get("max_drawdown_pct")), _fmt_num(m.get("total_fees"))])
    lines.append(_table(hdr, rows))
    lines += ["", "> 说明：候选信号数 = 通过评分/门槛进入 `signals` 的全部记录（含不可执行观察档）；可执行计划数 = `plan.actionable=True`；平仓交易数来自组合回测。零交易时胜率/盈亏比为—。", ""]

    lines += ["## 2. 六维子因子 Rank IC（未来 5 / 10 日相对沪深300超额）", ""]
    trs = []
    for name in ("V21_CAL", "V22_CAL", "V23_CAL", "V21_STRICT", "V22_STRICT", "V23_STRICT"):
        v = variants.get(name)
        if not v or v.get("error"):
            trs.append([name] + ["—"] * 24); continue
        fi = _fmt_factor_ic(v.get("factor_ic"))
        row = [v["label"]]
        for factor in ("market", "sector", "rs", "pattern", "vp", "rr"):
            row.append(_fmt_num(fi.get(factor, {}).get("ic_5"), 3))
            row.append(_fmt_num(fi.get(factor, {}).get("ic_10"), 3))
        trs.append(row)
    lines.append(_table(["方案", "大盘5", "大盘10", "板块5", "板块10", "RS5", "RS10", "形态5", "形态10", "量价5", "量价10", "风险5", "风险10"], trs))
    lines += ["", "注：IC 仅在候选信号样本上计算；STRICT 候选极少或为 0 时 IC 无统计意义（显示—）。原始全样本 RS/形态切片见第 3 节与 `v23_diag.md`。", ""]

    if diag:
        lines += ["## 3. 800 只大样本诊断摘要", "", f"- 诊断样本：{diag['meta']['rows']} 条前置样本，{diag['meta']['diag_dates']} 个诊断日，{diag['meta']['stocks']} 只股票（{diag['meta']['start']} ~ {diag['meta']['end']}）。", ""]
        risk = diag["risk"]
        trs = []
        for key, label in [("atr_pct", "ATR%"), ("atr_stop_dist_pct", "ATR止损距离%（2.2×ATR）"),
                           ("stop_pct", "V2.2实际止损%"), ("target_gain_pct", "最近阻力目标涨幅%"), ("risk_reward", "盈亏比"), ("expected_value_pct", "EV%")]:
            s = risk.get(key, {})
            trs.append([label, _fmt_num(s.get("p25")), _fmt_num(s.get("p50")), _fmt_num(s.get("p75")), _fmt_num(s.get("p90")), _fmt_num(s.get("mean"))])
        lines.append(_table(["风险指标", "P25", "中位数", "P75", "P90", "均值"], trs))
        lines += ["", "**风险门槛漏斗（风险门槛前样本）**", ""]
        lines.append(_table(["门槛", "剩余样本", "占比"], [[x["label"], str(x["n"]), f"{x['share_pct']}%"] for x in risk.get("gate_funnel", [])]))
        cf = risk.get("counterfactual_v23")
        if cf:
            lines.append(f"\n- 按当前 V2.3 止损/目标口径反事实重算：中位止损 {_fmt_num(cf.get('stop_pct', {}).get('median'))}%、中位目标 {_fmt_num(cf.get('target_gain_pct', {}).get('median'))}%、中位 rr {_fmt_num(cf.get('rr', {}).get('median'))}、中位 EV {_fmt_num(cf.get('ev', {}).get('median'))}%；同时满足实盘风险门槛的样本 {cf.get('live_gate_pass_n')}/{cf.get('n')}（{cf.get('live_gate_pass_pct')}%）。")
        lines += ["", "**RS 原始因子切片（未来 5/10 日超额 % 与胜率）**", ""]
        for k, title in [("excess_market", "按加权相对沪深300超额分桶"), ("percentile", "按行业内20日涨幅分位分桶"), ("excess_sector", "按相对行业超额分桶"), ("ret20", "按原始20日涨幅分桶")]:
            items = diag["rs"].get(k, [])
            trs = [[x["group"], str(x["n"]), _fmt_num(x.get("exc_5")), _fmt_num(x.get("win_5"), 1, "%"), _fmt_num(x.get("exc_10")), _fmt_num(x.get("win_10"), 1, "%"), _fmt_num(x.get("exc_20")), _fmt_num(x.get("win_20"), 1, "%")] for x in items]
            lines.append(f"\n*{title}*\n")
            lines.append(_table(["分组", "N", "5日超额%", "5日胜率", "10日超额%", "10日胜率", "20日超额%", "20日胜率"], trs))
        lines += ["", "**形态子状态切片（原始 stage_raw）**", ""]
        trs = [[x["group"], str(x["n"]), _fmt_num(x.get("fwd_5")), _fmt_num(x.get("exc_5")), _fmt_num(x.get("win_5"), 1, "%"), _fmt_num(x.get("fwd_10")), _fmt_num(x.get("exc_10")), _fmt_num(x.get("win_10"), 1, "%"), _fmt_num(x.get("exc_20")), _fmt_num(x.get("win_20"), 1, "%")] for x in diag["pattern"].get("stage_raw", [])]
        lines.append(_table(["阶段", "N", "5日收益%", "5日超额%", "5日胜率", "10日收益%", "10日超额%", "10日胜率", "20日超额%", "20日胜率"], trs))
        lines += ["", "**原始 breakout：首次平台突破 vs 非首次被限流**", ""]
        trs = [[x["group"], str(x["n"]), _fmt_num(x.get("fwd_5")), _fmt_num(x.get("exc_5")), _fmt_num(x.get("win_5"), 1, "%"), _fmt_num(x.get("fwd_10")), _fmt_num(x.get("exc_10")), _fmt_num(x.get("win_10"), 1, "%")] for x in diag["pattern"].get("breakout_first_vs_blocked", [])]
        lines.append(_table(["子状态", "N", "5日收益%", "5日超额%", "5日胜率", "10日收益%", "10日超额%", "10日胜率"], trs))
        lines += ["", "完整诊断表（含 RS 原始 Rank IC、V2.2 阶段切片）见 `data/exports/backtest/v23_diag.md`。", ""]

    lines += ["## 4. 结论与合入建议", "", f"- 口径说明：本轮组合对比每 {meta.get('every', '—')} 个交易日采样评估日，共 {meta.get('eval_days', '—')} / {meta.get('trading_days', '—')} 个评估日（800 只股票），执行引擎仍按完整日历计算持有/退出；属于稀疏评估日大样本研究，不是逐日全量回测。", ""]
    v23s = variants.get("V23_STRICT") or {}; v23c = variants.get("V23_CAL") or {}
    v21c = variants.get("V21_CAL") or {}; v22c = variants.get("V22_CAL") or {}
    def _m(v): return v.get("metrics") or {}
    def _ret(v): return _num(_m(v).get("total_return_pct")) or 0.0
    def _pf(v): return _num(_m(v).get("profit_factor")) or 0.0
    strict_trades = int(_m(v23s).get("trades_closed") or len(v23s.get("trades") or []) or 0)
    lines.append(f"- V2.3（CAL）总收益 {_fmt_num(_ret(v23c))}%、盈亏比 {_fmt_num(_m(v23c).get('payoff_ratio'))}、胜率 {_fmt_num(_m(v23c).get('win_rate_pct'))}%，对比 V2.1（CAL）总收益 {_fmt_num(_ret(v21c))}%、V2.2（CAL）总收益 {_fmt_num(_ret(v22c))}%。")
    lines.append(f"- V2.3（LIVE_STRICT）候选信号 {v23s.get('signal_count', 0)} 个、可执行 {v23s.get('actionable_signals', 0)} 个、平仓交易 {strict_trades} 笔，总收益 {_fmt_num(_ret(v23s))}%、最大回撤 {_fmt_num(_m(v23s).get('max_drawdown_pct'))}%。")
    better_cal = _ret(v23c) >= max(_ret(v21c), _ret(v22c)) and _pf(v23c) > 1.0
    if strict_trades >= 10 and _ret(v23s) > 0 and better_cal:
        lines.append("- **建议：不直接覆盖默认 config.yaml；将 V2.3 作为独立 profile 做小仓位影子/灰度验证**（LIVE_STRICT 已产生足够交易且样本内为正、CAL 口径风险调整后优于两代基线）。合入实盘前还必须完成滚动样本外验证、并修正 TradePlanner 止损依据文案/阈值配置。")
    elif better_cal and strict_trades > 0:
        lines.append("- **建议：暂不合入实盘 config.yaml**；V2.3 在研究校准口径相对占优且 LIVE_STRICT 已出现信号，但严格口径交易样本过少/收益不稳定，需先影子跟踪与滚动样本外验证。")
    else:
        lines.append(f"- **建议：暂不合入实盘 config.yaml**；V2.3 虽把 LIVE_STRICT 候选提升到 {v23s.get('signal_count', 0)} 个、平仓 {strict_trades} 笔，但胜率仅 {_fmt_num(_m(v23s).get('win_rate_pct'))}%、总收益 {_fmt_num(_ret(v23s))}%，CAL 收益也未优于两代基线；属于“放开了信号、但没有跑出正期望”，需要重新校准目标/止损、胜率假设或叠加更严格的大盘/情绪过滤后再验证。")
    lines.append("- 风险提示：单一样本内回测（含 v2.2 目标/止损口径改动）存在过拟合与未来函数外推风险；V2.3 把止盈目标从“最近真实阻力”改为波动量度目标，实质改变了目标定义，必须用滚动样本外与实盘纸面跟踪确认，不可只看 rr/EV 门槛通过率。")
    return "\n".join(lines) + "\n"


def run_compare(workers: int = 3, hold: int = 20, step: int = 16) -> dict[str, Any]:
    jobs = list(VARIANTS)
    results: list[dict[str, Any]] = []
    if workers <= 1:
        for job in jobs:
            results.append(_run_one(job, hold, step))
    else:
        with ProcessPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futs = {pool.submit(_run_one, job, hold, step): job for job in jobs}
            for fut in as_completed(futs):
                job = futs[fut]
                try:
                    r = fut.result()
                except Exception:  # noqa: BLE001
                    traceback.print_exc(); r = {"name": job["name"], "error": traceback.format_exc()}
                results.append(r)
                print(f"[main] finished {job['name']} error={'error' in r}", flush=True)
    order = {v["name"]: i for i, v in enumerate(VARIANTS)}
    results.sort(key=lambda r: order.get(r["name"], 99))
    meta: dict[str, Any] = {}
    for r in results:
        u = r.get("universe")
        if u:
            meta = {"stocks": u["stocks"], "trading_days": u["trading_days"], "start": u["start"], "end": u["end"],
                    "eval_days": r.get("eval_days"), "every": r.get("every")}
            break
    payload = {"created_at": datetime.now().isoformat(timespec="seconds"), "meta": meta, "variants": results,
               "v23_params": copy.deepcopy(V23_PARAMS), "cal_thresholds": CAL_THRESHOLDS}
    # 精简 JSON：保留交易与曲线摘要，移除每条信号的过大明细（signal_log 若有）
    for r in payload["variants"]:
        r.pop("signal_log", None)
    (OUT / "v23_compare.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    diag = None
    dp = OUT / "v23_diag.json"
    if dp.exists():
        try:
            diag = json.loads(dp.read_text(encoding="utf-8"))
            for _v in (diag.get("risk") or {}).values():
                if isinstance(_v, dict) and "median" in _v and "p50" not in _v:
                    _v["p50"] = _v["median"]
            _atr = (diag.get("risk") or {}).get("atr_pct") or {}
            if _atr.get("n"):
                _stat_keys = ("mean", "median", "p10", "p25", "p75", "p90")
                diag["risk"]["atr_stop_dist_pct"] = {**{k: v for k, v in _atr.items() if k not in _stat_keys},
                                                      **{k: round(float(_atr[k]) * 2.2, 3) for k in _stat_keys if k in _atr}}
                diag["risk"]["support_stop_dist_pct"] = {}
        except Exception:  # noqa: BLE001
            diag = None
    md = render_compare(payload, diag)
    (OUT / "v23_compare.md").write_text(md, encoding="utf-8")
    print(md, flush=True)
    return payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["diag", "compare", "all"], default="all")
    ap.add_argument("--sample-every", type=int, default=2)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--hold", type=int, default=20)
    ap.add_argument("--every", type=int, default=16)
    args = ap.parse_args()
    if args.mode in ("diag", "all"):
        run_diag(args.sample_every)
        gc.collect()
    if args.mode in ("compare", "all"):
        run_compare(args.workers, args.hold, args.every)


if __name__ == "__main__":
    main()
