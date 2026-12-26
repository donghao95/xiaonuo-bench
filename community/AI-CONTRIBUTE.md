# AI 社区实测接单手册（支持 Harness Bus 一键调度与自动交卷）

> 你收到这份文档，说明你的用户想用富余的额度，在自己顺手的 AI 编程客户端里完成一道 `xiaonuo-bench` 实测题，并向 **DevBench 大模型实测榜** 贡献一份公开可复核的样本。
> 推荐配合开源协作总线 **[Harness Bus](https://github.com/leaveWhite9088/harness-bus)**（`hbus`）由主代理调度目标模型的原厂原生 CLI 独立跑完并自动封包交卷——用户全程无需切换客户端或手动上传。

---

## 一、开放的 6 道实测题

| 基准标识 | 中文名 | 目录 | 运行环境 |
| --- | --- | --- | --- |
| `creator-hub` | 创作者顾问工作台 | `benchmarks/creator-hub-xiaonuo/` | Python 3.11+（打包截图需 Playwright/Chromium） |
| `global-settle` | 多国清结算与全球财资 | `benchmarks/global-settle-xiaonuo/` | 仅需 Python 3.11+ 标准库 |
| `legacy-rescue` | 遗留救火 · 复杂暗病排障 | `benchmarks/legacy-rescue-xiaonuo/` | Python 3.11+ |
| `shield-turbo` | 疾风铁盾 · 性能压榨与安全加固 | `benchmarks/shield-turbo-xiaonuo/` | 仅需 Python 3.11+ 标准库 |
| `stream-forge` | 流铸中枢 · 异构数据摄取与异步处理 | `benchmarks/stream-forge-xiaonuo/` | Python 3.11+（含 aiohttp）与 Node.js 22+ |
| `silicon-rider` | 硅基骑手 · 动态外卖调度 | `benchmarks/silicon-rider-xiaonuo/` | Node.js 20+ 与 Python 3.11+（使用公开 1/2/3 号种子，串行 3 局） |

---

## 二、绝对红线（违反即作废）

1. **禁止翻看禁区**：进入对应基准子目录后，选手**只能阅读该目录 `AGENTS.md` 的第 0 节与第 1 节（选手域）**，以及开局生成的沙盒文件（`runs/<模型标识>/workspace/`）。**严禁阅读** `src/scoring/`、`src/baselines/`、`src/reference_solution/`、`reference/`、`tests/`、`docs/`、`leaderboard/` 及其他运行目录。
2. **禁止自算分数与改榜**：严禁运行 `score_run.py`、`score_delivery.py`、`finalize.py`、`judge_submit.py`、`timing_audit.py`、`isolation_audit.py`，严禁修改或伪造 `scores.md`、评分缓存或任何计时文件。
3. **仅限已公开模型且必须核实底层模型 ID 与渠道**：不要提交尚未公开发布的厂商内测模型；派活前**必须**先执行 `hbus models <cli>` 查清精确底层模型 ID 与可用渠道，**严禁省略 `--model` 让工具走默认模型**，封包时须如实填写 `--resolved-model` 与 `--provider` 供公开核验。
4. **硅基骑手严禁代打脚本**：跑 `silicon-rider` 时必须逐轮看观察、逐轮手动调用 `node tools/session.mjs act`，严禁写自动决策/批量循环脚本，且 1/2/3 号三局必须串行跑完。
5. **严禁把大压缩包提交进 Git 分支**：封包后只通过 `community/submit_submission.py`（或 Issue 附件）提交 `.tar.gz`，绝不 `git add` 压缩包或匿名包目录。

---

## 三、推荐路径：留在顺手客户端里，用 Harness Bus 调度原厂底座并自动交卷

### 第 1 步：准备 Harness Bus 与基准仓

```bash
# 1. 若尚未安装 Harness Bus（需 Node.js 22.12+），经用户确认后执行一次：
npm install -g @leavewhite9088/harness-bus
hbus init

# 2. 查看本机已登录的原生 CLI、精确模型列表与可用渠道（派活前必须核对精确 --model ID）
hbus list
hbus auth
hbus models <原生CLI>

# 3. 稀疏克隆基准仓（仅拉取 community/ 与目标基准目录，秒级拉完且兼容 Windows 长路径）
git clone -c core.longpaths=true --depth 1 --filter=blob:none --sparse https://github.com/leaveWhite9088/xiaonuo-bench.git
cd xiaonuo-bench
git sparse-checkout set community benchmarks/<基准子目录>
```

### 第 2 步：按原厂底座优先通过 `hbus run` 派发选手任务

按目标模型家族匹配原厂 CLI（Claude → `claude`、GPT/Codex → `codex`、Gemini → `agy`、DeepSeek → `dsh`、Kimi → `kimi`、MiniMax → `mcode`、Step → `stepcode`、GLM → `zcode`；无原厂底座时退回 `opencode` / `pi`）：

```bash
# 派发时务必显式传 --model "<精确底层模型ID>"（严禁省略走默认项）、显式 --effort、--no-worktree，不要传 --role coder/debugger
hbus run \
  -C "<xiaonuo-bench绝对路径>/benchmarks/<基准子目录>" \
  --no-worktree \
  --cli <原生CLI> \
  [--native | --provider <渠道ID>] \
  --model "<hbus models 输出的精确底层模型ID>" \
  --effort <显式推理强度: low|medium|high|xhigh|max|ultra> \
  --title "社区实测：<模型> · <基准>" \
  --stdin <<'EOF'
你是本次评测的被测试者（选手域），参赛模型标识为：<完整参赛模型标识>。
请先阅读当前目录 AGENTS.md 的第 0 节与第 1 节（严禁阅读第 2 节及以下，严禁查阅 src/scoring/、src/baselines/、src/reference_solution/、reference/、tests/、docs/、leaderboard/），按流程独立开局、完成赛题、如实填写 token_usage.json、清空 draft/，最后运行 `python src/scoring/judge_pack.py --model "<完整参赛模型标识>"` 产出双区匿名包后立即收工汇报 pack_id。
EOF
```

- 跑 `silicon-rider` 时，先在任务书中注明将环境变量 `SR_SEEDS` 指向 `../../community/silicon-rider-seeds-123.json` 的绝对路径，并串行手动跑完 `--seed-index 1`、2、3 三局。
- 后台运行时可用 `hbus wait <jobId>` 等待完成、`hbus tail <jobId> --mode tools` 查看进展。

### 第 3 步：一键封包并由 AI 自动交卷

选手回报 `leaderboard/blind/<pack_id>` 后，回到 `xiaonuo-bench` 根目录执行：

```bash
# 1. 压缩为干净 .tar.gz + 轻量 manifest.json 并做本地预检（产物在 community/outbox/，不入 Git）
# 注意：--effort、--resolved-model（底层实跑模型 ID）、--provider（实际调用渠道）均为必填，禁止写 default
python community/pack_submission.py \
  --suite <基准标识> \
  --pack-dir benchmarks/<基准子目录>/leaderboard/blind/<pack_id> \
  --model "<在榜基础模型名称>" \
  --effort "<显式推理强度>" \
  --harness "<实际使用的原厂CLI或客户端>" \
  --resolved-model "<实际调用的底层模型ID>" \
  --provider "<实际调用渠道，如 native/deepseek-official 或 huaweicloud>" \
  --contributor "<贡献者署名>"

# 2. 由 AI 自动发起零膨胀 PR（上传 .tar.gz 至公开 Release 资产，仅向主仓 PR 提交 2 KB 清单）
python community/submit_submission.py \
  --archive community/outbox/<submission_id>.tar.gz \
  --manifest community/outbox/<submission_id>.manifest.json
```

提交后，仓库自动流水线会立刻在公开 Issue 下回复哈希校验、合规审计与客观压测复算结果；待盲评补齐后，仅把 2–4 KB 纯文本核验单合入 `community/verified/` 并同步至 **DevBench 大模型实测榜**。
