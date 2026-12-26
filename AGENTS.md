# AGENTS.md — `xiaonuo-bench` 根目录 AI 路由入口

> 给刚进入 `xiaonuo-bench` 仓库根目录的 **AI 代理**使用。先确认你本次承担的角色，再严格跳转到对应手册，**不要越界翻阅无关或禁区目录**。

## 角色分流

| 你的本次任务 | 应该阅读的手册 | 严禁触碰 |
| --- | --- | --- |
| **社区三方算力贡献（帮用户用富余额度跑一题并自动提 PR）** | [`community/AI-CONTRIBUTE.md`](./community/AI-CONTRIBUTE.md) | 任意基准的 `src/scoring/`、`src/baselines/`、`src/reference_solution/`、`reference/`、`tests/`、`docs/`、`leaderboard/` |
| **官方总控并行派测（一句话用 `hbus` 批量跑多套基准拿匿名包）** | [`benchmarks/AGENTS.md`](./benchmarks/AGENTS.md) | 替选手写业务代码、偷看评分细则后透题给选手、擅自触发盲评出榜 |
| **单题被测选手（已被派往某套具体基准）** | 仅读 `benchmarks/<基准目录>/AGENTS.md` 的**第 0 节与第 1 节** | 该基准 `AGENTS.md` 第 2 节及以下、所有评分/测试/榜单目录，以及严禁运行任何算分或汇总脚本 |
| **维护者本地复核社区 PR** | [`community/README.md`](./community/README.md)（运行 `python community/review_pr.py <PR号>`） | 未经复核直接改写 `benchmarks/*/leaderboard/scores.md` |

## 全仓硬红线

1. **必须显式核实底层模型 ID 与渠道**：通过 `hbus` 派活前必须先查 `hbus models <cli>` 并显式传入 `--model` 与 `--effort`，严禁省略 `--model` 走默认项；社区封包必须如实填写 `--resolved-model` 与 `--provider`。
2. **仅限已公开模型**：严禁提交或导入任何厂商内测、未公开模型。
3. **零 Git 膨胀**：严禁将 `.tar.gz`、原始匿名包目录或运行日志提交进 Git 分支。
