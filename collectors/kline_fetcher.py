# -*- coding: utf-8 -*-
"""
日K线采集器
从腾讯财经获取个股日K线（前复权），用于自选股报告里的 K 线 + 成交量副图
"""
from typing import List, Dict

try:
    import requests
except ImportError:
    requests = None

# 拉取交易日数量（约一年）
KLINE_DAYS = 250


def _prefix(code: str) -> str:
    """根据股票代码生成腾讯接口的市场前缀（sh/sz）"""
    code = (code or "").replace("SH", "").replace("SZ", "").replace("BJ", "").strip()
    if code.startswith(("6", "9", "5")):
        return "sh"
    return "sz"


def fetch_kline(code: str, days: int = None) -> List[Dict]:
    """
    获取个股日K线（前复权）

    Args:
        code: 6位纯数字代码（或带 SH/SZ 前缀）
        days: 拉取交易日数量，默认 250

    Returns:
        list of dict: 按日期升序，每项
            {"date": "YYYYMMDD", "open": float, "close": float,
             "high": float, "low": float, "volume": float}
    """
    if requests is None:
        print("  [WARN] requests 未安装，无法获取K线")
        return []

    if days is None:
        days = KLINE_DAYS

    clean = (code or "").replace("SH", "").replace("SZ", "").replace("BJ", "").strip()
    symbol = _prefix(clean) + clean
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,{days},qfq"

    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        print(f"  [WARN] K线请求失败 {clean}: {e}")
        return []

    if data.get("code") != 0:
        return []

    node = (data.get("data") or {}).get(symbol) or {}
    # 前复权优先；部分标的可能只有不复权序列
    rows = node.get("qfqday") or node.get("day") or []

    result = []
    for r in rows:
        try:
            date = str(r[0]).replace("-", "")
            o = float(r[1])
            c = float(r[2])
            h = float(r[3])
            l = float(r[4])
            v = float(r[5]) if len(r) > 5 else 0.0
        except (ValueError, IndexError, TypeError):
            continue
        if not date:
            continue
        result.append({
            "date": date,
            "open": round(o, 2),
            "close": round(c, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "volume": round(v, 0),
        })

    result.sort(key=lambda x: x["date"])
    return result


if __name__ == "__main__":
    rows = fetch_kline("600519")
    print(f"贵州茅台 K线: {len(rows)} 个交易日")
    for r in rows[-3:]:
        print(r)
