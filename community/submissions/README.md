# 社区 PR 轻量提交清单目录（零 Git 膨胀）

本目录仅存放通过 `community/submit_submission.py` 提交的约 **2 KB 纯文本 JSON 清单**（包含压缩匿名包在公开 Release 资产中的下载链接与 SHA-256 指纹）。

- **严禁**将 `.tar.gz`、原始匿名包目录或大体积日志文件提交到本目录；
- 每次 PR 触发 `.github/workflows/community-verify.yml` 自动下载归档、核对哈希、扫描禁区、在隔离环境重算客观分并回帖；
- 独立盲评补齐并审核通过后，核验单归档至 `community/verified/<suite>/` 并同步至网站。
