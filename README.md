# SEC 10-K Segment Disclosure Inter-Period Verifier (Route C v0.1)

Antigravity + OpenAI Codex 双模型协同实现的金融投研核对应用 v0.1。

- **定位**：只提供带原文出处、确定性数字校验、待人工复核的跨期变化候选，不做股票推荐。
- **核心架构**：
  - `filing_diff/segment_parser.py` *(Codex)*：解析 SEC 10-K HTML/iXBRL 分部附注、生成可重复锚点与 Inline XBRL 数值校验。
  - `filing_diff/numeric_checks.py` *(Codex)*：全程 `Decimal` 核对同历史期间分部数值、单位、期间与维度，严禁对重分类计算误导性同比。
  - `filing_diff/evidence_checks.py` *(Codex)*：确定性引文定位校验与三态防误判降级（缺证据/漏候选/重分类误判增长一律拦截）。
  - `filing_diff/eval_runner.py` *(Codex)*：独立重验引文与数字，输出 4 项自动化评测指标、3×3 混淆矩阵、基线对比与严重错误拦截。
  - `filing_diff/extractor.py`、`pipeline.py`、`cli.py`、`review_store.py`、`web.py` *(Antigravity)*：OpenAI 兼容提取器 / 离线确定性提取器 / 纯文本 diff 基线、流水线编排、Starlette 双栏 PO 复核台与 SQLite 审计导出。

## 快速运行

```powershell
# 1. 运行完整单元测试与回归测试
python -m pytest -q

# 2. 生成 AMD 开发集真实双期核对报告与评测
python -m filing_diff.cli verify --pair data/pairs/amd-dev.json --extractor deterministic --out artifacts/amd-first-report.json
python -m filing_diff.cli verify --pair data/pairs/amd-dev.json --extractor baseline --out artifacts/amd-baseline.json
python -m filing_diff.eval_runner --report artifacts/amd-first-report.json --gold data/eval/amd-dev.gold.json --baseline artifacts/amd-baseline.json --out artifacts/amd-eval.json

# 3. 生成 NVDA 留出集真实双期核对报告与评测
python -m filing_diff.cli verify --pair data/pairs/nvda-holdout.json --extractor deterministic --out artifacts/nvda-report.json
python -m filing_diff.cli verify --pair data/pairs/nvda-holdout.json --extractor baseline --out artifacts/nvda-baseline.json
python -m filing_diff.eval_runner --report artifacts/nvda-report.json --gold data/eval/nvda-holdout.gold.json --baseline artifacts/nvda-baseline.json --out artifacts/nvda-eval.json

# 4. 启动 PO 双栏复核工作台
python -m filing_diff.cli serve --report-dir artifacts
```
