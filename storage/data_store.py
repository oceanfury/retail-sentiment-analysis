# -*- coding: utf-8 -*-
"""
数据存储模块
使用 JSON 文件存储每日聚合指标，CSV 存储原始帖子
"""
import json
from datetime import datetime
from typing import List, Dict
from pathlib import Path
import sys
sys.path.insert(0, str(__import__('pathlib').Path(__file__).parent.parent))
from config.settings import RAW_DATA_DIR, MARKET_HEAT_FILE


# 数据来源 → 文件名前缀。
# 市场级与自选股级分属两套文件，互不覆盖：
#   guba / xueqiu        → 市场整体（overview / stock_metrics / market_cycle）
#   guba_wl / xueqiu_wl  → 自选股（watchlist_metrics）
_SOURCE_PREFIX = {
    "xueqiu": "xueqiu",
    "guba": "guba",
    "xueqiu_wl": "xueqiu_wl",
    "guba_wl": "guba_wl",
}


def _daily_filename(source: str, date_str: str) -> str:
    """每日聚合数据的文件名（source 未知时回退到综合口径）"""
    return f"{_SOURCE_PREFIX.get(source, 'sentiment')}_data_{date_str}.json"


def save_daily_data(data: Dict, date_str: str = None, source: str = None) -> str:
    """
    保存每日数据到 JSON 文件

    Args:
        data: 数据字典
        date_str: 日期字符串，默认今天
        source: 数据来源（"xueqiu" / "guba" / "xueqiu_wl" / "guba_wl" / None 综合）

    Returns:
        str: 保存的文件路径
    """
    if date_str is None:
        date_str = datetime.now().strftime("%Y%m%d")

    filepath = RAW_DATA_DIR / _daily_filename(source, date_str)

    # 补充元数据
    data["_meta"] = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date": date_str,
        "version": "1.0",
    }

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, default=str)

    print(f"  💾 数据已保存: {filepath}")
    return str(filepath)


def save_collect_status(records: Dict, date_str: str = None, source: str = "xueqiu") -> str:
    """
    保存雪球采集状态到独立文件

    单独落一份而不是只塞进 xueqiu_data_*.json，是因为当天可能一条帖子都没采到，
    那种情况下 save_daily_data 不会被执行，采集状态会完全丢失。

    Args:
        records: get_collect_records() 返回的 {stock_code: 记录} 字典
        date_str: 日期字符串，默认今天
        source: "xueqiu"（市场链路）/ "xueqiu_wl"（自选股链路）。
            两条链路各写各的，补采自选股时不会覆盖当天的市场采集状态。

    Returns:
        str: 保存的文件路径（records 为空时返回空串）
    """
    if not records:
        return ""

    if date_str is None:
        date_str = datetime.now().strftime("%Y%m%d")

    filepath = RAW_DATA_DIR / f"{source}_collect_status_{date_str}.json"
    payload = {
        "_meta": {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "date": date_str,
        },
        "records": records,
    }

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)

    print(f"  💾 采集状态已保存: {filepath}")
    return str(filepath)


def save_raw_posts_json(posts: List[Dict], date_str: str = None, source: str = None) -> str:
    """保存原始帖子到 JSON（含全部字段，用于增量合并）"""
    if date_str is None:
        date_str = datetime.now().strftime("%Y%m%d")

    if source:
        filename = f"{source}_raw_posts_{date_str}.json"
    else:
        filename = f"raw_posts_{date_str}.json"
    filepath = RAW_DATA_DIR / filename

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(posts, f, ensure_ascii=False, default=str)

    return str(filepath)


def load_raw_posts_json(date_str: str = None, source: str = None) -> List[Dict]:
    """加载原始帖子 JSON（用于增量合并）"""
    if date_str is None:
        date_str = datetime.now().strftime("%Y%m%d")

    if source:
        filename = f"{source}_raw_posts_{date_str}.json"
    else:
        filename = f"raw_posts_{date_str}.json"
    filepath = RAW_DATA_DIR / filename

    if not filepath.exists():
        return []

    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def load_daily_data(date_str: str = None, source: str = None) -> Dict:
    """
    加载每日数据

    Args:
        date_str: 日期字符串，默认今天
        source: 数据来源（"xueqiu" / "guba" / "xueqiu_wl" / "guba_wl" / None 综合）

    Returns:
        dict: 数据字典
    """
    if date_str is None:
        date_str = datetime.now().strftime("%Y%m%d")

    filepath = RAW_DATA_DIR / _daily_filename(source, date_str)

    if not filepath.exists():
        return {}

    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


# 自选股数据在拆分前的旧布局：混在 {source}_data_{date}.json 的 watchlist_metrics 键里
_LEGACY_WL_SOURCE = {"guba_wl": "guba", "xueqiu_wl": "xueqiu"}


def load_watchlist_data(date_str: str = None, source: str = "guba_wl") -> Dict:
    """
    加载自选股每日数据

    优先读拆分后的 {source}_wl_data_{date}.json；文件不存在时回落到旧布局
    （{source}_data_{date}.json 里的 watchlist_metrics），这样历史日期不迁移也能出报告。

    Args:
        date_str: 日期字符串，默认今天
        source: "guba_wl" / "xueqiu_wl"

    Returns:
        dict: {"watchlist_metrics": [...], "_meta": {...}}；无数据时 watchlist_metrics 为空表
    """
    if date_str is None:
        date_str = datetime.now().strftime("%Y%m%d")

    filepath = RAW_DATA_DIR / _daily_filename(source, date_str)
    if filepath.exists():
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)

    legacy_source = _LEGACY_WL_SOURCE.get(source)
    if legacy_source:
        legacy = load_daily_data(date_str, source=legacy_source)
        if legacy.get("watchlist_metrics"):
            return {
                "watchlist_metrics": legacy["watchlist_metrics"],
                "_meta": legacy.get("_meta", {}),
            }

    return {"watchlist_metrics": [], "_meta": {"date": date_str}}


