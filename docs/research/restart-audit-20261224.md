# 个人足球研究工作台 · 重启审计

2026-12-24 · [主线快照 87f3c7f0a](https://github.com/gemini077/football-betting-oneshot/tree/87f3c7f0accedd4a5922a3487ee3043654c5d156) · [术语](../../CONTEXT.md) · [双目标决策](../adr/0001-independent-forecast-and-simulation.md)

**优先恢复赛程和赛前证据的持续采集。** 历史记录足以建立研究基线，无法证明当前模型在竞彩波胆上有稳定优势。保留冻结记录、版本选择器、赛果校验和同场比较。现行模型 recent_form_market_calibrated_poisson_v2 保持原位，其他方案先独立验证。

## 已确认的目标与边界

- 个人使用，手机和电脑私密访问，全天自动运行。初期零新增费用，任何付款须单独授权。暂不做自动实投、商业化或多用户系统。
- 以中国竞彩为决策场景。覆盖胜平负、让球胜平负、比分、总进球、半全场，首要研究波胆。国际市场提供参照。保留完整赛程、逐场判断和证据缺口，分级精选，可空选。
- 开售、跟踪、停售前和临场分别冻结。每阶段按事先约定的时间规则每场选一版，禁止挑选赛后最优版本。结果为常规时间加伤停补时。延期、取消、身份冲突、比分口径不明单独列示。
- 足球基本面、市场和 AI 分开评估，再检验融合的增量。保留无赔率基线。AI 可做信息提取、独立预测或分工研究，须能追溯原始来源、发布时间和实际取得时间，另计调用成本及延迟。缺少赛前存档的新闻不得用于正式历史评估。
- 预测按玩法和阶段列覆盖率、校准、比分 Top1/3/5、对数损失及同场市场差距。独立报告全量和精选，缺失与放弃保留在覆盖率分母。半全场需独立的进程证据，全场比分不足以推断半场。
- 单关、串关、比分组合、混合玩法分账模拟，统一初始资金、周期及结算规则。记录实际可售选项、报价时点、停售时间、组合限制、全部成本、回报、最大回撤及连续亏损。无可核验的竞彩价格或规则则仅观察。旧账本不回填。

## 一、可用性与数据连续性

[12 月 24 日刷新日志](https://github.com/gemini077/football-betting-oneshot/actions/runs/51548404255)中，请求 24 日和 25 日时来源只列出 26 日表头，日期校验拒绝了两份输入。24 日生成 0 个预测任务，写回检查返回 UPSTREAM_GENERATION_NOT_COMPLETE。[同期自动分析](https://github.com/gemini077/football-betting-oneshot/actions/runs/51548117209)因工作区日期过旧退出。[另一路市场研究](https://github.com/gemini077/football-betting-oneshot/actions/runs/51525460496)成功，仅代表该任务。

主线[仪表盘](../../data/prediction_dashboard/latest.json)生成于 12 月 23 日，业务日为 22 日。[当前模型报告](../../data/prediction_quality/current_champion_trust.json)当日选中 0 条，无法确定运行指纹。报告不可用时应展示原因与上次有效报告的日期，严禁把旧值当今日值。该快照早于 24 日的日志，两次异常的成因不可直接等同。

[已有候选修复 05d0ccf0b](https://github.com/gemini077/football-betting-oneshot/commit/05d0ccf0bc9eeca210cad685732cec8a145e2850)未进入审计主线。它仅在官方销售日历能佐证前置空档且没有已保存赛程时确认空档。用该分支只读请求[官方完整列表](https://webapi.sporttery.cn/gateway/uniform/football/getMatchListV1.qry?clientCode=3001)，返回更新时间为 12 月 24 日 11:00:02，首列 26 日。这个时点只说明当时的在售列表，不能断言全天停售。15 个相关测试通过，尚未验证生产写回。

## 二、两个目标的证据

### 一场比赛只计一次

[前瞻账本](../../data/prospective/ledger.jsonl)中每行是一条预测版本。用现有 DuckDB 1.5.5 只读统计，再以原始冻结文件和[现有选择器](../../scripts/prediction_trust_audit.py)交叉复核。

| 统计单位 | 数量 | 含义 |
|---|---:|---|
| 正式预测 ID | 7,954 | 全部找到冻结记录，涉及 30 个运行指纹 |
| 比赛键 / 比赛 ID | 1,221 / 1,215 | 6 个 ID 分别对应两个键，保留冲突证据 |
| 合法候选版本 | 7,836 | 6 组冲突未进入选择，另有 6,627 个早期版本被后续版本取代 |
| 入选独立比赛 | 1,209 | 各场最后合法赛前版本，跨模型历史研究口径 |
| 可评比分对数损失 | 941 | 逐行合资格 6,514 条，按上述选版后剩 941 场 |

[汇总生成器](../../scripts/prospective_settlement.py)同时输出累计条数与单次处理计数。[汇总](../../data/prospective/summary.json)的 formal_exact_log_score_eligible 为 0 仅描述该次处理。现有选择器不能直接替代停售前选版，后者还要验证每个玩法的销售截止时间。

### 同场比分研究

从原始 Git 对象读取 3 个月账本、545 份输入快照和对应冻结预测，用[现有结算器](../../scripts/rolling_market_shadow_settlement.py)只读重算。[原报告](../../data/prediction_dashboard/gf221_rolling_shadow_review.json)校验通过，527 场结算、17 场无已核实结果、1 场比分格式异常。汇总完全一致。逐场有 6 个胜平负排名概率分数（RPS）浮点值不同，最大绝对差 5.56 × 10⁻¹⁷ 以内，因此重算文件校验值不同。

| 同场比较 | 比分 Top1 | Top3 | Top5 | 比分平均对数损失（越低越好） |
|---|---:|---:|---:|---:|
| 当时正式模型 | 59 / 527 | 160 / 527 | 243 / 527 | 3.1510 |
| Bet365 市场推算 | 64 / 527 | 177 / 527 | 253 / 527 | 3.1150 |
| 等权融合 | 62 / 527 | 171 / 527 | 255 / 527 | 3.1226 |

Top3 中双方都中 136 场，仅模型中 24 场，仅市场中 41 场，双方都未中 326 场。市场使用[胜平负与大小球推导的比分分布](../../greenfield/research/gf214_preko_bet365_shadow.py)。该研究样本没有证明模型优于市场，也没有验证竞彩实售价格、长期收益或其他阶段的表现。不得将这 527 场与上述 1,209 场相加。

### 模拟收益

[旧模拟账本](../../data/paper_ledger/latest.json)截至 12 月 13 日共 55 个比赛键、67 笔已结算，投入 210.98 单位，账面净收益 23.1974 单位，ROI 约 11.00%。其中大小球 62 笔，胜平负 2 笔，亚盘 1 笔，波胆 2 笔。波胆两笔合计投入 4 单位、净亏 4 单位。价格来源混杂，不能当作竞彩波胆策略的收益记录，也不足以判定该策略无效。

## 三、复用与选型

以下候选按历史可追溯性、竞彩适用性、维护成本和接入风险筛选。未采购、未注册外部服务、未改变部署。

| 需求 | 已核对的方案 | 取舍与下一项验证 |
|---|---|---|
| 竞彩赛历与报价 | [现有采集器](../../scripts/fetch_sporttery.py)、[SportteryAPI](https://github.com/Johnserf-Seed/SportteryAPI) | 优先复用官方日历核验和现有快照。开源实现可对照单关与过关计算，共用上游的实现不能算独立证据。先检查停售、选项状态和历史报价能否逐项重放。 |
| 足球基本面 | [OpenFootball](https://github.com/openfootball/football.json)、[SoccerData](https://github.com/probberechts/soccerdata)、[Football-Data](https://football-data.co.uk/downloadm.php) | 本地存档的 2023–24、2024–25 英超两季哈希与既存清单相符，各 380 场，训练末日 2024-05-19 早于评估首日 2024-08-16。仅用于回顾性测试，保留原评估季隔离。抓取库和历史赔率表需另核来源许可、联赛覆盖与时间精度。 |
| 比分模型 | 现有泊松推算、[penaltyblog](https://github.com/martineastwood/penaltyblog) 的 Dixon–Coles 和双变量泊松 | 暂不增加依赖。先固定独立训练、验证和未来观察区间，再用同场概率损失、校准、Top3 和缺失率检验增益。禁止根据已看过的 527 场调整后再声称独立验证。 |
| 商业数据 | 国内[纳米数据](https://www.nami.com/zh)，海外[The Odds API](https://the-odds-api.com/historical-odds-data/) 与 [Sportmonks](https://www.sportmonks.com/football-api/premium-odds-feed/) | 国内赛事覆盖、海外历史快照与赛前赔率可分别评估。未证实能提供竞彩逐时可售历史。先量化免费数据缺口并核对样例、时间戳、留存权和费用，未经授权不付费。 |
| 数据与运行 | 已有 [DuckDB](https://duckdb.org/docs/stable/data/json/loading_json)、[GitHub Actions](https://docs.github.com/en/actions/tutorials/manage-your-work/schedule-issue-creation)、[Cloudflare Access](https://developers.cloudflare.com/reference-architecture/design-guides/designing-ztna-access-policies/) | 只读分析继续用 DuckDB。定时任务可能延迟，需记录实际执行时间与错过的窗口。公开仓库和 Pages 不存个人账户或私有决策。私有存储和经身份验证的访问入口要先通过匿名拒绝、手机登录、断线恢复和备份恢复验证。尚未完成部署验证。 |

本地两季数据与校验脚本没有随本次提交发布。两份原始快照的 SHA-256 分别为 `03e13eafbf78dfe00d7e89dd3bf6643986eb6e8fd86c7664aeb8c5bc0bed88d0`、`c3d18f552d83382cd4b6b21127adbbfe38e7f8618ddc979fb5404f2df07d0a75`。上游可更新，仅凭赛果日期无法还原精确的赛前信息集。

## 四、建议首项工程验收

单独审查并复用已有赛历候选修复。空档期必须能区分“已核实暂时无在售比赛”和“来源无法核实”，不得接受其他日期的比赛。已有赛程、任务、冻结记录不得被空列表覆盖。下一销售日恢复时，要核对日期、场次、任务、赛前冻结和仪表盘时间。运行验收逐项检查实际任务、持久化写回与页面新鲜度，研究任务成功不能替代这些检查。

采集可靠后，优先验证竞彩波胆停售前记录。逐场保留官方选项与价格、来源时间、采集时间、有效销售状态、适用规则及缺失原因。预先固定选版和精选条件，分开核算覆盖率、同场市场对照及模拟盈亏。若只拿到临场价格，仅保留相应阶段的研究结果。

## 五、复核方法

在上述主线快照根目录运行。涉及内容哈希时须使用 Git 原始字节，避免 Windows 自动转换换行。以下只读 Python 片段输出 `7954 6514 1209 941 6`，依次为正式版本、合资格版本、入选比赛、入选且合资格比赛、冲突组。

```python
import json, sys
from pathlib import Path
sys.path.insert(0, 'scripts')
from prediction_exclusions import excluded_prediction_ids
from prediction_trust_audit import build_unique_match_cohort

records, eligible = [], set()
with Path('data/prospective/ledger.jsonl').open(encoding='utf-8') as stream:
    for line in stream:
        row = json.loads(line)
        if row.get('formal_prospective_eligible') is not True:
            continue
        ref = Path(row['prediction_record_ref']).resolve()
        assert ref.parent == Path('data/model_governance/predictions').resolve()
        record = json.loads(ref.read_bytes())
        assert row['prediction_id'] == record['prediction_id']
        records.append(record)
        if row['metrics'].get('FORMAL_EXACT_LOG_SCORE_ELIGIBLE') is True:
            eligible.add(row['prediction_id'])
cohort = build_unique_match_cohort(records, excluded_ids=excluded_prediction_ids())
chosen = {r['prediction_id'] for r in cohort['selected_records']}
print(len(records), len(eligible), len(chosen), len(chosen & eligible),
      cohort['identity_conflict_group_count'])
```

同场比分重算使用 `python -B scripts/rolling_market_shadow_settlement.py --repo-root . --no-write`。主线定向回归为 `python -B -m pytest -p no:cacheprovider -q tests/test_gf221_rolling_market_shadow_settlement.py tests/test_prediction_trust_projection.py tests/test_paper_ledger.py`，43 项通过。候选修复分支另运行 `tests/test_daily_schedule_workspace.py -k "gap or empty_inventory or stale_empty"`，15 项通过。两组结果分属不同提交。
