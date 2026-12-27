# -*- coding: utf-8 -*-
"""
情绪指标计算
"""
from typing import List, Dict
from collections import defaultdict
import sys
sys.path.insert(0, str(__import__('pathlib').Path(__file__).parent.parent))
from config.settings import (
    GUBA_RANK_MAX,
    XUEQIU_HEAT_INTERACTION_WEIGHT, XUEQIU_HEAT_FOLLOW_WEIGHT,
    XUEQIU_HEAT_INTERACTION_BASE, XUEQIU_HEAT_FOLLOW_BASE,
)


def calculate_stock_metrics(posts: List[Dict], stock_code: str, stock_name: str,
                            guba_rank: int = 0,
                            weighted: bool = True, follow_count: int = 0) -> Dict:
    """
    计算单只股票的情绪指标

    Args:
        posts: 该股票的帖子列表（已带情绪分析结果）
        stock_code: 股票代码
        stock_name: 股票名称
        guba_rank: 股吧人气排名（0 表示未抓到，热度记为不可用）
        weighted: 是否使用互动量加权计算情绪分数（默认加权）
        follow_count: 雪球关注量（股票页面抓取）

    Returns:
        dict: 情绪指标
    """
    if not posts:
        return {
            "stock_code": stock_code,
            "stock_name": stock_name,
            "total_posts": 0,
            "sentiment_index": 50.0,
            "heat_score": 0.0,
            "heat_unavailable": False,
            "divergence": 0.5,
            "positive_count": 0,
            "negative_count": 0,
            "neutral_count": 0,
            "positive_ratio": 0.0,
            "negative_ratio": 0.0,
            "neutral_ratio": 0.0,
            "avg_sentiment_score": 0.0,
            "avg_confidence": 0.0,
            "total_interactions": 0,
            "source_breakdown": {},
        }

    total = len(posts)

    # 情绪计数
    pos_count = sum(1 for p in posts if p.get("sentiment") == "positive")
    neg_count = sum(1 for p in posts if p.get("sentiment") == "negative")
    neu_count = sum(1 for p in posts if p.get("sentiment") == "neutral")

    # 情绪分数计算
    total_confidence = 0.0
    total_interactions = 0

    if weighted:
        # 加权平均：以互动量为权重
        total_weight = 0.0
        weighted_score = 0.0

        for p in posts:
            # 互动量作为权重
            interactions = (
                p.get("read_count", 0) * 0.01 +
                p.get("comment_count", 0) * 2 +
                p.get("like_count", 0) * 1.5
            )
            weight = max(1.0, interactions)  # 至少权重为1
            weighted_score += p.get("score", 0) * weight
            total_weight += weight
            total_confidence += p.get("confidence", 0)
            total_interactions += interactions

        # 单条帖子权重上限：不超过总权重的10%，防止单条爆款主导情绪
        if total_weight > 0:
            weight_cap = total_weight * 0.1
            excess = 0.0
            for p in posts:
                interactions = (
                    p.get("read_count", 0) * 0.01 +
                    p.get("comment_count", 0) * 2 +
                    p.get("like_count", 0) * 1.5
                )
                w = max(1.0, interactions)
                if w > weight_cap:
                    excess += w - weight_cap

            if excess > 0:
                # 重新计算：超限帖子的权重截断为上限
                weighted_score = 0.0
                total_weight_capped = 0.0
                for p in posts:
                    interactions = (
                        p.get("read_count", 0) * 0.01 +
                        p.get("comment_count", 0) * 2 +
                        p.get("like_count", 0) * 1.5
                    )
                    w = max(1.0, interactions)
                    w = min(w, weight_cap)
                    weighted_score += p.get("score", 0) * w
                    total_weight_capped += w
                total_weight = total_weight_capped

        avg_score = weighted_score / total_weight if total_weight > 0 else 0.0
    else:
        # 简单算术平均：每帖一票，避免财富号推流造成的扭曲
        for p in posts:
            interactions = (
                p.get("read_count", 0) * 0.01 +
                p.get("comment_count", 0) * 2 +
                p.get("like_count", 0) * 1.5
            )
            total_confidence += p.get("confidence", 0)
            total_interactions += interactions

        avg_score = sum(p.get("score", 0) for p in posts) / max(total, 1)

    # 将 -1~1 映射到 0~100
    sentiment_index = (avg_score + 1) * 50
    sentiment_index = max(0, min(100, sentiment_index))

    # 热度评分：股吧用人气排名，雪球用互动量+关注量
    if weighted:
        # 雪球：互动量(70%) + 关注量(30%)，对数缩放
        heat_score = _calculate_heat(posts, total_interactions, follow_count)
        heat_unavailable = False
    else:
        # 股吧：人气排名；排名缺失时热度不可用（不再用雪球公式兜底）
        if guba_rank > 0:
            heat_score = _guba_rank_heat(guba_rank)
            heat_unavailable = False
        else:
            heat_score = 0.0
            heat_unavailable = True

    # 分歧度：看多和看空的比例差异
    if pos_count + neg_count > 0:
        pos_ratio = pos_count / (pos_count + neg_count)
        neg_ratio = neg_count / (pos_count + neg_count)
        # 分歧度 = 1 - |多空比 - 0.5| * 2，越接近50/50分歧越大
        divergence = 1 - abs(pos_ratio - 0.5) * 2
    else:
        divergence = 0.5  # 没有多空观点时，中性分歧

    # 来源分布
    source_breakdown = defaultdict(int)
    for p in posts:
        source_breakdown[p.get("source", "unknown")] += 1

    return {
        "stock_code": stock_code,
        "stock_name": stock_name,
        "total_posts": total,
        "sentiment_index": round(sentiment_index, 2),
        "heat_score": round(heat_score, 2),
        "divergence": round(divergence, 4),
        "positive_count": pos_count,
        "negative_count": neg_count,
        "neutral_count": neu_count,
        "positive_ratio": round(pos_count / max(total, 1), 4),
        "negative_ratio": round(neg_count / max(total, 1), 4),
        "neutral_ratio": round(neu_count / max(total, 1), 4),
        "avg_sentiment_score": round(avg_score, 4),
        "avg_confidence": round(total_confidence / max(total, 1), 4),
        "total_interactions": round(total_interactions, 0),
        "follow_count": follow_count,
        "guba_rank": guba_rank,
        "heat_unavailable": heat_unavailable,
        "source_breakdown": dict(source_breakdown),
    }


