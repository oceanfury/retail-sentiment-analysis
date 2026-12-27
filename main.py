# -*- coding: utf-8 -*-
"""
散户情绪分析系统 - 主入口
自选股情绪分析：采集股吧/雪球自选股帖子 → LLM 情绪分析 → 生成自选股情绪报告
"""
import os
import sys
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List

# 确保项目根目录在路径中
BASE_DIR = Path(__file__).parent
sys.path.insert(0, str(BASE_DIR))

# 设置 Playwright 浏览器路径（如果项目目录下有 browsers 文件夹）
_browsers_dir = BASE_DIR / "browsers"
if _browsers_dir.exists():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_browsers_dir))

from config import settings as _settings
from config.settings import GUBA_PAGE_COUNT, XUEQIU_POST_COUNT
from collectors.guba_crawler import fetch_guba_posts, close_browser as close_guba_browser, get_stock_rank
from collectors.xueqiu_crawler import (
    fetch_xueqiu_posts, get_collect_records,
    close_browser as close_xq_browser,
    STATUS_OK, STATUS_NO_COOKIE,
)
from analysis.metrics import calculate_stock_metrics
from storage.data_store import (
    save_daily_data, save_watchlist_history, load_watchlist_history,
    load_watchlist_data, save_raw_posts_json, load_raw_posts_json,
    save_market_heat, load_market_heat, save_collect_status,
)
from report.report_generator import generate_watchlist_report

# 新增配置项用 getattr 兜底，兼容未更新的本地 settings.py
MAX_BACKFILL_DAYS = getattr(_settings, "MAX_BACKFILL_DAYS", 7)

from collectors.market_heat import (
    fetch_uv_history, build_market_heat_data,
    close_browser as close_market_heat_browser,
)

WATCHLIST_FILE = BASE_DIR / "config" / "watchlist.json"


