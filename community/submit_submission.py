#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""社区三方贡献自动交卷脚本（零 Git 膨胀 PR 模式，支持 AI 代理直接调用）。

工作方式（默认 --mode pr）：
  1. 校验 community/pack_submission.py 生成的 .tar.gz 与 .manifest.json（SHA-256 必须一致）；
  2. 将 .tar.gz 上传为贡献者个人 fork（或主仓）的 `community-packs` Release 资产（绝不入 Git 历史）；
  3. 在临时浅克隆目录里切出独立分支 `community/<submission_id>`，只写入 1 个约 2 KB 的纯文本文件
     `community/submissions/<submission_id>.json`（含 Release 下载链接、SHA-256 与清单）；
  4. 自动推送分支并向 `leaveWhite9088/xiaonuo-bench` 发起真实 Pull Request，立即触发自动体检与客观复算。

示例：
  python community/submit_submission.py \
    --archive community/outbox/<submission_id>.tar.gz \
    --manifest community/outbox/<submission_id>.manifest.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

UPSTREAM_REPO = "leaveWhite9088/xiaonuo-bench"
RELEASE_TAG = "community-packs"
ISSUE_TEMPLATE_URL = f"https://github.com/{UPSTREAM_REPO}/issues/new?template=community-submission.yml"


def run_cmd(cmd: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True)


def get_gh_user() -> str | None:
    if not shutil.which("gh"):
        return None
    res = run_cmd(["gh", "api", "user", "--jq", ".login"])
    if res.returncode != 0:
        return None
    user = (res.stdout or "").strip()
    return user or None


def ensure_target_repo(login: str) -> str:
    fork_repo = f"{login}/xiaonuo-bench"
    if fork_repo.lower() == UPSTREAM_REPO.lower():
        return UPSTREAM_REPO
    chk = run_cmd(["gh", "repo", "view", fork_repo, "--json", "name"])
    if chk.returncode == 0:
        return fork_repo
    res = run_cmd(["gh", "repo", "fork", UPSTREAM_REPO, "--clone=false"])
    if res.returncode != 0:
        raise RuntimeError(f"无法创建/获取个人 fork（{fork_repo}）：{(res.stderr or res.stdout).strip()}")
    return fork_repo


def upload_release_asset(target_repo: str, archive: Path) -> str:
    view = run_cmd(["gh", "release", "view", RELEASE_TAG, "--repo", target_repo, "--json", "tagName"])
    if view.returncode != 0:
        create = run_cmd([
            "gh", "release", "create", RELEASE_TAG,
            "--repo", target_repo,
            "--title", "Community Benchmark Packs",
            "--notes", "DevBench / xiaonuo-bench 社区实测交付包归档（仅托管压缩附件，不占 Git 分支体积）。",
        ])
        if create.returncode != 0:
            raise RuntimeError(f"创建归档 Release 失败：{(create.stderr or create.stdout).strip()}")

    up = run_cmd([
        "gh", "release", "upload", RELEASE_TAG, str(archive),
        "--repo", target_repo,
        "--clobber",
    ])
    if up.returncode != 0:
        raise RuntimeError(f"上传交付包资产失败：{(up.stderr or up.stdout).strip()}")

    return f"https://github.com/{target_repo}/releases/download/{RELEASE_TAG}/{archive.name}"


def build_body(manifest: dict, archive: Path, archive_url: str, sha256: str) -> str:
    size_kb = archive.stat().st_size / 1024
    return "\n".join([
        f"### 社区实测提交：{manifest['model']} ({manifest.get('effort', 'high')}) · {manifest['suite']}",
        "",
        f"- **评测基准**：`{manifest['suite']}`",
        f"- **申报模型**：`{manifest['model']}`（显式推理强度：`{manifest.get('effort', 'high')}`）",
        f"- **底层实跑模型**：`{manifest.get('resolvedModel', '未申报')}`",
        f"- **调用渠道**：`{manifest.get('provider', '未申报')}`",
        f"- **运行底座**：`{manifest.get('harness', '')}`",
        f"- **贡献者**：{manifest.get('contributor', '')}",
        f"- **匿名包归档（不入 Git）**：[{archive.name}]({archive_url})（{size_kb:.1f} KB）",
        f"- **SHA-256**：`{sha256}`",
        "",
        "> 本 PR 仅提交 1 个约 2 KB 的纯文本清单文件（`community/submissions/`），原始匿名压缩包托管在公开 Release 资产中供全社区核验与复现，零 Git 仓库膨胀。",
        "",
        "```json",
        json.dumps(manifest, ensure_ascii=False, indent=2),
        "```",
        "",
    ])


