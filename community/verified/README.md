# 社区已核验轻量成绩单目录

本目录仅存放通过合规审计与评分核验后的纯文本 JSON 核验单（每条约 2–4 KB），**严禁存放 `.tar.gz`、原始匿名包目录或大体积日志文件**。

目录结构：
```
community/verified/
  creator-hub/<submission_id>.json
  global-settle/<submission_id>.json
  legacy-rescue/<submission_id>.json
  shield-turbo/<submission_id>.json
  silicon-rider/<submission_id>.json
  stream-forge/<submission_id>.json
```

主站通过 `scripts/benchmarks/import-community-runs.py ../xiaonuo-bench` 读取本目录并聚合社区核验均值与贡献者鸣谢榜。
