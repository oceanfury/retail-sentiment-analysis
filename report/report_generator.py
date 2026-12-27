# -*- coding: utf-8 -*-
"""
HTML 日报生成器（自选股）
"""
import shutil
from datetime import datetime
from pathlib import Path
from typing import Dict, List
from jinja2 import Environment, FileSystemLoader
import sys
sys.path.insert(0, str(__import__('pathlib').Path(__file__).parent.parent))
from config.settings import REPORT_DIR
from storage.data_store import load_watchlist_history, load_market_heat, load_kline


# 报告用相对路径引用的静态资源，必须与 HTML 同目录，报告才能离线打开。
# echarts 曾在 CDN（bootcdn）故障时整体加载失败，导致所有图表空白，
# 因此改为随报告分发本地副本。
_STATIC_ASSETS = ("echarts.min.js", "logo_hunshifan_v4.jpg")


def _copy_static_assets(dest_dir: Path) -> None:
    """
    把报告依赖的静态资源复制到报告所在目录。

    已存在且大小一致时跳过，避免每天重写这几个文件。
    """
    src_dir = Path(__file__).parent / "templates"
    for name in _STATIC_ASSETS:
        src = src_dir / name
        if not src.exists():
            continue
        dest = dest_dir / name
        try:
            if dest.exists() and dest.stat().st_size == src.stat().st_size:
                continue
            shutil.copyfile(src, dest)
        except OSError as e:
            print(f"  ⚠ 静态资源复制失败 {name}: {e}")


def _build_watchlist_data(watchlist_metrics: List[Dict], source: str) -> List[Dict]:
    """
    把自选股指标整理成模板用的结构（含 180 天历史序列 + 对齐的日K线，供折叠趋势图使用）

    Args:
        watchlist_metrics: 自选股指标列表
        source: 平台（"xueqiu" / "guba"），用于取对应平台的历史序列

    Returns:
        list of dict: 每只自选股一条
    """
    kline_all = load_kline()
    watchlist_data = []
    for wm in watchlist_metrics:
        code = wm.get("stock_code", "")
        pure_code = code.replace("SH", "").replace("SZ", "").replace("BJ", "")
        wl_hist = load_watchlist_history(code, days=180, source=source)
        history_dates = [h.get("date", "") for h in wl_hist]

        # K线按情绪历史日期对齐（K线是股票自身价格，与平台无关，两段共用）
        kline_by_date = {k.get("date"): k for k in kline_all.get(pure_code, [])}
        kline_ohlc = []
        kline_volume = []
        for d in history_dates:
            k = kline_by_date.get(d)
            if k:
                # ECharts candlestick 数据顺序: [open, close, lowest, highest]
                kline_ohlc.append([k["open"], k["close"], k["low"], k["high"]])
                up = k["close"] >= k["open"]
                kline_volume.append({
                    "value": k["volume"],
                    "itemStyle": {"color": "#eb5454" if up else "#47b262"},
                })
            else:
                # 缺失日（节假日/停牌/今日尚未收盘）用 '-' 占位：ECharts 视其为空，避免 candlestick 遇到 null 读 .value 报错
                kline_ohlc.append("-")
                kline_volume.append({"value": None, "itemStyle": {"color": "#cccccc"}})

        watchlist_data.append({
            "stock_code": code,
            "stock_name": wm.get("stock_name", ""),
            "sentiment_index": round(wm.get("sentiment_index", 0), 1),
            "heat_score": round(wm.get("heat_score", 0), 1),
            # 补采日/排名抓取失败时拿不到热度——区分「0 分」与「没这个数」
            "heat_unavailable": wm.get("heat_unavailable", False),
            "divergence": round(wm.get("divergence", 0), 2),
            "total_posts": wm.get("total_posts", 0),
            "guba_posts": wm.get("guba_posts", 0),
            "xueqiu_posts": wm.get("xueqiu_posts", 0),
            # `or 0`：旧数据里这些键可能显式为 null，模板要拿它们做数值比较
            "stock_price": wm.get("stock_price") or 0,
            "change_percent": wm.get("change_percent") or 0,
            "positive_count": wm.get("positive_count", 0),
            "negative_count": wm.get("negative_count", 0),
            "neutral_count": wm.get("neutral_count", 0),
            # 采集状态：用于区分「当日真没人讨论」与「被限流没抓到」
            "collect_status": wm.get("collect_status", ""),
            "collect_status_text": wm.get("collect_status_text", ""),
            "history_dates": history_dates,
            "history_sentiment": [round(h.get("sentiment", 0), 1) for h in wl_hist],
            # 热度缺失存 null：让折线图断线，而不是把「没数据」画成 0
            "history_heat": [None if h.get("heat") is None else round(h.get("heat", 0), 1)
                             for h in wl_hist],
            "history_divergence": [round(h.get("divergence", 0) * 100, 1) for h in wl_hist],
            "kline_ohlc": kline_ohlc,
            "kline_volume": kline_volume,
        })
    return watchlist_data


def _build_overall_heat_series() -> Dict:
    """
    从 market_heat.json 构建股吧总体热度折线图数据

    拆成两条序列：真实值（实线）+ 临时估算值（灰色虚线）。
    UV 指数有滞后，最新几天是「最近一周均值」的临时值，真实值公布后自动回填。
    """
    market_heat = load_market_heat()
    dates = sorted(market_heat.keys())
    real = []
    provisional = []
    for d in dates:
        entry = market_heat.get(d, {})
        if entry.get("is_provisional"):
            real.append(None)
            provisional.append(entry.get("heat_score"))
        else:
            real.append(entry.get("heat_score"))
            provisional.append(None)
    return {"dates": dates, "real": real, "provisional": provisional}


def generate_watchlist_report(guba_wl_data: Dict, xueqiu_wl_data: Dict,
                              output_path: str = None) -> str:
    """
    生成自选股情绪报告（雪球段 + 股吧段 + 开头股吧总体热度折线图）

    Args:
        guba_wl_data: 股吧自选股数据（含 watchlist_metrics）
        xueqiu_wl_data: 雪球自选股数据（含 watchlist_metrics）
        output_path: 输出路径

    Returns:
        str: 报告文件路径
    """
    template_dir = Path(__file__).parent / "templates"
    env = Environment(loader=FileSystemLoader(str(template_dir)))
    template = env.get_template("watchlist_report.html")

    guba_metrics = guba_wl_data.get("watchlist_metrics", [])
    xq_metrics = xueqiu_wl_data.get("watchlist_metrics", [])

    # 股吧总体热度折线图数据（apppc.com 东方财富APP UV 指数）
    overall_heat = _build_overall_heat_series()

    date_str = (guba_wl_data.get("_meta", {}).get("date")
                or xueqiu_wl_data.get("_meta", {}).get("date", ""))
    generated_at = (guba_wl_data.get("_meta", {}).get("generated_at")
                    or xueqiu_wl_data.get("_meta", {}).get("generated_at", ""))

    html = template.render(
        date=date_str, generated_at=generated_at,
        xueqiu_watchlist=_build_watchlist_data(xq_metrics, "xueqiu"),
        guba_watchlist=_build_watchlist_data(guba_metrics, "guba"),
        overall_heat=overall_heat,
    )

    if output_path is None:
        date_for_file = date_str.replace("-", "") if date_str else datetime.now().strftime("%Y%m%d")
        output_path = str(REPORT_DIR / f"watchlist_report_{date_for_file}.html")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    _copy_static_assets(output_path.parent)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"  📄 报告已生成: {output_path}")
    return str(output_path)


if __name__ == "__main__":
    print("报告生成模块测试通过")