def submit_via_pr(
    login: str,
    target_repo: str,
    manifest: dict,
    archive: Path,
    archive_url: str,
    sha256: str,
    title: str,
) -> str:
    sid = manifest["submissionId"]
    branch = f"community/{sid}"
    submission_doc = {
        **manifest,
        "archiveUrl": archive_url,
        "archiveSha256": sha256,
    }

    with tempfile.TemporaryDirectory(prefix="xiaonuo-pr-") as tmp:
        work = Path(tmp) / "repo"
        # 仅无文件树浅克隆（blobless + sparse），秒级创建纯净提交，绝不干扰本地工作区
        r1 = run_cmd([
            "git", "clone", "--depth", "1", "--filter=blob:none", "--no-checkout",
            f"https://github.com/{target_repo}.git", str(work),
        ])
        if r1.returncode != 0:
            raise RuntimeError(f"克隆仓库失败：{(r1.stderr or r1.stdout).strip()}")

        # 确保分支基于上游 main（若为个人 fork 则先拉上游 main）
        if target_repo.lower() != UPSTREAM_REPO.lower():
            run_cmd(["git", "remote", "add", "upstream", f"https://github.com/{UPSTREAM_REPO}.git"], cwd=work)
            r_up = run_cmd(["git", "fetch", "--depth", "1", "upstream", "main"], cwd=work)
            base_ref = "upstream/main" if r_up.returncode == 0 else "HEAD"
        else:
            base_ref = "HEAD"

        run_cmd(["git", "sparse-checkout", "init", "--cone"], cwd=work)
        run_cmd(["git", "sparse-checkout", "set", "community/submissions"], cwd=work)
        r2 = run_cmd(["git", "checkout", "-B", branch, base_ref], cwd=work)
        if r2.returncode != 0:
            raise RuntimeError(f"创建提交分支失败：{(r2.stderr or r2.stdout).strip()}")

        sub_dir = work / "community" / "submissions"
        sub_dir.mkdir(parents=True, exist_ok=True)
        sub_file = sub_dir / f"{sid}.json"
        sub_file.write_text(json.dumps(submission_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        run_cmd(["git", "add", f"community/submissions/{sid}.json"], cwd=work)
        r3 = run_cmd([
            "git", "commit", "-m", f"community({manifest['suite']}): submit {manifest['model']} ({manifest.get('effort', 'high')})",
        ], cwd=work)
        if r3.returncode != 0:
            raise RuntimeError(f"创建本地提交失败：{(r3.stderr or r3.stdout).strip()}")

        r4 = run_cmd(["git", "push", "-u", "origin", branch, "--force"], cwd=work)
        if r4.returncode != 0:
            raise RuntimeError(f"推送提交分支失败：{(r4.stderr or r4.stdout).strip()}")

        body = build_body(submission_doc, archive, archive_url, sha256)
        body_file = Path(tmp) / "pr_body.md"
        body_file.write_text(body, encoding="utf-8")

        head_spec = branch if target_repo.lower() == UPSTREAM_REPO.lower() else f"{login}:{branch}"
        r5 = run_cmd([
            "gh", "pr", "create",
            "--repo", UPSTREAM_REPO,
            "--base", "main",
            "--head", head_spec,
            "--title", title,
            "--body-file", str(body_file),
        ])
        if r5.returncode != 0:
            raise RuntimeError(f"发起 Pull Request 失败：{(r5.stderr or r5.stdout).strip()}")
        return (r5.stdout or "").strip()


def submit_via_issue(manifest: dict, archive: Path, archive_url: str, sha256: str, title: str) -> str:
    body = build_body(manifest, archive, archive_url, sha256)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as tf:
        tf.write(body)
        body_file = Path(tf.name)
    try:
        res = run_cmd([
            "gh", "issue", "create",
            "--repo", UPSTREAM_REPO,
            "--title", title,
            "--body-file", str(body_file),
        ])
    finally:
        body_file.unlink(missing_ok=True)
    if res.returncode != 0:
        raise RuntimeError(f"创建 GitHub Issue 失败：{(res.stderr or res.stdout).strip()}")
    return (res.stdout or "").strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="自动上传社区交付包并发起零膨胀 GitHub PR")
    parser.add_argument("--archive", required=True, help="community/pack_submission.py 生成的 .tar.gz 路径")
    parser.add_argument("--manifest", required=True, help="配套的 .manifest.json 路径")
    parser.add_argument("--mode", choices=["pr", "issue"], default="pr", help="提交方式（默认 pr 零膨胀提交）")
    parser.add_argument("--archive-url", default="", help="可选：若已自行托管归档，直接传入 HTTPS 下载链接")
    parser.add_argument("--dry-run", action="store_true", help="仅校验并预览提交内容，不实际上传或发 PR")
    args = parser.parse_args()

    archive = Path(args.archive).resolve()
    manifest_path = Path(args.manifest).resolve()
    if not archive.is_file():
        raise SystemExit(f"错误：找不到压缩包 {archive}")
    if not manifest_path.is_file():
        raise SystemExit(f"错误：找不到清单文件 {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    actual_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    if manifest.get("archiveSha256") != actual_sha:
        raise SystemExit("错误：压缩包 SHA-256 与 manifest.json 不一致，请重新运行 pack_submission.py。")

    title = f"[社区实测] {manifest['model']} ({manifest.get('effort', 'high')}) · {manifest['suite']}"

    login = get_gh_user()
    if not login:
        print("未检测到已登录的 GitHub CLI（gh），请先运行 `gh auth login` 登录后重试，或手动提交：")
        print(f"  1. 打开：{ISSUE_TEMPLATE_URL}")
        print(f"  2. 将压缩包拖入附件框：{archive}")
        print(f"  3. 粘贴清单内容：{manifest_path}")
        raise SystemExit(0)

    if args.dry_run:
        preview_url = args.archive_url or f"https://github.com/{login}/xiaonuo-bench/releases/download/{RELEASE_TAG}/{archive.name}"
        print(f"[dry-run] 模式：{args.mode} | GitHub 账号：{login}")
        print(f"[dry-run] 标题：{title}")
        print(build_body(manifest, archive, preview_url, actual_sha))
        return

    target_repo = ensure_target_repo(login)
    archive_url = args.archive_url.strip() or upload_release_asset(target_repo, archive)

    if args.mode == "pr":
        url = submit_via_pr(login, target_repo, manifest, archive, archive_url, actual_sha, title)
    else:
        url = submit_via_issue(manifest, archive, archive_url, actual_sha, title)

    print("=== 社区实测已自动交卷（零 Git 膨胀） ===")
    print(f"归档链接：{archive_url}")
    print(f"公开链接：{url}")
    print("仓库自动体检与客观复算流水线已触发，稍后将在评论区回复审核报告。")


if __name__ == "__main__":
    main()
