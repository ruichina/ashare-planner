"""新一代选股 v2 的市场环境、主线板块与个股相对强度上下文。

数据来源（稳定优先）：
    - 指数趋势：腾讯指数实时行情（qt.gtimg.cn/q=sh000001,sz399001,sh000300,...）+ 上证指数日K均线；
    - 全市场广度：新浪全市场快照（涨跌家数、涨跌停近似统计、成交额合计）；
    - 行业主线：腾讯行业排行榜接口 proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank?board_type=hy
      返回 31 个申万一级行业：当日/5日/20日/60日涨幅、主力净流入（zljlr，万元）、涨跌家数（zgb "上涨/总数"）、领涨股；
    - 个股所属行业与行业内相对强度：用本地行业成分股缓存（新浪 49 个行业成分 + 名称关键词映射到申万一级行业），
      结合候选池自身的技术/相对表现做行业内排名近似；数据缺失时显式标记 missing，不伪装成通过。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

_ROOT = Path(__file__).resolve().parents[3]


def _limit_pct(code: str, name: str) -> float:
    """按板块/ST 返回涨停幅度（%）：主板 10、创业/科创 20、北交所 30、ST 5。"""
    if "ST" in str(name or "").upper():
        return 5.0
    c = str(code or "").zfill(6)
    if c.startswith(("300", "301", "688", "689")):
        return 20.0
    if c.startswith(("4", "8", "92")):
        return 30.0
    return 10.0

# 新浪行业名称 -> 申万一级行业（腾讯行业榜 31 个行业）关键词映射（粗粒度，仅用于成分归属近似）
SINA_TO_SW = {
    "银行": "银行", "金融行业": "非银金融", "保险": "非银金融", "证券": "非银金融",
    "酿酒行业": "食品饮料", "食品行业": "食品饮料", "饮料": "食品饮料",
    "家电行业": "家用电器", "电器行业": "家用电器",
    "生物制药": "医药生物", "医疗器械": "医药生物", "中药": "医药生物", "化学制药": "医药生物",
    "酒店旅游": "社会服务", "商业百货": "商贸零售", "物资外贸": "商贸零售",
    "电子信息": "电子", "电子器件": "电子", "半导体": "电子",
    "机械行业": "机械设备", "仪器仪表": "机械设备", "飞机制造": "国防军工", "船舶制造": "国防军工",
    "汽车制造": "汽车", "摩托车": "汽车", "汽车零部件": "汽车",
    "房地产": "房地产", "建筑建材": "建筑材料", "水泥": "建筑材料", "玻璃行业": "建筑材料",
    "化工行业": "基础化工", "化纤行业": "基础化工", "塑料制品": "基础化工", "农药化肥": "基础化工", "化学制品": "基础化工",
    "有色金属": "有色金属", "钢铁行业": "钢铁", "煤炭": "煤炭", "石油行业": "石油石化",
    "电力行业": "公用事业", "供水供气": "公用事业", "环保行业": "环保",
    "交通运输": "交通运输", "公路桥梁": "交通运输",
    "造纸行业": "轻工制造", "印刷包装": "轻工制造", "家具行业": "轻工制造",
    "纺织服装": "纺织服饰", "服装鞋类": "纺织服饰", "纺织机械": "机械设备",
    "传媒娱乐": "传媒", "综合行业": "综合", "其它行业": "综合", "开发区": "房地产",
    "农林牧渔": "农林牧渔", "电器机械": "电力设备", "发电设备": "电力设备", "电力设备": "电力设备",
    "计算机": "计算机", "软件开发": "计算机", "IT服务": "计算机", "通信设备": "通信", "通信服务": "通信",
    "美容护理": "美容护理", "社会服务": "社会服务", "商贸零售": "商贸零售", "国防军工": "国防军工",
    "轻工制造": "轻工制造", "公用事业": "公用事业", "交通运输": "交通运输", "基础化工": "基础化工",
    "建筑材料": "建筑材料", "建筑装饰": "建筑装饰", "机械设备": "机械设备", "电力设备": "电力设备",
    "电子": "电子", "医药生物": "医药生物", "食品饮料": "食品饮料", "家用电器": "家用电器",
}


def map_sina_sector_to_sw(sina_name: str) -> str | None:
    """把新浪行业名称映射为申万一级行业名称；无法映射返回 None。"""
    name = str(sina_name or "").strip()
    if not name:
        return None
    if name in SINA_TO_SW:
        return SINA_TO_SW[name]
    # 子串包含匹配（如“白酒”“储能设备”等 F10 名称）
    for key, sw in SINA_TO_SW.items():
        if key in name or name in key:
            return sw
    return None


class MarketContext:
    """一次选股运行共享的上下文：市场环境评分、行业主线榜、个股相对强度。"""

    def __init__(self, config: dict[str, Any], fetcher: Any = None, *, logger: Any = None, use_cache: bool = True):
        self.config = config
        self.fetcher = fetcher
        self.logger = logger
        self.use_cache = use_cache
        strat = config.get("screener", {}).get("strategies", {}).get("mainline_leader_v2", {})
        self.cfg = strat
        self.mcfg = strat.get("market", {}) or {}
        self.scfg = strat.get("sector", {}) or {}
        self.rcfg = strat.get("relative_strength", {}) or {}
        self.market: dict[str, Any] = {}
        self.industries: list[dict[str, Any]] = []
        self.industry_by_name: dict[str, dict[str, Any]] = {}
        self.market_returns: dict[str, float] = {}
        self.notes: list[str] = []

    # ---------- 量能 / 炸板率 / 情绪熔断 ----------
    def _turnover_history_path(self) -> Path:
        cache_dir = Path((self.config.get("paths", {}) or {}).get("cache_dir") or "data/cache")
        if not cache_dir.is_absolute():
            cache_dir = _ROOT / cache_dir
        return cache_dir / "market_turnover_history.json"

    def _volume_ratio_5d(self, today_amount: float, history: list[float] | None = None, record: bool = True) -> tuple[float | None, list[float]]:
        """全市场总成交额 / 过去 5 日平均成交额。历史来自本地滚动文件；缺失则返回 None（不伪造）。"""
        if today_amount <= 0:
            return None, []
        if history is None:
            try:
                raw = json.loads(self._turnover_history_path().read_text(encoding="utf-8"))
                history = [float(x.get("amount") if isinstance(x, dict) else x) for x in raw if (x.get("amount") if isinstance(x, dict) else x)]
            except Exception:  # noqa: BLE001
                history = []
        prev = [float(x) for x in history if float(x) > 0][-5:]
        ratio = round(today_amount / (sum(prev) / len(prev)), 3) if len(prev) >= 1 else None
        # 仅在真实运行时记录（pytest 下不写文件，避免测试污染本地缓存）
        if record and not __import__("os").environ.get("PYTEST_CURRENT_TEST"):
            try:
                path = self._turnover_history_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                rows = []
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    rows = [r for r in raw if isinstance(r, dict)]
                except Exception:  # noqa: BLE001
                    rows = []
                today = datetime.now().strftime("%Y-%m-%d")
                rows = [r for r in rows if r.get("date") != today]
                rows.append({"date": today, "amount": round(float(today_amount), 2)})
                path.write_text(json.dumps(rows[-30:], ensure_ascii=False), encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
        return ratio, prev

    @staticmethod
    def _broken_board_rate(df: pd.DataFrame) -> tuple[float | None, dict[str, int]]:
        """短线炸板率 = (最高触及涨停但收盘未封板) / (所有触及涨停的股票)。

        优先用快照的 high + limit_up（或 prev_close 推算涨停价）；快照缺少 high 字段时返回 None。
        """
        if df is None or df.empty or "high" not in df.columns:
            return None, {"touched": 0, "broken": 0, "sealed": 0}
        high = pd.to_numeric(df["high"], errors="coerce")
        close = pd.to_numeric(df.get("price"), errors="coerce")
        codes = df["code"].astype(str).str.zfill(6)
        names = df.get("name", pd.Series([""] * len(df), index=df.index)).astype(str)
        if "limit_up" in df.columns and pd.to_numeric(df["limit_up"], errors="coerce").notna().any():
            limit_price = pd.to_numeric(df["limit_up"], errors="coerce")
        elif "prev_close" in df.columns:
            prev = pd.to_numeric(df["prev_close"], errors="coerce")
            pct = pd.Series([_limit_pct(c, n) for c, n in zip(codes, names)], index=df.index)
            limit_price = (prev * (1.0 + pct / 100.0)).round(2)
        else:
            return None, {"touched": 0, "broken": 0, "sealed": 0}
        valid = high.notna() & close.notna() & limit_price.notna() & (limit_price > 0)
        touched = valid & (high >= limit_price * 0.999)
        sealed = touched & (close >= limit_price * 0.999)
        broken = touched & ~sealed
        touched_n = int(touched.sum())
        if touched_n <= 0:
            return 0.0, {"touched": 0, "broken": 0, "sealed": 0}
        broken_n = int(broken.sum())
        return round(broken_n / touched_n, 4), {"touched": touched_n, "broken": broken_n, "sealed": int(sealed.sum())}

    # ---------- 市场环境 ----------
    def load_market(self, snapshot: pd.DataFrame | None = None, *, turnover_history: list[float] | None = None,
                    record_history: bool = True) -> dict[str, Any]:
        """计算市场环境：指数状态（相对MA20/MA60、当日涨跌）+ 全市场广度（涨跌家数/涨跌停/成交额）
        + 量能过滤（全市场成交额 / 过去5日均额）+ 短线炸板率 + 情绪熔断（force_dip_only）。"""
        if self.market:
            return self.market
        result: dict[str, Any] = {"quality": "ok", "issues": []}
        # 1) 指数趋势（腾讯实时行情，多指数一致性）
        indices: list[dict[str, Any]] = []
        try:
            codes = [self.mcfg.get("benchmark_code", "sh000001")] + list(self.mcfg.get("peer_indices", []))
            df = self.fetcher.fetch_index_realtime(codes) if hasattr(self.fetcher, "fetch_index_realtime") else None
            if df is not None and not df.empty:
                for row in df.to_dict("records"):
                    px = float(row.get("price") or 0)
                    chg = float(row.get("change_pct") or 0)
                    # 指数均线：用日K的 MA20/MA60 状态（若可得）
                    bars = None
                    try:
                        bars = self.fetcher.fetch_index_daily_bars(row["symbol"], 80, use_cache=self.use_cache)
                    except Exception:  # noqa: BLE001
                        bars = None
                    above_ma20 = None
                    above_ma60 = None
                    if bars is not None and len(bars) >= 20:
                        c = pd.to_numeric(bars["close"], errors="coerce")
                        ma20 = float(c.rolling(20).mean().iloc[-1])
                        above_ma20 = px >= ma20 if ma20 > 0 else None
                        if len(c) >= 60:
                            ma60 = float(c.rolling(60).mean().iloc[-1])
                            above_ma60 = px >= ma60 if ma60 > 0 else None
                    indices.append({"symbol": row["symbol"], "name": row.get("name", ""), "price": px, "change_pct": chg,
                                    "above_ma20": above_ma20, "above_ma60": above_ma60})
            else:
                result["issues"].append("指数实时行情不可用")
        except Exception as exc:  # noqa: BLE001
            result["issues"].append(f"指数行情获取失败: {exc}")
        result["indices"] = indices
        # 2) 全市场广度（来自快照）
        up = down = flat = limit_up = limit_down = 0
        total_amount = 0.0
        if snapshot is not None and not snapshot.empty:
            df = snapshot
            chg = pd.to_numeric(df.get("change_pct"), errors="coerce") if "change_pct" in df.columns else pd.Series(dtype=float)
            up = int((chg > 0).sum()); down = int((chg < 0).sum()); flat = int((chg == 0).sum())
            # 涨停/跌停：按板块分别判定（主板 10%、创业/科创 20%、北交所 30%、ST 5%），阈值留 0.2% 容差
            codes = df["code"].astype(str).str.zfill(6)
            names = df.get("name", pd.Series([""] * len(df), index=df.index)).astype(str)
            lim_pct = pd.Series([_limit_pct(c, n) for c, n in zip(codes, names)], index=df.index)
            limit_up = int((chg >= lim_pct - 0.2).sum())
            limit_down = int((chg <= -(lim_pct - 0.2)).sum())
            if "amount" in df.columns:
                total_amount = float(pd.to_numeric(df["amount"], errors="coerce").fillna(0).sum())
        total = max(1, up + down + flat)
        broken_rate, broken_stats = self._broken_board_rate(snapshot if snapshot is not None else pd.DataFrame())
        volume_ratio_5d, turnover_prev = self._volume_ratio_5d(total_amount, history=turnover_history, record=record_history)
        result["breadth"] = {"up": up, "down": down, "flat": flat, "up_ratio": round(up / total, 4),
                             "advance_decline_ratio": round(up / max(1, down), 3), "limit_up": limit_up, "limit_down": limit_down,
                             "total_amount_yi": round(total_amount / 1e8, 1), "total_stocks": total,
                             "volume_ratio_5d": volume_ratio_5d, "turnover_prev5": [round(x / 1e8, 1) for x in turnover_prev],
                             "broken_board_rate": broken_rate, **broken_stats}
        # 3) 指数趋势一致性
        valid = [x for x in indices if x.get("above_ma20") is not None]
        above_cnt = sum(1 for x in valid if x["above_ma20"])
        result["trend_consistency"] = round(above_cnt / len(valid), 3) if valid else None
        result["benchmark"] = indices[0] if indices else None
        # 4) 市场是否允许做多 + 评分（0-100）
        issues = result["issues"]
        breadth = result["breadth"]
        m_min_up = float(self.mcfg.get("min_up_ratio", 0.35))
        m_min_ad = float(self.mcfg.get("min_advance_decline_ratio", 0.7))
        m_max_ld = int(self.mcfg.get("limit_down_max", 60))
        m_min_lu = int(self.mcfg.get("limit_up_min", 15))
        bm = result["benchmark"]
        bm_ok = bool(bm and (bm.get("above_ma20") is not False) and bm.get("change_pct", 0) > -1.5)
        allow = True
        reasons: list[str] = []
        if not bm or bm.get("above_ma20") is None:
            allow = False; reasons.append("基准指数均线状态缺失")
        elif bm.get("above_ma20") is False:
            allow = False; reasons.append(f"{bm['name']}跌破MA20")
        if breadth["up_ratio"] < m_min_up:
            allow = False; reasons.append(f"上涨家数占比 {breadth['up_ratio']:.0%} 低于 {m_min_up:.0%}")
        if breadth["advance_decline_ratio"] < m_min_ad:
            allow = False; reasons.append(f"涨跌比 {breadth['advance_decline_ratio']:.2f} 低于 {m_min_ad}")
        if breadth["limit_down"] > m_max_ld or (breadth["limit_down"] / total) > float(self.mcfg.get("max_limit_down_ratio", 0.01)):
            allow = False; reasons.append(f"跌停家数 {breadth['limit_down']} 偏多")
        if breadth["limit_up"] < m_min_lu:
            allow = False; reasons.append(f"涨停家数 {breadth['limit_up']} 低于情绪下限 {m_min_lu}")
        # 评分（0-100）：基准趋势、广度、情绪、一致性
        score = 0.0
        if bm:
            score += 25.0 if bm.get("above_ma20") else 0.0
            score += 15.0 if bm.get("above_ma60") else (7.5 if bm.get("above_ma60") is None else 0.0)
            score += 10.0 * max(0.0, min(1.0, (bm.get("change_pct", 0.0) + 1.5) / 3.0))
        score += 20.0 * max(0.0, min(1.0, breadth["up_ratio"] / 0.7))
        score += 15.0 * max(0.0, min(1.0, breadth["limit_up"] / 60.0))
        score += 10.0 * max(0.0, 1.0 - breadth["limit_down"] / 80.0)
        if result.get("trend_consistency") is not None:
            score += 5.0 * result["trend_consistency"]
        result["score"] = round(min(100.0, score), 1) if indices else 0.0
        if not indices:
            result["quality"] = "missing"
        result["allow_long"] = bool(allow)
        result["block_reasons"] = reasons
        regime = "bull" if (allow and score >= 70) else ("range" if allow else "weak")
        # ---------- 量能过滤 / 炸板率 / 情绪熔断（V2.2） ----------
        mcfg = self.mcfg or {}
        min_vol_ratio = float(mcfg.get("min_volume_ratio_5d", 0.90))
        max_broken = float(mcfg.get("max_broken_board_rate", 0.35))
        dip_reasons: list[str] = []
        # 1) 缩量市场：全市场成交额 / 过去 5 日均额 < 0.90 → 强制降级市场状态，禁止 breakout 追高
        shrunk = volume_ratio_5d is not None and volume_ratio_5d < min_vol_ratio
        if shrunk:
            if regime == "bull":
                regime = "range"
            dip_reasons.append(f"量能过滤：全市场成交额为近 5 日均额的 {volume_ratio_5d:.2f} 倍（< {min_vol_ratio:g}），缩量市场，禁止突破追高")
        # 2) 短线炸板率 > 0.35 → 情绪退潮 / 炸板潮，强制低吸
        if broken_rate is not None and broken_rate > max_broken:
            dip_reasons.append(f"情绪退潮：炸板率 {broken_rate:.0%}（> {max_broken:.0%}），强制所有买入计划转为低吸模式")
        # 3) 大盘处于震荡偏弱状态（允许做多但市场分偏低 / 上涨占比偏低）
        if allow and (score < float(mcfg.get("dip_only_score_below", 60.0)) or breadth["up_ratio"] < float(mcfg.get("dip_only_up_ratio_below", 0.45))):
            dip_reasons.append(f"大盘震荡偏弱（市场分 {score:.1f}，上涨占比 {breadth['up_ratio']:.0%}），禁止突破追高，只做回踩低吸")
        result["allow_long"] = bool(allow)
        result["block_reasons"] = reasons
        result["regime"] = regime
        result["volume_ratio_5d"] = volume_ratio_5d
        result["broken_board_rate"] = broken_rate
        result["broken_board_stats"] = broken_stats
        result["force_dip_only"] = bool(dip_reasons)
        result["dip_only_reasons"] = dip_reasons
        extra = ""
        if volume_ratio_5d is not None:
            extra += f"，量能比(5日) {volume_ratio_5d:.2f}"
        if broken_rate is not None:
            extra += f"，炸板率 {broken_rate:.0%}"
        if dip_reasons:
            extra += "；" + "；".join(dip_reasons)
        result["summary"] = (f"指数：{bm['name'] if bm else '缺失'} {bm.get('change_pct', 0):+.2f}% 站上MA20={bm.get('above_ma20')}；"
                             f"全市场涨/跌 {breadth['up']}/{breadth['down']}（上涨占比 {breadth['up_ratio']:.0%}），涨停 {breadth['limit_up']}、跌停 {breadth['limit_down']}{extra}") if bm else "指数数据缺失"
        self.market = result
        return result

    # ---------- 行业主线 ----------
    def _sector_heat_path(self) -> Path:
        cache_dir = Path((self.config.get("paths", {}) or {}).get("cache_dir") or "data/cache")
        if not cache_dir.is_absolute():
            cache_dir = _ROOT / cache_dir
        return cache_dir / "sector_heat_history.json"

    def _load_heat_history(self) -> list[dict[str, Any]]:
        try:
            raw = json.loads(self._sector_heat_path().read_text(encoding="utf-8"))
            return [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
        except Exception:  # noqa: BLE001
            return []

    def _save_heat_snapshot(self, rows: list[dict[str, Any]]) -> None:
        if __import__("os").environ.get("PYTEST_CURRENT_TEST"):
            return
        try:
            path = self._sector_heat_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            history = self._load_heat_history()
            today = datetime.now().strftime("%Y-%m-%d")
            history = [h for h in history if h.get("date") != today]
            history.append({
                "date": today,
                "industries": {str(r.get("name")): {"turnover": float(r.get("turnover") or 0.0), "zdf": float(r.get("zdf") or 0.0)} for r in rows},
            })
            path.write_text(json.dumps(history[-10:], ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    def load_industries(self) -> list[dict[str, Any]]:
        if self.industries:
            return self.industries
        rows: list[dict[str, Any]] = []
        try:
            if hasattr(self.fetcher, "fetch_tencent_industry_rank"):
                rows = self.fetcher.fetch_tencent_industry_rank(count=40) or []
        except Exception as exc:  # noqa: BLE001
            self.notes.append(f"腾讯行业榜获取失败: {exc}")
            rows = []
        # 基准收益（沪深300 的 5/20/60 日涨幅，用于相对强度）；用指数日K计算
        self.market_returns = self._index_returns("sh000300")
        history = self._load_heat_history()
        prev_days = [h for h in history if h.get("date") != datetime.now().strftime("%Y-%m-%d")][-5:]
        total_turnover = sum(float(r.get("turnover") or 0.0) for r in rows) or 0.0
        for r in rows:
            r["rs_5d"] = round(float(r.get("zdf_d5") or 0.0) - self.market_returns.get("ret5", 0.0), 2)
            r["rs_20d"] = round(float(r.get("zdf_d20") or 0.0) - self.market_returns.get("ret20", 0.0), 2)
            r["rs_60d"] = round(float(r.get("zdf_d60") or 0.0) - self.market_returns.get("ret60", 0.0), 2)
            # 资金持续性：主力净流入为正，且 5 日主力净流入也为正（仅作评分加分项，不再作为硬门槛）
            r["main_net_inflow"] = float(r.get("zljlr") or 0.0)   # 单位：万元
            r["main_net_inflow_5d"] = float(r.get("zljlr_d5") or 0.0)
            r["fund_positive_days"] = int(bool(r["main_net_inflow"] > 0)) + int(bool(r["main_net_inflow_5d"] > 0))
            # 内部广度
            zgb = str(r.get("zgb") or "")
            up_n, total_n = self._parse_zgb(zgb)
            r["up_count"], r["stock_count"] = up_n, total_n
            r["up_ratio"] = round(up_n / total_n, 4) if total_n > 0 else None
            # 板块成交额占比与 5 日均值的变化率（资金虹吸斜率）：today_share / ma5_share
            today_share = (float(r.get("turnover") or 0.0) / total_turnover) if total_turnover > 0 else None
            r["turnover_share"] = round(today_share, 6) if today_share is not None else None
            prev_shares = []
            for h in prev_days:
                inds = h.get("industries") or {}
                tot = sum(float(v.get("turnover") or 0.0) for v in inds.values() if isinstance(v, dict))
                item = inds.get(str(r.get("name")))
                if tot > 0 and isinstance(item, dict) and float(item.get("turnover") or 0.0) > 0:
                    prev_shares.append(float(item["turnover"]) / tot)
            if today_share is not None and prev_shares:
                ma5 = sum(prev_shares[-5:]) / len(prev_shares[-5:])
                r["amount_share_ma5"] = round(ma5, 6)
                r["amount_share_slope"] = round(today_share / ma5, 3) if ma5 > 0 else None
            else:
                r["amount_share_ma5"] = None
                r["amount_share_slope"] = None
        # 行业强度评分（0-100）：当日涨幅(10%)、5日相对强度(20%)、20日相对强度(25%)、广度(20%)、资金(25%)
        # V2.2：资金只作加分项（不再硬门槛）；新增“成交额虹吸斜率”资金刚流入加分（权重 10%，从资金项中分出）
        for r in rows:
            s_today = max(0.0, min(1.0, (float(r.get("zdf") or 0.0) + 1.0) / 3.0))
            s_rs5 = max(0.0, min(1.0, (float(r.get("rs_5d") or 0.0) + 3.0) / 6.0))
            s_rs20 = max(0.0, min(1.0, (float(r.get("rs_20d") or 0.0) + 5.0) / 12.0))
            s_up = float(r.get("up_ratio") or 0.0)
            s_fund = 0.5 * (1.0 if r["main_net_inflow"] > 0 else 0.0) + 0.5 * (1.0 if r["main_net_inflow_5d"] > 0 else 0.0)
            slope = r.get("amount_share_slope")
            # 斜率在 1.0~1.5 区间给满分（资金刚启动流入），>1.5 视为已过热（扣分），<1.0 逐步减分
            if slope is None:
                # 无历史成交额占比可比（首次运行/缓存缺失）：不惩罚，资金项维持原 25% 权重
                r["strength_score"] = round(100.0 * (0.10 * s_today + 0.20 * s_rs5 + 0.25 * s_rs20 + 0.20 * s_up + 0.25 * s_fund), 2)
                continue
            if slope <= 1.0:
                s_share = max(0.0, (slope - 0.8) / 0.2)
            elif slope <= 1.5:
                s_share = 1.0
            else:
                s_share = max(0.0, 1.0 - (slope - 1.5) / 1.5)
            r["strength_score"] = round(100.0 * (0.10 * s_today + 0.20 * s_rs5 + 0.25 * s_rs20 + 0.20 * s_up + 0.15 * s_fund + 0.10 * s_share), 2)
        rows.sort(key=lambda x: -float(x.get("strength_score") or 0.0))
        for i, r in enumerate(rows, start=1):
            r["strength_rank"] = i
        # 高潮板块次日冷却：板块内上涨家数占比 > 0.85 且连续 2 日位居涨幅榜前 3 → overheated=True
        top3_today = {str(r.get("name")) for r in sorted(rows, key=lambda x: -float(x.get("zdf") or 0.0))[:3]}
        prev_top3_sets = []
        for h in prev_days[-2:]:
            inds = h.get("industries") or {}
            ranked = sorted(((str(k), float((v or {}).get("zdf") or 0.0)) for k, v in inds.items() if isinstance(v, dict)), key=lambda x: -x[1])
            prev_top3_sets.append({k for k, _ in ranked[:3]})
        for r in rows:
            up_ratio = float(r.get("up_ratio") or 0.0)
            consecutive = 1 if str(r.get("name")) in top3_today else 0
            for ps in reversed(prev_top3_sets):
                if str(r.get("name")) in ps:
                    consecutive += 1
                else:
                    break
            r["top_gain_streak"] = consecutive
            r["overheated"] = bool(up_ratio > 0.85 and consecutive >= 2)
        self._save_heat_snapshot(rows)
        self.industries = rows
        self.industry_by_name = {str(r.get("name")): r for r in rows}
        return rows

    @staticmethod
    def _parse_zgb(zgb: str) -> tuple[int, int]:
        try:
            a, b = str(zgb).replace("／", "/").split("/")
            return int(float(a)), int(float(b))
        except Exception:  # noqa: BLE001
            return 0, 0

    def _index_returns(self, symbol: str) -> dict[str, float]:
        try:
            bars = self.fetcher.fetch_index_daily_bars(symbol, 90, use_cache=self.use_cache)
            c = pd.to_numeric(bars["close"], errors="coerce").dropna()
            if len(c) < 65:
                return {}
            last = float(c.iloc[-1])
            return {"ret5": (last / float(c.iloc[-6]) - 1) * 100, "ret20": (last / float(c.iloc[-21]) - 1) * 100,
                    "ret60": (last / float(c.iloc[-61]) - 1) * 100}
        except Exception:  # noqa: BLE001
            return {}

    def sector_status(self, sw_name: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        """判断某申万一级行业是否属于“主线板块”（多条件综合），返回状态与评分（0-100）。cfg 可覆盖默认板块规则（观察名单用）。"""
        cfg = cfg or self.scfg
        ind = self.industry_by_name.get(sw_name)
        if not ind:
            return {"name": sw_name or "", "quality": "missing", "is_mainline": False, "score": 0.0,
                    "reasons": [f"行业榜中未找到行业 {sw_name or '(空)'}"], "rank": None, "raw": None}
        reasons: list[str] = []
        ok = True
        if float(ind.get("zdf") or 0.0) < float(cfg.get("min_today_change_pct", 0.0)):
            ok = False; reasons.append(f"当日涨幅 {float(ind.get('zdf') or 0):+.2f}% 低于阈值")
        if float(ind.get("zdf_d5") or 0.0) < float(cfg.get("min_5d_change_pct", -1.0)):
            ok = False; reasons.append(f"5日涨幅 {float(ind.get('zdf_d5') or 0):+.2f}% 偏弱")
        if float(ind.get("rs_20d") or 0.0) < float(cfg.get("min_20d_relative_strength_pct", 0.0)):
            ok = False; reasons.append(f"20日相对沪深300 {float(ind.get('rs_20d') or 0):+.2f}% 未跑赢")
        if ind.get("up_ratio") is not None and float(ind["up_ratio"]) < float(cfg.get("min_up_ratio", 0.45)):
            ok = False; reasons.append(f"板块内上涨占比 {float(ind['up_ratio']):.0%} 低于广度要求")
        top_n = int(cfg.get("top_n", 8))
        if int(ind.get("strength_rank") or 999) > top_n:
            ok = False; reasons.append(f"综合强度排名第 {ind.get('strength_rank')} 未进入前 {top_n}")
        # V2.2 去滞后：取消“主力资金持续净流入”硬门槛（只在 strength_score 里作为加分项，避免在主力拉升末端接盘）
        if ok:
            fund_note = f"主力净流入 {float(ind.get('main_net_inflow') or 0):,.0f} 万元"
            if int(ind.get("fund_positive_days") or 0) >= 2:
                fund_note += "（当日与5日均净流入，加分项）"
            reasons.append(f"主线板块：{sw_name} 强度第 {ind['strength_rank']} 名，当日 {float(ind.get('zdf') or 0):+.2f}%，20日相对强度 {float(ind.get('rs_20d') or 0):+.2f}%，"
                           f"上涨占比 {float(ind.get('up_ratio') or 0):.0%}，{fund_note}")
        return {"name": sw_name, "quality": "ok", "is_mainline": bool(ok), "score": float(ind.get("strength_score") or 0.0),
                "reasons": reasons, "rank": ind.get("strength_rank"), "raw": ind,
                "overheated": bool(ind.get("overheated")), "amount_share_slope": ind.get("amount_share_slope"),
                "fund_positive_days": ind.get("fund_positive_days")}