def _load_watchlist() -> List[Dict]:
    """加载自选股配置"""
    if not WATCHLIST_FILE.exists():
        return []
    with open(WATCHLIST_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _merge_posts(new_posts: List[Dict], existing_posts: List[Dict]) -> List[Dict]:
    """合并新旧帖子，按 post_id 或 url 去重，新帖优先"""
    seen = set()
    merged = []
    for p in new_posts:
        key = p.get("post_id") or p.get("url") or f"{p.get('stock_code','')}_{p.get('title','')}_{p.get('publish_time','')}"
        if key not in seen:
            seen.add(key)
            merged.append(p)
    for p in existing_posts:
        key = p.get("post_id") or p.get("url") or f"{p.get('stock_code','')}_{p.get('title','')}_{p.get('publish_time','')}"
        if key not in seen:
            seen.add(key)
            merged.append(p)
    return merged


def _to_xq_symbol(code: str) -> str:
    """将纯数字股票代码转为雪球格式（带交易所前缀）"""
    code = code.upper()
    if code.startswith(("SH", "SZ")):
        return code
    if code.startswith("6"):
        return "SH" + code
    return "SZ" + code


def _today_str() -> str:
    """今天的 YYYYMMDD"""
    return datetime.now().strftime("%Y%m%d")


def _to_iso(date_str: str) -> str:
    """YYYYMMDD → YYYY-MM-DD"""
    return f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"


def collect_watchlist_data(date_str: str = None, guba_pages: int = None,
                           xueqiu_count: int = None, skip_guba: bool = False,
                           skip_xueqiu: bool = False) -> Dict:
    """
    采集自选股的双平台数据

    不读热股榜、不采大盘热度，只跑自选股链路；可以指定任意历史日期补采。

    Args:
        date_str: 目标日期 YYYYMMDD，None 表示今天
        guba_pages: 股吧抓取页数
        xueqiu_count: 雪球抓取数量
        skip_guba: 跳过股吧采集
        skip_xueqiu: 跳过雪球采集

    Returns:
        dict: {"guba": {...}|None, "xueqiu": {...}|None}，各含 watchlist_metrics
    """
    if date_str is None:
        date_str = _today_str()
    target_iso = _to_iso(date_str)
    is_backfill = date_str != _today_str()

    if is_backfill:
        print(f"\n🕰️  按日期补采自选股：{target_iso}")
        print("    热度依赖实时人气排名，无法回溯，股吧热度将记为不可用（显示为「—」）")

    watchlist = _load_watchlist()
    if not watchlist:
        print("  [WARN] 自选股列表为空，跳过自选股采集")
        return {"guba": None, "xueqiu": None}

    watchlist_guba_posts = []
    watchlist_xq_posts = []
    watchlist_xq_stock_info = {}  # 雪球自选股基本信息（即使没有帖子也有）
    xq_wl_records = {}            # 雪球自选股采集状态（skip_xueqiu 时保持为空）

    # ========== 1. 采集 ==========
    if not skip_guba:
        print(f"\n  --- 自选股 - 股吧 ---")
        for stock in watchlist:
            print(f"  {stock['name']}({stock['code']}) - 股吧...")
            try:
                posts = fetch_guba_posts(
                    stock["symbol"], stock["name"], page_count=guba_pages,
                    target_date=target_iso,
                    # 人气排名页只有「此刻」的数值，补采时跳过，避免拿今天的排名标注历史数据
                    fetch_rank=not is_backfill,
                )
                for p in posts:
                    p["stock_code"] = stock["code"]
                watchlist_guba_posts.extend(posts)
            except Exception as e:
                print(f"      [ERROR] 自选股吧采集失败: {e}")
        try:
            close_guba_browser()
        except:
            pass

    if not skip_xueqiu:
        print(f"\n  --- 自选股 - 雪球 ---")
        for stock in watchlist:
            xq_code = _to_xq_symbol(stock["code"])
            print(f"  {stock['name']}({stock['code']}) - 雪球...")
            try:
                posts, stock_info = fetch_xueqiu_posts(
                    xq_code, stock["name"], count=xueqiu_count,
                    return_stock_info=True, target_date=target_iso,
                )
                watchlist_xq_posts.extend(posts)
                watchlist_xq_stock_info[stock["code"]] = stock_info
            except Exception as e:
                print(f"      [ERROR] 自选雪球采集失败: {e}")
                watchlist_xq_stock_info[stock["code"]] = {
                    "stock_code": xq_code, "stock_name": stock["name"],
                    "stock_followers": 0, "stock_price": 0, "change_percent": 0
                }

        xq_wl_records = get_collect_records()
        incomplete = [r for r in xq_wl_records.values()
                      if r.get("status") not in (STATUS_OK, STATUS_NO_COOKIE)]
        if incomplete:
            print(f"\n  ⚠ 雪球 {len(incomplete)} 只自选股采集不完整: " + "、".join(
                f"{r['stock_name']}[{r['status_text']}]" for r in incomplete))
        try:
            close_xq_browser()
        except:
            pass

    if not watchlist_guba_posts and not watchlist_xq_posts:
        print("  [ERROR] 自选股没有采集到任何帖子数据")
        if xq_wl_records:
            try:
                save_collect_status(xq_wl_records, date_str, source="xueqiu_wl")
            except Exception as e:
                print(f"  [WARN] 采集状态落盘失败: {e}")
        return {"guba": None, "xueqiu": None}

    # ========== 2. 情绪分析（自选股走大模型）==========
    print(f"\n💭 自选股情绪分析...")
    from analysis.llm_sentiment import analyze_posts_with_llm
    watchlist_guba_sent = analyze_posts_with_llm(watchlist_guba_posts) if watchlist_guba_posts else []
    watchlist_xq_sent = analyze_posts_with_llm(watchlist_xq_posts) if watchlist_xq_posts else []

    # 增量合并：同一天多次采集时，与已有帖子去重合并
    if not skip_guba:
        existing_guba_wl = load_raw_posts_json(date_str, source="guba_wl")
        if existing_guba_wl and watchlist_guba_sent:
            before_wl = len(watchlist_guba_sent)
            watchlist_guba_sent = _merge_posts(watchlist_guba_sent, existing_guba_wl)
            print(f"  股吧自选股增量合并: {before_wl} + {len(existing_guba_wl)} → {len(watchlist_guba_sent)} 条（去重）")
    if not skip_xueqiu:
        existing_xq_wl = load_raw_posts_json(date_str, source="xueqiu_wl")
        if existing_xq_wl and watchlist_xq_sent:
            before_wl = len(watchlist_xq_sent)
            watchlist_xq_sent = _merge_posts(watchlist_xq_sent, existing_xq_wl)
            print(f"  雪球自选股增量合并: {before_wl} + {len(existing_xq_wl)} → {len(watchlist_xq_sent)} 条（去重）")

    # ========== 3. 计算指标（按平台独立）==========
    watchlist_guba_metrics = []
    watchlist_xq_metrics = []

    if watchlist_guba_sent:
        print(f"  --- 股吧自选股 ---")
        for stock in watchlist:
            code = stock["code"]
            posts = [p for p in watchlist_guba_sent if p.get("stock_code") == code]
            if not posts:
                continue
            guba_rank = 0
            if not is_backfill:
                try:
                    guba_rank = get_stock_rank(stock.get("symbol", ""))
                except Exception:
                    pass
            metrics = calculate_stock_metrics(
                posts, code, stock["name"],
                guba_rank=guba_rank, weighted=False,
            )
            metrics["guba_posts"] = len(posts)
            metrics["xueqiu_posts"] = 0
            metrics["stock_price"] = posts[0].get("stock_price", 0)
            metrics["change_percent"] = posts[0].get("change_percent", 0)
            watchlist_guba_metrics.append(metrics)
            heat_for_history = None if metrics.get("heat_unavailable") else metrics["heat_score"]
            save_watchlist_history(
                code, date_str, metrics["sentiment_index"],
                heat_for_history, metrics["divergence"],
                post_count=metrics["total_posts"], source="guba")
            print(f"  {stock['name']}({code}): {metrics['total_posts']}帖, "
                  f"情绪{metrics['sentiment_index']:.1f}, 热度{metrics['heat_score']:.1f}")
        try:
            close_guba_browser()
        except:
            pass

    print(f"  --- 雪球自选股 ---")
    for stock in watchlist:
        code = stock["code"]
        xq_code = _to_xq_symbol(code)
        posts = [p for p in watchlist_xq_sent if p.get("stock_code") == xq_code]
        stock_info = watchlist_xq_stock_info.get(code, {})
        follow_count = stock_info.get("stock_followers", 0)
        stock_price = stock_info.get("stock_price", 0)
        change_percent = stock_info.get("change_percent", 0)

        if posts:
            if not follow_count:
                follow_count = posts[0].get("stock_followers", 0)
            if not stock_price:
                stock_price = posts[0].get("stock_price", 0)
            if not change_percent:
                change_percent = posts[0].get("change_percent", 0)

        metrics = calculate_stock_metrics(
            posts, code, stock["name"],
            weighted=True, follow_count=follow_count,
        )
        metrics["guba_posts"] = 0
        metrics["xueqiu_posts"] = len(posts)
        metrics["stock_price"] = stock_price
        metrics["change_percent"] = change_percent
        # 采集状态：报告里用来区分「当日真没人讨论」与「被限流没抓到」
        metrics["collect_status"] = stock_info.get("collect_status", "")
        metrics["collect_status_text"] = stock_info.get("collect_status_text", "")
        metrics["collect_pages"] = stock_info.get("collect_pages", 0)
        if is_backfill:
            metrics["backfill"] = True
        watchlist_xq_metrics.append(metrics)
        save_watchlist_history(
            code, date_str, metrics["sentiment_index"],
            metrics["heat_score"], metrics["divergence"],
            post_count=metrics["total_posts"], source="xueqiu")
        print(f"  {stock['name']}({code}): {metrics['total_posts']}帖, "
              f"情绪{metrics['sentiment_index']:.1f}, 热度{metrics['heat_score']:.1f}")

    # ========== 4. 落盘（只写自选股文件）==========
    out = {"guba": None, "xueqiu": None}

    if watchlist_guba_metrics:
        data = {
            "watchlist_metrics": watchlist_guba_metrics,
            "backfill": is_backfill,
        }
        if watchlist_guba_sent:
            save_raw_posts_json(watchlist_guba_sent, date_str, source="guba_wl")
        save_daily_data(data, date_str, source="guba_wl")
        out["guba"] = data

    if watchlist_xq_metrics:
        data = {
            "watchlist_metrics": watchlist_xq_metrics,
            "collect_status": xq_wl_records,
            "backfill": is_backfill,
        }
        if watchlist_xq_sent:
            save_raw_posts_json(watchlist_xq_sent, date_str, source="xueqiu_wl")
        if xq_wl_records:
            save_collect_status(xq_wl_records, date_str, source="xueqiu_wl")
        save_daily_data(data, date_str, source="xueqiu_wl")
        out["xueqiu"] = data

    return out


def _recalc_heat_scores(metrics: List[Dict], source: str) -> None:
    """
    用当前公式重新计算热度（参数变更后需重算）

    Args:
        metrics: 待重算的指标列表（自选股传 watchlist_metrics）
        source: "guba" 或 "xueqiu"，决定用哪套公式
    """
    import math
    from config.settings import (
        XUEQIU_HEAT_INTERACTION_WEIGHT, XUEQIU_HEAT_FOLLOW_WEIGHT,
        XUEQIU_HEAT_INTERACTION_BASE, XUEQIU_HEAT_FOLLOW_BASE,
        GUBA_RANK_MAX,
    )
    if source == "xueqiu":
        for m in metrics:
            ti = m.get("total_interactions", 0)
            fc = m.get("follow_count", 0)
            if ti > 0:
                iscore = min(XUEQIU_HEAT_INTERACTION_WEIGHT,
                    math.log10(max(1, ti)) / math.log10(XUEQIU_HEAT_INTERACTION_BASE) * XUEQIU_HEAT_INTERACTION_WEIGHT)
            else:
                iscore = 0
            if fc > 0:
                fscore = min(XUEQIU_HEAT_FOLLOW_WEIGHT,
                    math.log10(max(1, fc)) / math.log10(XUEQIU_HEAT_FOLLOW_BASE) * XUEQIU_HEAT_FOLLOW_WEIGHT)
            else:
                fscore = 0
            m["heat_score"] = round(iscore + fscore, 2)
    elif source == "guba":
        for m in metrics:
            # 补采日/排名抓取失败时没有实时人气排名，热度本就不存在
            if m.get("heat_unavailable"):
                m["heat_score"] = 0.0
                continue
            rank = m.get("guba_rank") or 0
            if rank > 0:
                m["heat_score"] = round(max(0, (1 - (rank - 1) ** 0.3 / GUBA_RANK_MAX ** 0.3) * 100), 2)
            else:
                # 排名缺失：热度不可用，不再用旧热度反推或雪球公式兜底
                m["heat_score"] = 0.0
                m["heat_unavailable"] = True


def _refresh_market_heat() -> None:
    """
    抓取 apppc.com 大盘 UV 指数并保存到 market_heat.json

    自选股报告开头的「股吧总体热度」折线图数据源。UV 指数有滞后，
    当天只能拿最近一周均值临时顶替，真实值公布后由 save_market_heat 自动回填。
    """
    try:
        uv_history = fetch_uv_history(90)
        if uv_history:
            today_str = datetime.now().strftime("%Y-%m-%d")
            market_heat_data = build_market_heat_data(uv_history, today_str)
            save_market_heat(market_heat_data)
            print(f"  ✓ 大盘UV热度已刷新: {len(market_heat_data)} 天")
        else:
            print("  [WARN] 大盘UV热度采集失败，折线图使用已有数据")
    except Exception as e:
        print(f"  [ERROR] 大盘UV热度采集异常: {e}")
    finally:
        try:
            close_market_heat_browser()
        except:
            pass


def _refresh_kline() -> None:
    """拉取全部自选股的日K线（前复权，250 交易日）并保存到 kline.json"""
    watchlist = _load_watchlist()
    if not watchlist:
        return
    from collectors.kline_fetcher import fetch_kline
    from storage.data_store import save_kline
    kline_data = {}
    for stock in watchlist:
        code = stock["code"]
        try:
            rows = fetch_kline(code)
            if rows:
                kline_data[code] = rows
                print(f"  ✓ {stock['name']}({code}) K线: {len(rows)} 个交易日")
            else:
                print(f"  [WARN] {stock['name']}({code}) K线获取失败")
        except Exception as e:
            print(f"  [WARN] {stock['name']}({code}) K线获取失败: {e}")
    if kline_data:
        save_kline(kline_data)


def _fill_watchlist_prices(xq_wl: Dict, guba_wl: Dict, date_str: str) -> None:
    """用雪球侧的股价补齐股吧自选股缺失的股价和涨跌幅"""
    if not guba_wl:
        return
    xq_prices = {}
    for m in (xq_wl or {}).get("watchlist_metrics", []):
        code = m.get("stock_code", "")
        if m.get("stock_price", 0) > 0:
            xq_prices[code] = (m.get("stock_price", 0), m.get("change_percent", 0))

    missing = [m.get("stock_code", "") for m in guba_wl.get("watchlist_metrics", [])
               if m.get("stock_price", 0) == 0 and m.get("stock_code", "") not in xq_prices]
    api_prices = {}
    if missing:
        try:
            from collectors.price_fetcher import fetch_stock_prices
            api_prices = fetch_stock_prices(missing)
        except Exception as e:
            print(f"  [WARN] 补股价失败: {e}")

    filled = 0
    for m in guba_wl.get("watchlist_metrics", []):
        if m.get("stock_price", 0) != 0:
            continue
        code = m.get("stock_code", "")
        if code in xq_prices:
            m["stock_price"], m["change_percent"] = xq_prices[code]
            filled += 1
        elif code in api_prices:
            m["stock_price"], m["change_percent"] = api_prices[code]
            filled += 1
    if filled:
        print(f"  📊 补充了 {filled} 只自选股的股价信息")
    save_daily_data(guba_wl, date_str=date_str, source="guba_wl")


def run_sentiment_analysis(guba_pages: int = None, xueqiu_count: int = None,
                           skip_guba: bool = False, skip_xueqiu: bool = False,
                           collect_only: bool = False, date_str: str = None) -> Dict:
    """
    运行自选股情绪分析：采集 → 刷大盘热度 → 出报告

    Returns:
        dict: {"watchlist": {...}, "reports": {"watchlist": 路径}}
    """
    start_time = time.time()
    print("=" * 60)
    print("📊 散户情绪分析系统（自选股）")
    print(f"🕐 开始时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    out = {"watchlist": {}, "reports": {}}

    out["watchlist"] = collect_watchlist_data(
        date_str=date_str,
        guba_pages=guba_pages,
        xueqiu_count=xueqiu_count,
        skip_guba=skip_guba,
        skip_xueqiu=skip_xueqiu,
    )

    if not collect_only:
        # 刷新大盘 UV 热度（报告开头的「股吧总体热度」折线图数据源）
        _refresh_market_heat()
        # 拉取日K线（个股图表里的 K 线 + 成交量副图）
        _refresh_kline()

        if out["watchlist"].get("guba") or out["watchlist"].get("xueqiu"):
            guba_wl = out["watchlist"].get("guba")
            xq_wl = out["watchlist"].get("xueqiu")
            # 用雪球侧股价补齐股吧自选股缺失的股价/涨跌幅
            if guba_wl and xq_wl:
                _fill_watchlist_prices(xq_wl, guba_wl, date_str or _today_str())
            out["reports"]["watchlist"] = generate_watchlist_report(
                guba_wl or {"watchlist_metrics": []},
                xq_wl or {"watchlist_metrics": []},
            )

    elapsed = time.time() - start_time
    print(f"\n{'=' * 60}")
    print(f"✅ 分析完成！总耗时: {elapsed:.1f} 秒")
    for src, path in out["reports"].items():
        print(f"📄 自选股报告: {path}")
    print(f"{'=' * 60}")

    return out


def generate_reports_only(date_str: str = None, skip_guba: bool = False,
                          skip_xueqiu: bool = False) -> Dict:
    """
    仅从已保存的数据生成自选股报告（不重新抓取）

    Args:
        date_str: 目标日期 YYYYMMDD
        skip_guba / skip_xueqiu: 跳过对应平台
    """
    if date_str is None:
        date_str = _today_str()

    print(f"\n📄 从已保存数据生成自选股报告 (日期: {date_str})")
    print(f"{'=' * 60}")

    report_paths = {}

    wl_data = {}
    for src in ("guba", "xueqiu"):
        if (src == "guba" and skip_guba) or (src == "xueqiu" and skip_xueqiu):
            continue
        data = load_watchlist_data(date_str, source=f"{src}_wl")
        if not data.get("watchlist_metrics"):
            print(f"  ✗ 未找到{ {'guba': '股吧', 'xueqiu': '雪球'}[src] }自选股数据: {src}_wl_data_{date_str}.json")
            continue
        _recalc_heat_scores(data.get("watchlist_metrics", []), src)
        save_daily_data(data, date_str=date_str, source=f"{src}_wl")
        wl_data[src] = data

    if wl_data.get("xueqiu") and wl_data.get("guba"):
        _fill_watchlist_prices(wl_data["xueqiu"], wl_data["guba"], date_str)

    if wl_data:
        report_paths["watchlist"] = generate_watchlist_report(
            wl_data.get("guba") or {"watchlist_metrics": []},
            wl_data.get("xueqiu") or {"watchlist_metrics": []},
        )
        print(f"  ✓ 自选股报告: {report_paths['watchlist']}")

    print(f"\n{'=' * 60}")
    print("✅ 报告生成完成！")
    for src, path in report_paths.items():
        print(f"📄 自选股报告: {path}")
    print(f"{'=' * 60}")

    return report_paths


def main():
    """命令行入口"""
    import argparse

    parser = argparse.ArgumentParser(description="散户情绪分析系统（自选股）")
    parser.add_argument("--guba-pages", type=int, default=None,
                        help=f"股吧抓取页数 (默认: {GUBA_PAGE_COUNT})")
    parser.add_argument("--xueqiu-count", type=int, default=None,
                        help=f"雪球每只股票目标条数上限 (默认: {XUEQIU_POST_COUNT}；服务端单页上限 20)")
    parser.add_argument("--skip-guba", action="store_true",
                        help="跳过股吧采集")
    parser.add_argument("--skip-xueqiu", action="store_true",
                        help="跳过雪球采集")
    parser.add_argument("--collect-only", action="store_true",
                        help="仅采集数据，不生成报告")
    parser.add_argument("--report-only", action="store_true",
                        help="仅从已保存数据生成报告（不抓取）")
    parser.add_argument("--date", type=str, default=None, metavar="YYYYMMDD",
                        help="目标日期。采集时表示按该日期补采自选股；--report-only 时表示读哪天的数据")

    args = parser.parse_args()

    if args.date is not None:
        if not (len(args.date) == 8 and args.date.isdigit()):
            parser.error(f"--date 需要 8 位数字 YYYYMMDD，收到 {args.date!r}")

    if args.report_only:
        generate_reports_only(
            date_str=args.date,
            skip_guba=args.skip_guba,
            skip_xueqiu=args.skip_xueqiu,
        )
        return

    if args.date is not None:
        from datetime import date as _date
        try:
            target = datetime.strptime(args.date, "%Y%m%d").date()
        except ValueError:
            parser.error(f"--date 不是合法日期: {args.date}")
        gap = (_date.today() - target).days
        if gap > MAX_BACKFILL_DAYS:
            print(f"⚠️  目标日距今 {gap} 天，超过 {MAX_BACKFILL_DAYS} 天："
                  f"列表可能翻不到该日期，建议加大 --guba-pages")

    run_sentiment_analysis(
        guba_pages=args.guba_pages,
        xueqiu_count=args.xueqiu_count,
        skip_guba=args.skip_guba,
        skip_xueqiu=args.skip_xueqiu,
        collect_only=args.collect_only,
        date_str=args.date,
    )


if __name__ == "__main__":
    main()