WATCHLIST_HISTORY_FILE = RAW_DATA_DIR / "watchlist_history.json"


def save_watchlist_history(stock_code: str, date_str: str,
                           sentiment: float, heat: float, divergence: float,
                           post_count: int = 0, source: str = ""):
    """保存自选股每日指标到历史文件（按平台分开存储）"""
    key = f"{stock_code}_{source}" if source else stock_code
    if not WATCHLIST_HISTORY_FILE.exists():
        history = {}
    else:
        with open(WATCHLIST_HISTORY_FILE, "r", encoding="utf-8") as f:
            history = json.load(f)

    entries = history.get(key, [])
    entries = [e for e in entries if e.get("date") != date_str]
    entries.append({
        "date": date_str,
        "sentiment": sentiment,
        "heat": heat,
        "divergence": divergence,
        "post_count": post_count,
        "source": source,
    })
    entries.sort(key=lambda e: e.get("date", ""))
    entries = entries[-180:]
    history[key] = entries

    with open(WATCHLIST_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def load_watchlist_history(stock_code: str, days: int = 180,
                           source: str = "") -> List[Dict]:
    """加载自选股历史数据（按平台分开加载）"""
    key = f"{stock_code}_{source}" if source else stock_code
    if not WATCHLIST_HISTORY_FILE.exists():
        return []
    with open(WATCHLIST_HISTORY_FILE, "r", encoding="utf-8") as f:
        history = json.load(f)
    return history.get(key, [])[-days:]


# ============== 市场热度（大盘UV指数）存储 ==============

def save_market_heat(heat_data: Dict[str, Dict]) -> str:
    """
    保存市场热度数据到文件
    新数据会合并进已有数据，临时值会被真实值覆盖

    Args:
        heat_data: {"YYYY-MM-DD": {"uv_index": float, "heat_score": float, "is_provisional": bool, "source": str}, ...}

    Returns:
        str: 文件路径
    """
    existing = {}
    if MARKET_HEAT_FILE.exists():
        with open(MARKET_HEAT_FILE, "r", encoding="utf-8") as f:
            existing = json.load(f)

    # 合并：新数据优先，但如果旧数据是真实值、新数据是临时值，则保留真实值
    for date_str, entry in heat_data.items():
        old_entry = existing.get(date_str)
        if old_entry and old_entry.get("is_provisional") is False and entry.get("is_provisional") is True:
            # 旧数据是真实值，新数据是临时值，保留真实值
            continue
        existing[date_str] = entry

    # 只保留最近 180 天的数据
    sorted_dates = sorted(existing.keys())
    if len(sorted_dates) > 180:
        for d in sorted_dates[:-180]:
            del existing[d]

    MARKET_HEAT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(MARKET_HEAT_FILE, "w", encoding="utf-8") as f:
        json.dump(existing, f, ensure_ascii=False, indent=2)

    print(f"  📈 市场热度数据已保存: {len(existing)} 天")
    return str(MARKET_HEAT_FILE)


def load_market_heat() -> Dict[str, Dict]:
    """
    加载市场热度数据

    Returns:
        dict: {"YYYY-MM-DD": {"uv_index": float, "heat_score": float, "is_provisional": bool, "source": str}, ...}
    """
    if not MARKET_HEAT_FILE.exists():
        return {}
    with open(MARKET_HEAT_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


# ============== 日K线存储 ==============

KLINE_FILE = RAW_DATA_DIR / "kline.json"


def save_kline(kline_data: Dict[str, List[Dict]]) -> str:
    """
    合并保存日K线（按代码覆盖、按日期去重，每个代码最多保留 300 个交易日）

    Args:
        kline_data: {股票代码: [{"date": "YYYYMMDD", "open": ..., "close": ..., "high": ..., "low": ..., "volume": ...}, ...]}

    Returns:
        str: 保存的文件路径
    """
    existing = {}
    if KLINE_FILE.exists():
        with open(KLINE_FILE, "r", encoding="utf-8") as f:
            existing = json.load(f)

    for code, rows in kline_data.items():
        merged = {r.get("date"): r for r in existing.get(code, [])}
        for r in rows:
            merged[r["date"]] = r
        sorted_rows = [merged[d] for d in sorted(merged.keys())]
        existing[code] = sorted_rows[-300:]

    KLINE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(KLINE_FILE, "w", encoding="utf-8") as f:
        json.dump(existing, f, ensure_ascii=False, indent=2)

    print(f"  📈 日K线已保存: {len(existing)} 只股票")
    return str(KLINE_FILE)


def load_kline() -> Dict[str, List[Dict]]:
    """
    加载日K线

    Returns:
        dict: {股票代码: [{"date": "YYYYMMDD", ...}, ...]}，无数据时为空 dict
    """
    if not KLINE_FILE.exists():
        return {}
    with open(KLINE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


if __name__ == "__main__":
    print("数据存储模块测试通过")
