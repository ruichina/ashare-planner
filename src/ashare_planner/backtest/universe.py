"""回测股票池构建：全市场清单 + 申万行业映射 + 退市股（消除幸存者偏差）。

数据来源与可靠性：
    - 全市场清单/行业/上市日/市值：东财 push2 clist（分页，实测 5569 只 A 股，含申万二级行业名）；
    - 行业到申万一级的映射：不手写字典，而是用已缓存的“新浪行业成分股 → 申万一级”映射做
      多数投票学习（同一东财行业下的股票，其新浪行业映射结果取众数），未覆盖的行业再用关键词兜底；
    - 退市名单：上交所 COMPANY_STATUS=3 与深交所 1793_ssgs tab2（终止上市），用于把退市股纳入回测面板，
      避免“只统计活到今天的股票”造成的前视偏差；
    - 若东财清单不可用，降级为本地快照 + 新浪行业映射（覆盖度更低，会在结果里显式标注）。

诚实边界：免费源无法还原“某日某股是否 ST/停牌”的历史状态，也无法还原历史时点的成分股名单；
本模块只消除“退市股整体缺失”这一最严重的幸存者偏差，其余偏差仍写在报告里。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Iterable

import pandas as pd

from ashare_planner.screener.market_context import map_sina_sector_to_sw

LOGGER = logging.getLogger("ashare_planner.backtest.universe")

EM_CLIST_URL = ("https://push2.eastmoney.com/api/qt/clist/get?pn={pn}&pz={pz}&po=1&np=1&fltt=2&invt=2"
                "&fid=f12&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
                "&fields=f12,f13,f14,f100,f26,f20,f21,f2")
SSE_DELIST_URL = ("https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L"
                  "&isPagination=true&pageHelp.pageSize=100&pageHelp.pageNo={pn}&pageHelp.beginPage={pn}"
                  "&pageHelp.cacheSize=1&pageHelp.endPage={pn}&COMPANY_STATUS=3")
SZSE_DELIST_URL = ("https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1793_ssgs"
                   "&TABKEY=tab2&PAGENO={pn}&random=0.5")

# 东财二级行业名里出现这些关键词时，兜底归入对应申万一级（仅在众数投票无法覆盖时使用）
_INDUSTRY_KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("银行",), "银行"),
    (("证券", "保险", "多元金融", "信托"), "非银金融"),
    (("半导体", "电子", "元件", "光学", "消费电子", "面板", "PCB"), "电子"),
    (("白酒", "食品", "饮料", "啤酒", "乳品", "调味", "零食"), "食品饮料"),
    (("化学制药", "中药", "生物制品", "医疗", "医药", "疫苗"), "医药生物"),
    (("家电", "白色家电", "厨卫", "小家电"), "家用电器"),
    (("汽车", "乘用车", "商用车", "汽车零部件", "摩托车"), "汽车"),
    (("电池", "光伏", "风电", "电网", "电源", "电机", "电力设备"), "电力设备"),
    (("机械", "通用设备", "专用设备", "自动化", "工程机械", "仪器"), "机械设备"),
    (("钢铁", "特钢"), "钢铁"),
    (("有色", "金属", "稀土", "贵金属"), "有色金属"),
    (("煤", "焦"), "煤炭"),
    (("石油", "油服", "炼化"), "石油石化"),
    (("化工", "化学", "化纤", "塑料", "橡胶", "农化", "非金属材料"), "基础化工"),
    (("房地产", "地产", "园区", "物业"), "房地产"),
    (("建筑", "装修", "工程咨询", "基建"), "建筑装饰"),
    (("建材", "水泥", "玻璃", "玻纤"), "建筑材料"),
    (("交通", "航运", "港口", "航空", "机场", "物流", "铁路", "公路"), "交通运输"),
    (("电力", "燃气", "水务", "环保"), "公用事业"),
    (("纺织", "服装", "饰品"), "纺织服饰"),
    (("轻工", "造纸", "包装", "家居"), "轻工制造"),
    (("商贸", "零售", "百货", "超市", "贸易", "电商"), "商贸零售"),
    (("旅游", "酒店", "餐饮", "景区", "教育", "服务"), "社会服务"),
    (("传媒", "游戏", "广告", "影视", "出版"), "传媒"),
    (("军工", "航天", "航空装备", "船舶", "兵器"), "国防军工"),
    (("计算机", "软件", "IT服务", "通信", "互联网"), "计算机"),
    (("农业", "种植", "养殖", "饲料", "渔业", "农产品"), "农林牧渔"),
    (("综合",), "综合"),
]


def _http_get(url: str, *, timeout: float = 12.0, retries: int = 3, headers: dict[str, str] | None = None,
              session: Any = None) -> Any | None:
    """带重试的 GET（东财/交易所接口偶发断连；失败返回 None 由调用方降级）。"""
    import requests

    sess = session or requests.Session()
    sess.headers.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                          "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
    if headers:
        sess.headers.update(headers)
    for attempt in range(max(1, int(retries))):
        try:
            resp = sess.get(url, timeout=timeout)
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}")
            return resp
        except Exception as exc:  # noqa: BLE001
            if attempt + 1 >= retries:
                LOGGER.warning("请求失败 %s: %s", url.split("?")[0], exc)
                return None
            time.sleep(0.6 * (attempt + 1))
    return None


def fetch_eastmoney_universe(*, page_size: int = 100, max_pages: int = 70, session: Any = None) -> pd.DataFrame:
    """东财全市场 A 股清单：code/name/industry(申万二级)/list_date/float_cap/total_cap。"""
    rows: list[dict[str, Any]] = []
    total = None
    for pn in range(1, max_pages + 1):
        resp = _http_get(EM_CLIST_URL.format(pn=pn, pz=page_size), session=session)
        if resp is None:
            break
        try:
            payload = resp.json()
        except Exception:  # noqa: BLE001
            break
        data = payload.get("data") or {}
        total = data.get("total") or total
        diff = data.get("diff") or []
        if not diff:
            break
        for x in diff:
            code = str(x.get("f12") or "").zfill(6)
            if not code or code == "000000":
                continue
            rows.append({
                "code": code,
                "name": str(x.get("f14") or ""),
                "industry": str(x.get("f100") or ""),
                "list_date": str(x.get("f26") or ""),
                "float_market_cap": _num(x.get("f21")),
                "total_market_cap": _num(x.get("f20")),
            })
        if total and len(rows) >= int(total):
            break
        if len(diff) < page_size:
            break
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df.drop_duplicates(subset=["code"]).reset_index(drop=True)
    LOGGER.info("东财清单：%d 只（接口总数 %s）", len(df), total)
    return df


def fetch_sse_delisted(*, session: Any = None) -> pd.DataFrame:
    """上交所终止上市公司名单（COMPANY_STATUS=3）。"""
    rows: list[dict[str, Any]] = []
    for pn in range(1, 6):
        resp = _http_get(SSE_DELIST_URL.format(pn=pn), headers={"Referer": "https://www.sse.com.cn/"}, session=session)
        if resp is None:
            break
        try:
            payload = resp.json()
        except Exception:  # noqa: BLE001
            break
        result = payload.get("result") or []
        for x in result:
            code = str(x.get("A_STOCK_CODE") or "").strip().zfill(6)
            raw = str(x.get("DELIST_DATE") or "")
            if len(code) != 6 or not raw.isdigit():
                continue
            rows.append({"code": code, "name": str(x.get("COMPANY_ABBR") or ""),
                         "delist_date": f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}", "exchange": "sse"})
        if len(result) < 100:
            break
    return pd.DataFrame(rows).drop_duplicates(subset=["code"]) if rows else pd.DataFrame()


def fetch_szse_delisted(*, session: Any = None) -> pd.DataFrame:
    """深交所终止上市公司名单（1793_ssgs tab2）。"""
    rows: list[dict[str, Any]] = []
    for pn in range(1, 40):
        resp = _http_get(SZSE_DELIST_URL.format(pn=pn), session=session)
        if resp is None:
            break
        try:
            payload = resp.json()
        except Exception:  # noqa: BLE001
            break
        block = (payload or [{}])[0] if isinstance(payload, list) else {}
        # 该接口同时返回 tab1(暂停上市) 与 tab2(终止上市) 两个块，必须按 metadata.tabkey 选取，
        # 否则会读到 recordcount=0 的暂停上市块，误判为“深交所无退市股”。
        for item in payload if isinstance(payload, list) else []:
            meta = item.get("metadata") or {}
            if str(meta.get("tabkey") or "") == "tab2":
                block = item
                break
        data = block.get("data") or []
        for x in data:
            code = str(x.get("zqdm") or "").strip().zfill(6)
            if len(code) != 6:
                continue
            rows.append({"code": code, "name": str(x.get("zqjc") or ""),
                         "delist_date": str(x.get("zzrq") or ""), "exchange": "szse"})
        if len(data) < 20:
            break
    return pd.DataFrame(rows).drop_duplicates(subset=["code"]) if rows else pd.DataFrame()


def learn_industry_map(em_rows: pd.DataFrame, sina_members: dict[str, dict[str, Any]]) -> dict[str, str]:
    """用“新浪行业→申万一级”的既有映射，多数投票学习“东财行业→申万一级”。"""
    votes: dict[str, dict[str, int]] = {}
    for row in em_rows.to_dict("records"):
        code = str(row.get("code") or "").zfill(6)
        ind = str(row.get("industry") or "").strip()
        if not ind:
            continue
        member = sina_members.get(code) or {}
        sw = map_sina_sector_to_sw(member.get("sector_name", ""))
        if not sw:
            continue
        bucket = votes.setdefault(ind, {})
        bucket[sw] = bucket.get(sw, 0) + 1
    learned: dict[str, str] = {}
    for ind, bucket in votes.items():
        learned[ind] = max(bucket.items(), key=lambda kv: kv[1])[0]
    return learned


def guess_industry_by_keyword(em_industry: str) -> str | None:
    """东财行业名的关键词兜底映射（仅在众数投票未覆盖时使用）。"""
    name = str(em_industry or "").strip()
    if not name:
        return None
    for keywords, sw in _INDUSTRY_KEYWORDS:
        if any(k in name for k in keywords):
            return sw
    return None


def _num(v: Any) -> float | None:
    try:
        if v in (None, "", "-", "--"):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _is_excluded_board(code: str, *, include_chinext: bool, include_star: bool) -> bool:
    if code.startswith(("4", "8", "92")):
        return True  # 北交所/新三板
    if code.startswith(("688", "689")):
        return not include_star
    if code.startswith(("300", "301")):
        return not include_chinext
    return False


def build_pool(em_rows: pd.DataFrame, sina_members: dict[str, dict[str, Any]], *,
               limit: int = 1800, include_chinext: bool = True, include_star: bool = False,
               exclude_st: bool = True, min_float_cap: float = 0.0, min_list_days: int = 60,
               today: str | None = None) -> pd.DataFrame:
    """构建“当时可得”的股票池：当前上市（非 ST）按流通市值降序取前 limit 只。

    行业优先用东财行业→申万一级的众数映射，其次关键词兜底，最后用新浪行业映射。
    """
    if em_rows is None or em_rows.empty:
        return pd.DataFrame()
    learned = learn_industry_map(em_rows, sina_members)
    today = today or pd.Timestamp.now().strftime("%Y-%m-%d")
    cutoff = (pd.Timestamp(today) - pd.Timedelta(days=int(min_list_days))).strftime("%Y%m%d")
    rows: list[dict[str, Any]] = []
    for r in em_rows.to_dict("records"):
        code = str(r.get("code") or "").zfill(6)
        name = str(r.get("name") or "")
        if len(code) != 6 or not name:
            continue
        if _is_excluded_board(code, include_chinext=include_chinext, include_star=include_star):
            continue
        if exclude_st and ("ST" in name.upper() or "退" in name):
            continue
        list_date = str(r.get("list_date") or "")
        if list_date and len(list_date) == 8 and list_date > cutoff:
            continue  # 次新股（上市不足 min_list_days 天）
        cap = _num(r.get("float_market_cap")) or 0.0
        if cap < float(min_float_cap):
            continue
        em_ind = str(r.get("industry") or "")
        sw = learned.get(em_ind) or guess_industry_by_keyword(em_ind)
        if not sw:
            sw = map_sina_sector_to_sw((sina_members.get(code) or {}).get("sector_name", ""))
        rows.append({"code": code, "name": name, "industry": sw or "未知", "list_date": list_date,
                     "float_market_cap": cap, "em_industry": em_ind, "delisted": False, "delist_date": ""})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df.sort_values("float_market_cap", ascending=False).reset_index(drop=True)
    if limit and limit > 0:
        df = df.head(int(limit))
    return df


def attach_delisted(pool: pd.DataFrame, delisted: pd.DataFrame, *, since: str = "", sina_members: dict[str, dict[str, Any]] | None = None) -> pd.DataFrame:
    """把退市股并入股票池（消除幸存者偏差），并标注退市日期。"""
    if delisted is None or delisted.empty:
        return pool
    sina_members = sina_members or {}
    keep = delisted.copy()
    if since:
        keep = keep[keep["delist_date"].astype(str).str[:10] >= since]
    if keep.empty:
        return pool
    existing = set(pool["code"]) if not pool.empty else set()
    extra: list[dict[str, Any]] = []
    for r in keep.to_dict("records"):
        code = str(r.get("code") or "").zfill(6)
        if len(code) != 6 or code in existing:
            continue
        if _is_excluded_board(code, include_chinext=True, include_star=True):
            continue
        extra.append({"code": code, "name": str(r.get("name") or code), "industry": "未知", "list_date": "",
                      "float_market_cap": 0.0, "em_industry": "", "delisted": True,
                      "delist_date": str(r.get("delist_date") or "")})
    if not extra:
        return pool
    out = pd.concat([pool, pd.DataFrame(extra)], ignore_index=True) if not pool.empty else pd.DataFrame(extra)
    LOGGER.info("并入退市股 %d 只（%s 起）", len(extra), since or "全部")
    return out


def summarize_pool(pool: pd.DataFrame) -> dict[str, Any]:
    """股票池构成摘要（写入报告，避免“样本数”含糊）。"""
    if pool is None or pool.empty:
        return {"stocks": 0}
    ind = pool["industry"].fillna("未知").value_counts()
    return {
        "stocks": int(len(pool)),
        "delisted": int(pool["delisted"].sum()) if "delisted" in pool.columns else 0,
        "industries": int(ind.shape[0]),
        "unknown_industry": int(ind.get("未知", 0)),
        "top_industries": {str(k): int(v) for k, v in ind.head(10).items()},
    }


def dump_pool(pool: pd.DataFrame, path: Any) -> None:
    """把股票池落盘（供复现与审计）。"""
    from pathlib import Path

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"created_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "summary": summarize_pool(pool),
               "stocks": pool.to_dict("records") if pool is not None else []}
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def load_pool(path: Any) -> pd.DataFrame:
    from pathlib import Path

    p = Path(path)
    if not p.exists():
        return pd.DataFrame()
    payload = json.loads(p.read_text(encoding="utf-8"))
    return pd.DataFrame(payload.get("stocks") or [])
