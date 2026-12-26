# xiaonuo-bench 社区三方实测贡献

“额度用不完？留在你顺手的客户端里，让 AI 帮跑一题并自动交卷。”

社区贡献用于三件事：
1. **补齐缺测模型与单题**；
2. **多局核验取均值，拉平单局随机波动**；
3. **只收原始双区匿名包（含代码/作品与脱敏轨迹），公开透明互相监督**。

## 零 Git 膨胀设计

- **大压缩包不进 Git 历史**：`community/pack_submission.py` 将匿名包压缩为几百 KB～1.5 MB 的 `.tar.gz`，由 `community/submit_submission.py` 托管在贡献者个人 fork 的 Release 资产（或 GitHub Issue 附件）中，公开可下载复现。
- **主仓只存轻量核验单**：审核与盲评完成后，仅向 `community/verified/<suite>/` 写入一份 **2–4 KB** 的纯文本 JSON 核验单。

## 推荐通过 Harness Bus 调度

配合开源项目 **[Harness Bus](https://github.com/leaveWhite9088/harness-bus)**（`@leavewhite9088/harness-bus`），你可以留在自己顺手的客户端里，由主代理直接调用对应模型的原厂原生 CLI 跑题、封包并自动交卷。详见 [AI-CONTRIBUTE.md](./AI-CONTRIBUTE.md)。
