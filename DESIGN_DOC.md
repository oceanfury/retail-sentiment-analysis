# 散户情绪分析系统 — 详细设计文档

> **版本**：v1.5 | **更新日期**：2026-12-27 | **适用项目**：Retail\_sentiment

> v1.5 变更：移除市场链路（热门股票榜单、市场级帖子采集、市场报告）、多维周期状态模型、
> 「明日操作建议 / 关键发现」两块 LLM 生成内容。系统收敛为**只采集自选股、只出一份自选股情绪报告**，
> 并新增「股吧总体热度折线图」（东方财富APP UV 指数）置于报告开头。

***

## 目录

1. [项目概述](#1-项目概述)
2. [系统架构](#2-系统架构)
3. [完整工作流程](#3-完整工作流程)
4. [数据采集模块](#4-数据采集模块)
5. [情绪分析引擎](#5-情绪分析引擎)
6. [指标计算逻辑](#6-指标计算逻辑)
7. [数据存储模块](#7-数据存储模块)
8. [报告生成模块](#8-报告生成模块)
9. [自选股模块](#9-自选股模块)
10. [历史趋势模块](#10-历史趋势模块)
11. [配置参数速查](#11-配置参数速查)
12. [阈值与常量速查](#12-阈值与常量速查)
13. [定时执行模块](#13-定时执行模块)

***

## 1. 项目概述

### 1.1 目标

采集东方财富股吧和雪球两大散户聚集平台的自选股讨论数据，用 Deepseek 大模型进行情绪分析，
计算每只自选股的情绪指数、热度评分和分歧度，最终生成一份自选股情绪报告（开头为股吧总体热度折线图），
辅助判断散户情绪走向。

### 1.2 核心特点

- **双平台独立**：股吧和雪球分别采集、独立计算

- **大模型情绪分析**：自选股使用 Deepseek 大模型（语义准），未配置 API Key 时回退词典法

- **当日帖子过滤**：只分析当天发布的帖子，避免历史数据干扰

- **增量采集**：支持一天内多次运行，帖子自动去重合并

- **三类热度**：
  - 股吧个股热度 = 人气排名对数缩放（排名缺失时记为「不可用」）
  - 雪球个股热度 = 互动量 70% + 关注量 30%（对数缩放）
  - 股吧总体热度 = 东方财富APP UV 指数归一化（apppc.com），报告开头画折线图

- **历史趋势**：自选股按 `{stock_code}_{source}` 180 天滚动存储，折叠趋势图展示

***

## 2. 系统架构

```
Retail_sentiment/
├── main.py                     # 主入口，编排自选股全流程
├── migrate_split_watchlist.py  # 一次性迁移：拆分自选股与市场数据文件（幂等，遗留）
├── run_daily.ps1                # 定时运行脚本（交易日历判断 + 日志记录）
├── manage_schedule.ps1          # 计划任务管理（创建/删除/查看/测试）
├── config/
│   ├── settings.py             # 全局配置（路径、数量、延迟、Cookie，gitignore）
│   ├── settings_sample.py      # 配置示例文件（复制为settings.py后填写）
│   ├── watchlist.json          # 自选股配置（gitignore）
│   ├── watchlist_sample.json   # 自选股示例文件（复制为watchlist.json后修改）
│   ├── holidays.json           # A股休市日配置（节假日 + 调休补班日）
│   └── sentiment_dict.json     # 情感词典
├── collectors/
│   ├── guba_crawler.py         # 股吧帖子采集（含人气排名）
│   ├── xueqiu_crawler.py       # 雪球帖子采集
│   ├── market_heat.py          # 东方财富APP UV指数采集（股吧总体热度）
│   ├── kline_fetcher.py        # 腾讯财经日K线采集（前复权，K线+成交量副图）
│   └── price_fetcher.py        # 腾讯财经API股价获取（补充缺失股价）
├── analysis/
│   ├── sentiment.py            # 情绪分析引擎（词典法，LLM未配置时兜底）
│   ├── llm_sentiment.py        # Deepseek 大模型情绪分析（自选股用）
│   └── metrics.py              # 指标计算（个股）
├── storage/
│   └── data_store.py           # 数据读写（JSON / 自选股历史 / 大盘热度）
├── report/
│   ├── report_generator.py     # 报告渲染（自选股报告）
│   └── templates/
│       ├── watchlist_report.html   # 自选股报告模板（总体热度折线图 + 雪球段 + 股吧段）
│       ├── echarts.min.js      # ECharts 5.4.3（随报告分发，不走 CDN）
│       └── logo_hunshifan_v4.jpg   # 报告 Logo
├── browsers/                   # Playwright Chromium（平台相关）
├── logs/                        # 定时任务日志（schedule_YYYYMMDD.log）
└── data/
    ├── raw/                    # 原始数据 + 聚合数据 + 历史
    └── reports/                # 生成的 HTML 报告
```

### 2.1 技术栈

| 层       | 技术                                              |
| ------- | ----------------------------------------------- |
| 数据采集    | Playwright（无头 Chromium）+ curl\_cffi（东方财富行情 API）+ 腾讯财经API（股价补充） |
| HTML 解析 | BeautifulSoup4 + lxml                           |
| 情绪分析    | Deepseek 大模型（批量并发），未配置时回退自建情感词典 + 规则匹配      |
| 指标计算    | 纯 Python 加权/简单平均 + 对数缩放                         |
| 数据存储    | JSON                                            |
| 报告渲染    | Jinja2 模板引擎 + ECharts 图表                        |

***

## 3. 完整工作流程

### 3.1 全量运行流程（`python main.py`）

只有一条自选股链路。编排顺序：采集 → 刷大盘热度 → 补股价 → 出报告。

```
┌─────────────────────────────────────────────────────┐
│  阶段 A: 采集  collect_watchlist_data()               │
│  ├─ 读 config/watchlist.json                         │
│  ├─ Step 1: 股吧自选股 → fetch_guba_posts(target_date=, fetch_rank=)│
│  ├─ Step 2: 雪球自选股 → fetch_xueqiu_posts(target_date=)│
│  ├─ Step 3: analyze_posts_with_llm() → Deepseek 大模型 │
│  ├─ Step 4: 增量合并（load_raw_posts_json, source=*_wl）│
│  ├─ Step 5: calculate_stock_metrics() → 个股指标       │
│  └─ Step 6: 落盘                                      │
│      ├─ {source}_wl_data_{date}.json                  │
│      ├─ {source}_wl_raw_posts_{date}.json             │
│      └─ save_watchlist_history() → 趋势图数据源         │
├─────────────────────────────────────────────────────┤
│  阶段 B: 刷新大盘热度  _refresh_market_heat()          │
│  ├─ fetch_uv_history(90) → apppc.com UV 指数          │
│  └─ save_market_heat() → market_heat.json（自我回填）  │
├─────────────────────────────────────────────────────┤
│  阶段 C: 补股价  _fill_watchlist_prices()             │
│  └─ 用雪球侧 / 腾讯API 补齐股吧自选股缺失的股价/涨跌幅    │
├─────────────────────────────────────────────────────┤
│  阶段 D: 出报告  generate_watchlist_report()          │
│  └─ watchlist_report_{date}.html                      │
└─────────────────────────────────────────────────────┘
```

`--collect-only` 只跑阶段 A（不刷新大盘热度、不补股价、不出报告）；
`--report-only` 只跑阶段 C + D（从已保存数据出报告，不重新抓取）。

### 3.2 命令行参数

| 参数                 | 默认值   | 说明                                                    |
| ------------------ | ----- | ----------------------------------------------------- |
| `--guba-pages`     | 5     | 股吧每只股票抓取页数                                            |
| `--xueqiu-count`   | 30    | 雪球每只股票目标帖子数上限                                         |
| `--skip-guba`      | False | 跳过股吧采集                                                |
| `--skip-xueqiu`    | False | 跳过雪球采集                                                |
| `--collect-only`   | False | 仅采集数据不生成报告                                            |
| `--report-only`    | False | 仅从已保存数据生成报告                                           |
| `--date`           | 当天    | 目标日期 YYYYMMDD。采集时=按该日期补采自选股；`--report-only` 时=读哪天的数据 |

`--date` 需为 8 位数字；目标日距今超过 `MAX_BACKFILL_DAYS`（默认 7）天时告警。

**典型用法**：

```bash
# 全量运行（采集 + 出报告）
python main.py

# 白天增量采集（不生成报告，可多次运行）
python main.py --collect-only

# 收盘后仅生成报告（用白天采集的数据）
python main.py --report-only

# 重跑某天的报告
python main.py --report-only --date 20260903

# 补采某天的自选股
python main.py --date 20260930
python main.py --report-only --date 20260930
```

### 3.3 按日期补采

股吧人气排名、大盘 UV 指数**都是实时接口**，错过了就补不回来；自选股帖子能按日期回溯。
补采由三道锁共同保证数据不会串日：

1. **过滤**：爬虫只保留 `publish_time[:10] == target_date` 的帖子（股吧、雪球各一道）
2. **停止翻页**：
   - 当日采集——本页已无目标日帖子即停（列表按时间倒序，后面只会更旧）
   - 补采——列表顶部混着目标日之后的新帖，单页没有目标日帖子说明不了什么，
     必须等到**整页都早于目标日**才停
3. **目标条数**：补采时按**目标日**的条数计数，否则新一天的帖子会先把配额占满

补采日的字段可信度：

| 字段                | 是否可信 | 说明                                            |
| ----------------- | ---- | --------------------------------------------- |
| 情绪指数 / 多空计数 / 分歧度 | ✅    | 来自帖子文本，与日期无关                                   |
| 雪球热度              | ✅    | 公式只依赖互动量与关注量，都能从帖子/页面拿到                        |
| 股吧热度              | ❌    | 来自实时人气排名页，历史日期不存在（记为「不可用」）                    |
| 股价 / 涨跌幅           | ⚠️   | 是**抓取那一刻**的行情，不是当日收盘价。补采日之后一直休市才恰好相等           |

股吧热度必须**显式**标记为不可用（`heat_unavailable: True` 且 `heat_score = 0`）。
`analysis/metrics.py` 里股吧分支：`guba_rank <= 0` 即判「不可用」，**不再回落**到雪球那套互动量公式
（旧版会静默产出一把换了刻度的假热度）。报告里把这一列渲染成「—」，段首给出提示条，
历史折线图里存 `null` 让线段断开（而非画成 0）。

***

## 4. 数据采集模块

### 4.1 股吧帖子采集（`guba_crawler.py`）

#### 采集流程

1. 启动 Playwright 无头 Chromium（全局单例，首次调用时懒加载）
2. 注入反检测脚本（隐藏 webdriver 标识、伪造 plugins/languages）
3. 访问股吧首页获取 Cookie
4. 逐只股票访问 `https://guba.eastmoney.com/list,{code}_{page}.html`
5. 用 BeautifulSoup 解析帖子列表表格
6. **当日过滤**：只保留 `publish_time` 日期为今天的帖子
7. **智能停止**：某页无当日帖子时停止翻页（第1页除外）
8. 通过东方财富行情 API 获取实时股价和涨跌幅（curl\_cffi）
9. 访问人气排名页获取该股票的股吧人气排名（`fetch_rank=True` 时；补采跳过）

#### 系统用户过滤

发帖作者为以下类型的将被过滤：

| 规则   | 说明                                 |
| ---- | ---------------------------------- |
| 后缀匹配 | 作者名以「资讯」「新闻」「公告」「研报」「数据宝」「导读」结尾    |
| 精确匹配 | 13个已知媒体账号：东方财富网、同花顺、财联社、证券时报、界面新闻等 |

#### 返回字段

```python
{
    "source": "guba",
    "stock_code": "600519",           # 纯数字代码
    "stock_name": "贵州茅台",
    "title": "...",
    "url": "https://guba.eastmoney.com/news,xxx.html",
    "post_id": "xxx",
    "read_count": 1234,
    "comment_count": 56,
    "author": "张三",
    "publish_time": "2026-09-03 14:30:00",
    "content": "...",                  # 列表页无正文，用标题代替
    "stock_price": 1500.0,
    "change_percent": 1.02,
}
```

### 4.2 雪球帖子采集（`xueqiu_crawler.py`）

#### 采集流程

1. 启动 Playwright 无头 Chromium（全局单例）
2. 注入雪球 Cookie（`xq_a_token` + `u`）
3. 访问雪球首页获取额外 Cookie
4. 逐只股票访问 `https://xueqiu.com/S/{SH/SZ+代码}`
5. **API 响应拦截**：监听 `statuses/search` 和 `symbol/search` 的 JSON 响应，作为限流时的兜底数据
6. 从页面 DOM 提取关注量、股价、涨跌幅（DOM 选择器 + 脚本标签正则双重 fallback）
7. **主动翻页**：在页面上下文内 `fetch` 讨论列表 API，按时间倒序翻页直至当日帖子采完
8. 标准化帖子数据为统一格式（翻页结果与兜底数据按 post\_id 去重）
9. **媒体/公告过滤**：过滤新闻媒体账号和公司官方公告号
10. **当日过滤**：只保留当天帖子（publish\_time 未知帖保留）

#### 采样顺序与限流控制

雪球对同一 IP 的讨论列表接口限流，实测**约 4 次请求 / 30 秒**，超限返回 HTTP 400 或 WAF 挑战页，约 32 秒后自动恢复。限流按 IP 判定，重建浏览器上下文无法绕过。因此：

| 机制      | 说明                                                     |
| ------- | ------------------------------------------------------ |
| 统一排队    | 所有请求（含页面导航自身发出的 XHR）都经 `_wait_for_slot()` 节流       |
| 自适应放慢   | 一旦命中限流，全局请求间隔乘 `XUEQIU_RATE_LIMIT_SLOWDOWN`（上限封顶）    |
| 有界重试    | 单页命中限流最多重试 `XUEQIU_MAX_RATE_LIMIT_RETRIES` 次，等待需大于 32 秒恢复窗 |
| 时间预算    | `XUEQIU_COLLECT_TIME_BUDGET` 耗尽时**停止翻页而非跳过股票**，导航兜底数据仍在  |
| 采集状态    | 每只股票记录 ok / partial / rate\_limited / error 等状态，落盘并在报告中标示 |

> 讨论列表接口必须走 `www.xueqiu.com`：不带 `www` 的 `xueqiu.com` 会被阿里云 WAF 无条件拦截，返回 200 + 挑战页而非 JSON，与限流无关。

#### 翻页停止条件

列表按时间倒序返回，因此以「**本页已无当日帖子**」为主判据，配合目标条数上限与翻页次数上限。不使用「本页条数不足一页」判断结束——实测服务端会返回少于请求条数的页（如某股 page1 仅 19 条却横跨 40 天），该判据会提前截断当日数据。单页条数上限为 20，传更大的 `count` 也只返回 20 条。

#### 媒体/公告过滤规则

| 规则    | 说明                          |
| ----- | --------------------------- |
| 媒体账号  | 证券日报、新浪财经、华尔街见闻等已知媒体账号      |
| 公司公告号 | `公司名(SH/SZ+6位代码)` 格式的官方公告账号 |

#### 返回字段

```python
{
    "source": "xueqiu",
    "stock_code": "SH600519",         # 带交易所前缀
    "stock_name": "贵州茅台",
    "post_id": "xxx",
    "title": "...",
    "content": "...",
    "author": "张三",
    "author_followers": 1234,
    "publish_time": "2026-09-03 14:30:00",
    "read_count": 1234,
    "comment_count": 56,
    "like_count": 78,
    "retweet_count": 12,
    "url": "https://xueqiu.com/...",
    "stock_followers": 12345,          # 股票关注量
    "stock_price": 1500.0,
    "change_percent": 1.02,
}
```

### 4.3 反爬策略对比

| 策略     | 股吧                        | 雪球                     |
| ------ | ------------------------- | ---------------------- |
| 无头浏览器  | Playwright Chromium       | Playwright Chromium    |
| Cookie | 自动获取                      | 手动注入（xq\_a\_token + u） |
| 反检测    | webdriver 隐藏 + plugins 伪造 | 同左                     |
| 数据获取   | HTML 解析                   | API 响应拦截 + DOM 提取      |
| 请求间隔   | 1.5 秒                     | 8 秒（限流约 4 次/30 秒）       |
| 智能停止   | 当页无当日帖子时停止                | 当页无当日帖子时停止              |

### 4.4 增量合并机制

一天内可多次运行采集（`--collect-only`），帖子自动去重：

1. 加载当天已有帖子 JSON（`guba_wl_raw_posts_{date}.json`）
2. 按 `post_id` → `url` → `stock_code + title + publish_time` 三级去重
3. 追加新帖子后重新保存
4. 两路独立：`guba_wl`（股吧自选股）、`xueqiu_wl`（雪球自选股）

### 4.5 股价补充机制（`price_fetcher.py` + `_fill_watchlist_prices`）

股吧自选股的股价来自股吧爬虫的东方财富行情 API，该接口偶发失败会返回 0，导致报告「股吧自选股」段股价显示「—」。
系统通过 `_fill_watchlist_prices()` 在**每次出报告前**（正常流程与 `--report-only` 都调用）补齐：

| 优先级 | 来源 | 说明 |
| --- | --- | --- |
| 1 | 雪球自选股数据 | 从同日雪球采集的 `watchlist_metrics` 中取 `stock_price` / `change_percent` |
| 2 | 腾讯财经API | 调用 `https://qt.gtimg.cn/q={prefix}{code}` 实时获取 |

补充后通过 `save_daily_data()` 持久化到 `guba_wl_data_{date}.json`，后续 `--report-only` 无需再次补充。

### 4.6 日K线采集（`kline_fetcher.py`）

个股折叠图叠加 K 线 + 成交量副图，数据来自腾讯财经日K接口（前复权）：

- **接口**：`https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sh|sz}{code},day,,,250,qfq`
- **返回**：`data.{symbol}.qfqday`，每行 `[日期, 开盘, 收盘, 最高, 最低, 成交量]`；优先前复权（`qfqday`），无则回退不复权（`day`）
- **拉取**：每个自选股 250 个交易日（约一年），在出报告前由 `_refresh_kline()` 统一拉取
- **存储**：`kline.json`，key = 6 位代码，按日期去重合并，每个代码最多保留 300 个交易日

> K线是股票自身价格、与平台无关，因此每个代码只存一份，雪球段与股吧段图表共用同一份。
> `--collect-only` 不拉K线；`--report-only` 用已存的 `kline.json`，缺失则图表降级为纯趋势线。

***

## 5. 情绪分析引擎

### 5.1 概述

`analysis/sentiment.py` 中的 `SentimentAnalyzer` 类负责对每篇帖子进行情感打分，采用**自建词典 + 规则匹配**方式，
作为 Deepseek 未配置/调用失败时的兜底。

### 5.2 情感词典结构（`config/sentiment_dict.json`）

| 键                   | 类型                     | 说明         | 示例                    |
| ------------------- | ---------------------- | ---------- | --------------------- |
| `positive_words`    | List\[str]             | 正向词        | 大涨、涨停、加仓、利好           |
| `negative_words`    | List\[str]             | 负向词        | 大跌、跌停、割肉、利空           |
| `neutral_words`     | List\[str]             | 中性词        | 关注、观望、震荡              |
| `ambiguous_words`   | Dict\[str, List\[str]] | 歧义词→负面上下文词 | "抄底" → \["割","亏","套"] |
| `intensifier_words` | Dict\[str, float]      | 程度增强词→倍数   | "极其": 1.8, "特别": 1.5  |
| `negation_words`    | List\[str]             | 否定词        | 不、没有、绝非               |
| `degree_words`      | Dict\[str, float]      | 程度词→倍数     | "超级": 1.5, "稍微": 0.7  |
| `info_patterns`     | List\[str]             | 信息帖模式      | 资金流向、龙虎榜              |
| `ad_patterns`       | List\[str]             | 广告帖模式      | 加群、扫码、带单              |
| `question_patterns` | List\[str]             | 疑问句模式      | ？、吗、呢                 |

### 5.3 单帖打分流程

```
输入: 帖子文本（title + content）
  │
  ├─ 1. 分句: 按句号/感叹号/问号/换行拆分
  │
  ├─ 2. 逐句匹配情感词（长词优先）
  │     ├─ 正向词: 检查前缀修饰词（否定词/程度词）
  │     │    ├─ 有否定词 → 翻转为负向 (modifier = -0.8 × degree)
  │     │    └─ 有程度词 → 放大/缩小 (modifier = degree)
  │     ├─ 负向词: 同上，方向相反
  │     └─ 歧义词: 检查前后8字符是否有负面上下文词
  │          ├─ 有负面上下文 → 计为负向 (0.1 × count)
  │          └─ 无负面上下文 → 计为正向 (0.05 × count)
  │
  ├─ 3. 汇总分数
  │     pos_score = Σ 所有正向词得分
  │     neg_score = Σ 所有负向词得分
  │     total_score = pos_score - neg_score
  │     total_intensity = |pos_score| + |neg_score|
  │
  ├─ 4. 归一化
  │     normalized = total_score / (total_intensity + 0.5)
  │     裁剪到 [-1.0, 1.0]
  │
  ├─ 5. 特殊规则修正
  │     ├─ 价格预测 ("到XX元") → pos_score += 0.3, score ≥ 0.3
  │     ├─ 信息帖 → score × 0.1（强制接近中性）
  │     └─ 广告帖 → score = 0.0（强制中性）
  │
  ├─ 6. 分类
  │     score > 0.2  → "positive"
  │     score < -0.2 → "negative"
  │     其他         → "neutral"
  │
  └─ 7. 置信度
        confidence = min(1.0, total_intensity × 0.3 + word_count × 0.1)
        疑问帖 × 0.5, 信息帖/广告帖 × 0.3
```

### 5.4 修饰词检测逻辑

取目标词前 5 个字符作为 prefix，检查：

1. **标点隔断**：prefix 末尾 2 字符有逗号/句号等 → 无修饰
2. **否定词**：prefix 中存在否定词（不、没有、绝非） → `modifier = -0.8 × degree_modifier`
3. **程度词**：prefix 中存在程度词 → `modifier = degree_value`
4. **增强词**：prefix 中存在增强词 → `modifier *= intensifier_value`

最终：有否定 → 翻转方向；有程度/增强 → 放大/缩小。

### 5.5 Deepseek 大模型情绪分析（自选股专用）

`analysis/llm_sentiment.py` 中的 `analyze_posts_with_llm()` 函数对自选股帖子使用 Deepseek 大模型进行情绪分类，替代词典法。

#### 设计动机

- 词典法对复杂语义帖子容易误判（如"跌到XX我买"是看多、"清仓了后面会涨"是看多）
- 自选股帖子数量少（每只约 3-50 条），LLM 调用成本可控
- 大模型能理解上下文、反讽、隐含情绪，准确率更高

#### 调用流程

1. 帖子分批（`LLM_BATCH_SIZE=20` 条/批）
2. 构建批量 prompt（含判断规则和注意事项，如"跌到XX我买"是看多）
3. 多线程并发调用 Deepseek API（`LLM_CONCURRENCY=3` 路并发）
4. 解析 JSON 返回，映射为与词典法兼容的格式
5. 失败时自动重试（`LLM_MAX_RETRIES=3`，指数退避）
6. 全部失败时回退到词典法（`get_sentiment_analyzer`）

#### 返回格式（与词典法兼容）

```python
{
    "sentiment": "positive/negative/neutral",
    "score": 0.8,          # [-1, 1]
    "confidence": 0.8,
    "positive_count": 1,   # 1 if positive else 0
    "negative_count": 1,   # 1 if negative else 0
    "positive_words": [],  # 空列表（LLM不返回词）
    "negative_words": [],
}
```

***

## 6. 指标计算逻辑

### 6.1 个股情绪指数

#### 权重计算（互动量）

```python
interactions = read_count × 0.01 + comment_count × 2 + like_count × 1.5
weight = max(1.0, interactions)
```

> 雪球帖子有 `read_count`、`comment_count`、`like_count`；股吧帖子有 `read_count`、`comment_count`，无 `like_count`。

#### 加权平均模式（雪球，`weighted=True`）

```
weighted_score = Σ(score_i × weight_i) / Σ(weight_i)
```

**权重上限**：单条帖子权重不超过总权重的 10%，超限部分截断重新计算。

#### 简单平均模式（股吧，`weighted=False`）

```
avg_score = Σ(score_i) / N
```

> 股吧采用简单平均的原因：股吧中财富号帖子有平台流量倾斜，互动量异常高，加权会导致情绪被少数帖子扭曲。雪球用户更专业，互动量更能反映真实关注度。

#### 情绪指数映射

```
sentiment_index = (avg_score + 1) × 50
sentiment_index = clamp(0, 100)
```

将 `[-1, 1]` 线性映射到 `[0, 100]`：50 为中性，>50 偏多，<50 偏空。

### 6.2 热度评分

#### 股吧个股热度（对数缩放人气排名）

```
heat_score = max(0, (1 - (guba_rank - 1)^0.3 / GUBA_RANK_MAX^0.3) × 100)
```

- 幂函数缩放（指数0.3）：比log10衰减更平缓，避免中后段排名热度偏低
- 第1名=100分，第20名≈82分，第100名≈70分，第500名≈51分
- `GUBA_RANK_MAX = 5500`（基准总股票数）

> 排名从股吧人气排名页获取；**排名缺失（`guba_rank <= 0`）时热度记为不可用**（`heat_unavailable=True`、`heat_score=0`），
> 报告显示「—」，历史折线图存 `null` 断线。不再回落到雪球互动量公式。

#### 雪球个股热度（互动量70% + 关注量30%）

```
interaction_score = log10(total_interactions) / log10(5000) × 70    # 满分70
follow_score = log10(follow_count) / log10(500000) × 30             # 满分30
heat_score = interaction_score + follow_score
```

- 互动量基准 5000，关注量基准 500000

- 互动量权重70%，关注量权重30%，对数缩放

- `total_interactions` = 所有帖子的互动量总和

> 权重 70/30：互动量代表当日讨论活跃度，关注量代表长期关注度。互动量权重更高，使热度能反映每日讨论变化。
> 关注量基准 50万：避免关注量主导热度。
> 移除了帖子数权重，因为帖子数由采集上限决定，区分度不足。

### 6.3 分歧度

```
if positive_count + negative_count > 0:
    pos_ratio = positive_count / (positive_count + negative_count)
    divergence = 1 - |pos_ratio - 0.5| × 2
else:
    divergence = 0.5
```

- 范围 `[0, 1]`

- 0 = 完全一致（全部看多或全部看空）

- 0.5 = 最分歧（50/50 多空对半）

- 只统计 positive 和 negative 帖子，neutral 不参与

### 6.4 股吧总体热度（东方财富APP UV 指数）

由于股吧个股热度基于排名，仅反映相对名次，引入**东方财富APP的UV指数**作为大盘热度的外部基准，
画在自选股报告开头的折线图上。

> 东方财富APP是绝大多数用户访问股吧的入口，APP的UV（独立访客数）与股吧讨论热度高度正相关。

#### 数据来源

- **接口**：`https://www.apppc.com/index.php?m=content&c=index&a=getLastDatas&id=3Eves1NRcX10yZ&dataTypeName=90`

- **字段**：UV指数（移动独立访客数，单位：万）位于 `ydata`，对应日期位于 `xdata`，两数组按下标一一对应

- **历史**：一次返回整段时序；`dataTypeName` 即天数，可选 1/7/30/90/180/360，默认取 90 天

#### 归一化公式

```
overall_heat = (uv_index - UV_LOW) / (UV_HIGH - UV_LOW) × 100
overall_heat = clamp(0, 100)
```

- `UV_LOW = 5000`（万）→ 0 分，`UV_HIGH = 9000`（万）→ 100 分

> 配置项在 `config/settings.py`：`MARKET_HEAT_UV_LOW`、`MARKET_HEAT_UV_HIGH`

#### 数据滞后处理

apppc.com 数据存在**较长时间滞后**（滞后天数随数据源变动，不固定）。处理策略：

| 日期类型     | 处理方式       | 标记                      |
| -------- | ---------- | ----------------------- |
| 有真实数据的日期 | 直接使用       | `is_provisional: false` |
| 滞后期内的日期  | 用最近一周平均值填充 | `is_provisional: true`  |

`market_heat.json` 由 `save_market_heat()` 合并维护：**真实值优先于临时值**，所以这份文件是自我修复的——
每次运行都会把新公布的真实 UV 补进去，临时值被覆盖。

#### 报告展示

折线图拆两条序列：**真实值（实线）+ 临时估算值（灰色虚线）**，图下标注数据来源。
临时值只是占位，真实 UV 公布后下次运行即自动回填为实线。

### 6.5 平台差异对照

| 维度    | 股吧        | 雪球              |
| ----- | --------- | --------------- |
| 情绪计算  | 简单算术平均    | 互动量加权平均         |
| 热度来源  | 人气排名对数缩放  | 互动量70% + 关注量30% |
| 权重限制  | 无（每帖一票）   | 单帖 ≤ 总权重10%     |
| 用户画像  | 散户为主      | 偏专业投资者          |
| 帖子数特征 | 较多（几十到几百） | 较少（\~10条/股）     |

***

## 7. 数据存储模块

### 7.1 文件命名规则

所有数据文件存于 `data/raw/`，只有自选股口径（`_wl_`）：

| 文件名模式                             | 用途               | 写入时机 |
| --------------------------------- | ---------------- | ---- |
| `guba_wl_data_{date}.json`        | 股吧自选股聚合数据       | 阶段 A |
| `xueqiu_wl_data_{date}.json`      | 雪球自选股聚合数据       | 阶段 A |
| `guba_wl_raw_posts_{date}.json`   | 股吧自选股原始帖子（增量合并用） | 阶段 A |
| `xueqiu_wl_raw_posts_{date}.json` | 雪球自选股原始帖子（增量合并用） | 阶段 A |
| `xueqiu_wl_collect_status_{date}.json` | 雪球自选股采集状态     | 阶段 A |
| `market_heat.json`                | 东方财富APP UV指数历史（180天） | 阶段 B |
| `kline.json`                      | 自选股日K线（前复权，250交易日/只） | 阶段 B |
| `watchlist_history.json`          | 自选股历史快照（180天）    | 阶段 A |

`load_watchlist_data(date, source)` 读取 `{source}_wl_data_{date}.json`；文件不存在时
**回落到** `{source}_data_{date}.json` 的 `watchlist_metrics` 键，保证拆分前的历史日期也能出报告。
一次性迁移脚本 `migrate_split_watchlist.py` 把旧混合文件正式拆开（幂等，可重复运行）。

报告文件存于 `data/reports/`：

| 文件名模式                       | 用途     |
| --------------------------- | ------ |
| `watchlist_report_{date}.html` | 自选股情绪报告（总体热度折线图 + 雪球段 + 股吧段） |

### 7.2 聚合数据 JSON 结构

自选股聚合文件（`{source}_wl_data_{date}.json`）：

```json
{
  "_meta": {"generated_at": "...", "date": "20260930", "version": "1.0"},
  "watchlist_metrics": [
    {
      "stock_code": "600031",
      "stock_name": "三一重工",
      "sentiment_index": 62.5,
      "heat_score": 40.0,
      "heat_unavailable": false,
      "divergence": 0.2,
      "total_posts": 3,
      "positive_count": 2, "negative_count": 0, "neutral_count": 1,
      "stock_price": 20.10,
      "change_percent": 2.39,
      "guba_posts": 3, "xueqiu_posts": 0,
      "guba_rank": 876,
      "follow_count": 0,
      "total_interactions": 0,
      "collect_status": "", "collect_status_text": "",
      "backfill": false
    }
  ],
  "collect_status": {},
  "backfill": false
}
```

- `heat_unavailable`：股吧排名缺失（补采日或抓取失败）时为 `true`
- `backfill`：该文件是否为按日期补采生成
- `guba_rank` / `follow_count` / `total_interactions`：热度重算（`--report-only` 的 `_recalc_heat_scores`）所需原始字段

`watchlist_history.json` 按 `{stock_code}_{source}` 分 key，每条存 `date / sentiment / heat / divergence / post_count / source`；
`heat` 在股吧热度不可用时为 `null`。

***

## 8. 报告生成模块

### 8.1 生成流程（`report_generator.py`）

1. 读双平台的自选股指标（`guba_wl_data` / `xueqiu_wl_data`）
2. 各自构造模板数据 `_build_watchlist_data(metrics, source)`（含 180 天历史序列，供折叠趋势图）
3. 构建股吧总体热度折线图数据 `_build_overall_heat_series()`（读 `market_heat.json`，拆真实值/临时值两条序列）
4. 渲染 `watchlist_report.html`，输出 `data/reports/watchlist_report_{date}.html`
5. 复制静态资源 `_copy_static_assets()`（`echarts.min.js` 与 Logo 到报告同目录，离线可开）

### 8.2 报告内容模块

| 模块        | 数据来源                     | 说明                                |
| --------- | ------------------------ | --------------------------------- |
| ① 股吧总体热度折线图 | `market_heat.json`（apppc.com UV指数） | 实线=真实值，灰虚线=临时估算值 |
| ② 雪球自选股情绪 | 雪球 `watchlist_metrics`   | 股价/涨跌幅/情绪/热度/分歧度/多空帖数，点击展开 180 天趋势图（叠加 K线 + 成交量副图） |
| ③ 股吧自选股情绪 | 股吧 `watchlist_metrics`   | 同上，热度来自股吧人气排名                     |

个股折叠图是**双轴图**：左轴 0-100 画情绪/热度/分歧度三条线，右轴画 K 线（`candlestick`，红涨绿跌），
底部再叠一块成交量副图。K线按「情绪历史日期」对齐——K线缺失的日期（节假日/停牌/今日尚未收盘）用 `'-'` 占位，
ECharts 视其为空（折线断线、K线留白）。

> **图表库不走 CDN**：ECharts 由生成器随报告分发（`echarts.min.js` 与 HTML 同目录）。
> 曾用 `cdn.bootcdn.net`，该域名会「TCP 连上但永不返回数据」，作为 `<head>` 里的同步脚本
> 会一直阻塞解析，最终 `echarts` 未定义导致所有图表空白。模板里用 `HAS_ECHARTS` 兜底：
> 库缺失时在图表区域显示提示文案，且不影响自选股折叠交互。

两段的 DOM id 都带平台前缀（`wl-chart-xueqiu-1` / `wl-chart-guba-1`），避免同页两张图 id 撞车。

### 8.3 补采日的渲染

补采日股吧热度不可用（见 §3.3），报告把热度列渲染成「—」并在该段顶部显示提示条。
`_build_watchlist_data` 会把 `heat_unavailable` 透传给模板，模板据此分支——
不能用 `{{ '%.1f' % x if x else '—' }}` 判断，因为**真的 0 分热度也是 falsy**。
历史折线图里 `heat` 为 `null`，ECharts 默认 `connectNulls: false` 会让线段在缺口处断开。

***

## 9. 自选股模块

### 9.1 配置

编辑 `config/watchlist.json`：

```json
[
  {"code": "600298", "name": "安琪酵母", "symbol": "600298"},
  {"code": "600031", "name": "三一重工", "symbol": "600031"}
]
```

- `code`：纯数字代码

- `symbol`：股吧用的 symbol（与 code 相同）

- 雪球使用时自动加交易所前缀（6开头→SH，0/3开头→SZ）

### 9.2 处理逻辑

1. 从 `watchlist.json` 加载自选股列表
2. 分股吧/雪球两个独立阶段采集
3. **自选股使用 Deepseek 大模型分析帖子情绪**（未配置回退词典法）
4. 每只自选股独立计算指标（股吧简单平均 + 排名热度，雪球加权 + 互动量/关注量热度）
5. 历史数据按 `{stock_code}_{source}` 独立存储
6. 报告中独立展示，含股价、涨跌幅、情绪、热度、分歧度、多空分布
7. 无帖子的自选股也会显示（情绪默认50，热度默认0），雪球段用采集状态区分「真没人讨论」与「被限流」
8. 自选股数据独立存于 `{source}_wl_data_{date}.json`，生成 `watchlist_report_{date}.html`

### 9.3 平台隔离

自选股在股吧和雪球两段中**独立展示**：

- 数据来源隔离
- 情绪算法隔离（股吧简单平均 vs 雪球加权）
- 热度算法隔离（排名 vs 互动量70%+关注量30%）
- 历史存储隔离（`watchlist_history.json` 按 source 分 key）

***

## 10. 历史趋势模块

### 10.1 自选股历史（`watchlist_history.json`）

```json
{
  "600031_guba": [
    {"date": "20260901", "sentiment": 60.0, "heat": 40.0, "divergence": 0.2, "post_count": 3, "source": "guba"}
  ],
  "600031_xueqiu": [...]
}
```

- 按 `{stock_code}_{source}` 分 key

- 每只每平台最多 180 条（180 天滚动窗口）

- `heat` 在股吧热度不可用时为 `null`（折线断线，而非画成 0）

- 报告中点击自选股展开时渲染 ECharts 三线趋势图（情绪 / 热度 / 分歧度）

### 10.2 趋势图

折叠趋势图取最近 180 天数据渲染。当前数据不足时趋势图只有少量点，会随每日运行逐步完善。

***

## 11. 配置参数速查

### 11.1 路径配置（`config/settings.py`）

| 参数             | 默认值                | 说明     |
| -------------- | ------------------ | ------ |
| `BASE_DIR`     | 项目根目录              | 自动推导   |
| `DATA_DIR`     | `BASE_DIR/data`    | 数据目录   |
| `RAW_DATA_DIR` | `DATA_DIR/raw`     | 原始数据目录 |
| `REPORT_DIR`   | `DATA_DIR/reports` | 报告输出目录 |

### 11.2 采集配置

| 参数                      | 默认值              | 说明                          |
| ----------------------- | ---------------- | --------------------------- |
| `GUBA_PAGE_COUNT`       | 5                | 股吧每只股票抓取页数                  |
| `GUBA_REQUEST_DELAY`    | 1.5 秒            | 股吧请求间隔                      |
| `GUBA_RANK_MAX`         | 5500             | 股吧人气排名总数基准                  |
| `XUEQIU_COOKIE`         | —                | 雪球 Cookie（xq\_a\_token + u） |
| `XUEQIU_POST_COUNT`     | 30               | 雪球每只股票目标帖子数上限（翻页达到即提前停止）    |
| `XUEQIU_PAGE_SIZE`      | 20               | 服务端单页硬上限，传更大也只返回 20 条        |
| `XUEQIU_MAX_PAGES`      | 2                | 自选股单只翻页上限                    |
| `XUEQIU_BACKFILL_MAX_PAGES` | 6            | 按日期补采时的翻页上限（翻过目标日会提前停止）      |
| `MAX_BACKFILL_DAYS`     | 7                | 补采目标日距今超过此天数时告警              |
| `XUEQIU_MIN_REQUEST_INTERVAL` | 8.0 秒     | 雪球最小请求间隔（限流约 4 次 / 30 秒）     |
| `XUEQIU_RATE_LIMIT_MAX_REQUESTS` | 4       | 限流窗口内允许的请求数                  |
| `XUEQIU_RATE_LIMIT_WINDOW` | 30.0 秒       | 限流滑动窗口                       |
| `XUEQIU_RATE_LIMIT_RETRY_WAIT` | 35.0 秒  | 命中限流后的重试等待（需大于 32 秒恢复窗）     |
| `XUEQIU_MAX_RATE_LIMIT_RETRIES` | 2       | 单页最大重试次数                     |
| `XUEQIU_RATE_LIMIT_SLOWDOWN` | 1.5        | 命中限流后全局放慢倍数                  |
| `XUEQIU_MAX_REQUEST_INTERVAL` | 20.0 秒   | 放慢后的间隔上限                     |
| `XUEQIU_COLLECT_TIME_BUDGET` | 1200.0 秒   | 雪球采集阶段墙钟预算，耗尽则停止翻页           |
| `XUEQIU_PAGE_RENDER_WAIT` | 5.0 秒          | 个股页导航后等待渲染                   |
| `MARKET_HEAT_APP_ID`    | `3Eves1NRcX10yZ` | 东方财富APP的apppc.com ID        |
| `MARKET_HEAT_UV_LOW`    | 5000.0           | UV指数下限（=0分）                 |
| `MARKET_HEAT_UV_HIGH`   | 9000.0           | UV指数上限（=100分）               |

### 11.3 Deepseek LLM 配置

| 参数                      | 默认值                                | 说明                          |
| ----------------------- | ---------------------------------- | --------------------------- |
| `DEEPSEEK_API_KEY`      | —                                  | Deepseek API Key             |
| `DEEPSEEK_API_URL`      | `https://api.deepseek.com/v1/chat/completions` | API 地址                      |
| `DEEPSEEK_MODEL`        | `deepseek-chat`                    | 模型名                         |
| `LLM_BATCH_SIZE`        | 20                                 | 每批帖子数                      |
| `LLM_MAX_RETRIES`       | 3                                  | 最大重试次数                      |
| `LLM_REQUEST_DELAY`     | 0.5 秒                              | 批次间延迟                       |
| `LLM_CONCURRENCY`       | 3                                  | 并发批次数                       |

### 11.4 其他配置

| 参数                    | 默认值                          | 说明                   |
| --------------------- | ---------------------------- | -------------------- |
| `SENTIMENT_DICT_PATH` | `config/sentiment_dict.json` | 情感词典路径               |

***

## 12. 阈值与常量速查

### 12.1 情绪分析阈值

| 阈值        | 值            | 位置           | 说明           |
| --------- | ------------ | ------------ | ------------ |
| 正向分类      | score > 0.2  | sentiment.py | 判定为 positive |
| 负向分类      | score < -0.2 | sentiment.py | 判定为 negative |
| 信息帖系数     | × 0.1        | sentiment.py | 压制接近中性       |
| 广告帖系数     | = 0.0        | sentiment.py | 强制中性         |
| 价格预测加成    | + 0.3        | sentiment.py | "到XX元"模式     |
| 疑问帖置信度    | × 0.5        | sentiment.py | 降低置信度        |
| 信息/广告帖置信度 | × 0.3        | sentiment.py | 降低置信度        |

### 12.2 指标计算权重

| 权重             | 值       | 位置          | 说明     |
| -------------- | ------- | ----------- | ------ |
| read\_count    | × 0.01  | metrics.py  | 互动量权重  |
| comment\_count | × 2.0   | metrics.py  | 互动量权重  |
| like\_count    | × 1.5   | metrics.py  | 互动量权重  |
| 单帖权重上限         | 总权重 10% | metrics.py  | 防止单帖主导 |
| 雪球互动量基准        | 5000    | metrics.py  | 热度满分基准 |
| 雪球关注量基准        | 500000  | metrics.py  | 热度满分基准 |
| 股吧排名基准         | 5500    | settings.py | 热度对数基准 |

### 12.3 历史数据保留

| 数据      | 保留天数  | 文件                                        |
| ------- | ----- | ----------------------------------------- |
| 自选股历史   | 180 条  | watchlist\_history.json                   |
| 大盘UV热度 | 180 天 | market\_heat.json                         |
| 聚合数据    | 不自动清理 | guba\_wl\_data\_*.json / xueqiu\_wl\_data\_*.json |
| 原始帖子    | 不自动清理 | \*\_wl\_raw\_posts\_*.json                 |
| HTML 报告 | 不自动清理 | watchlist\_report\_*.html                  |

***

## 13. 定时执行模块

### 13.1 架构设计

系统通过 **Windows 任务计划程序 + PowerShell 脚本** 实现自动定时运行，无需常驻 Python 进程。

| 组件 | 文件 | 说明 |
| --- | --- | --- |
| 运行脚本 | `run_daily.ps1` | 交易日历判断 + 调用 `main.py` + 日志记录 |
| 任务管理 | `manage_schedule.ps1` | 创建/删除/查看/测试 Windows 计划任务 |
| 休市日配置 | `config/holidays.json` | 节假日 + 调休补班日，每年手动更新 |

### 13.2 每日执行计划

| 时间 | 任务名 | 模式 | 说明 |
| --- | --- | --- | --- |
| 12:00 | RetailSentiment\_CollectMidday | `--collect-only` | 午盘采集帖子（增量合并） |
| 15:30 | RetailSentiment\_CollectClose | `--collect-only` | 收盘采集帖子（增量合并） |
| 16:00 | RetailSentiment\_Report | `--report-only` | 生成自选股日报 |

> 一天内两次 `--collect-only` 利用增量合并机制，采集到更多盘中和尾盘帖子。也可简化为单次全量运行 `python main.py`。

### 13.3 交易日历判断逻辑

```
1. 检查当前日期是否在 workdays 列表（调休补班日）→ 是 → 交易日
2. 检查是否为周六/周日 → 是 → 非交易日
3. 检查是否在 holidays 列表（法定节假日）→ 是 → 非交易日
4. 否则 → 交易日
```

### 13.4 holidays.json 结构

```json
{
  "holidays": {
    "2026": ["2026-01-01", "2026-02-16", "..."]
  },
  "workdays": {
    "2026": ["2026-02-14", "2026-04-26", "..."]
  }
}
```

- `holidays`：休市日（含工作日节假日，不含周末——周末自动跳过）
- `workdays`：调休补班日（周末但开市，优先级最高）

### 13.5 日志

日志文件按日期存储在 `logs/` 目录：

| 文件 | 说明 |
| --- | --- |
| `schedule_YYYYMMDD.log` | 主日志（启动/跳过/成功/失败/耗时） |
| `stdout_YYYYMMDD.log` | Python 标准输出 |
| `stderr_YYYYMMDD.log` | Python 错误输出 |

### 13.6 管理命令

```powershell
.\manage_schedule.ps1 -Action create   # 创建3个计划任务（需管理员权限）
.\manage_schedule.ps1 -Action delete   # 删除全部任务
.\manage_schedule.ps1 -Action status   # 查看任务状态和下次运行时间
.\manage_schedule.ps1 -Action test     # 立即测试运行
```

***

> **文档结束**。如有疑问，可对照 `README.md`（快速上手）和源代码查看实现细节。