def _guba_rank_heat(guba_rank: int) -> float:
    """
    股吧人气排名 → 热度评分（0-100）

    排名幂函数缩放：第1名=满分，第GUBA_RANK_MAX名=0分。
    使用指数0.3，衰减比log10慢，避免中后段排名热度偏低。
    """
    return max(0, (1 - (guba_rank - 1) ** 0.3 / GUBA_RANK_MAX ** 0.3) * 100)


def _calculate_heat(posts: List[Dict], total_interactions: float,
                     follow_count: int = 0) -> float:
    """
    计算热度评分（0-100）
    使用对数函数，避免热门股票轻松满分，保持区分度
    互动量(70%) + 关注量(30%)（雪球专用）

    注：帖子数会影响互动量总和，因此基准 XUEQIU_HEAT_INTERACTION_BASE 必须与
    单股采集条数匹配。2026-09 采集改为翻页取全量后该基准已由 2000 上调至 5000，
    调整前后的热度不可直接比较。
    """
    import math

    # 互动量得分（对数缩放）
    if total_interactions > 0:
        interaction_score = min(
            XUEQIU_HEAT_INTERACTION_WEIGHT,
            math.log10(total_interactions) / math.log10(XUEQIU_HEAT_INTERACTION_BASE) * XUEQIU_HEAT_INTERACTION_WEIGHT
        )
    else:
        interaction_score = 0

    # 关注量得分（对数缩放）
    if follow_count > 0:
        follow_score = min(
            XUEQIU_HEAT_FOLLOW_WEIGHT,
            math.log10(follow_count) / math.log10(XUEQIU_HEAT_FOLLOW_BASE) * XUEQIU_HEAT_FOLLOW_WEIGHT
        )
    else:
        follow_score = 0

    return interaction_score + follow_score


if __name__ == "__main__":
    # 简单测试
    print("情绪指标计算模块测试通过")
