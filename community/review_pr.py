#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""维护者本地评测机一键拉取 PR 并复核重跑工具。

用途：
  输入 PR 编号（或链接），在作者自己的官方评测机上完成：
  1. 校验 PR 变更清单符合零膨胀规则（仅含 1 个 community/submissions/*.json）；
  2. 下载公开 Release 归档的 .tar.gz 并核验 SHA-256；
  3. 在本机统一硬件环境下重新执行合规审计与真实客观压测/红队复算；
  4. 可选参数：
     - `--import-pack`   ：通过复核后，将双区匿名包解压还原到对应基准的
                           `leaderboard/blind/<pack_id>/` 与 `leaderboard/blind-maps/`，
                           直接衔接后续独立盲评（judge_submit.py）与官方统分（finalize.py）；
     - `--write-verified`：将本机核验单写入 `community/verified/<suite>/`；
     - `--post-comment`  ：把本机复核结果公开回帖到该 PR 下，方便社区对照监督。

示例：
  python community/review_pr.py 1
  python community/review_pr.py 1 --import-pack --post-comment
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
UPSTREAM_REPO = "leaveWhite9088/xiaonuo-bench"


def parse_pr_number(raw: str) -> str:
    m = re.search(r"(\d+)$", raw.strip().rstrip("/"))
    if not m:
        raise SystemExit(f"错误：无法识别 PR 编号 {raw!r}，请传入数字（如 1）或 PR 链接。")
    return m.group(1)


def run_cmd(cmd: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True)


def fetch_pr_meta(pr_num: str, repo: str) -> dict:
    res = run_cmd([
        "gh", "pr", "view", pr_num,
        "--repo", repo,
        "--json", "number,title,url,state,headRefName,headRepository,headRepositoryOwner,files",
    ])
    if res.returncode != 0:
        raise SystemExit(f"拉取 PR #{pr_num} 信息失败：{(res.stderr or res.stdout).strip()}")
    return json.loads(res.stdout)


def download_file(url: str, dest: Path) -> None:
    """下载公开归档文件，带自动重试与断点续传，避免 GitHub Release 大包偶发 IncompleteRead。"""
    import time

    curl_bin = shutil.which("curl.exe") or shutil.which("curl")
    if curl_bin:
        for attempt in range(1, 5):
            res = subprocess.run(
                [
                    curl_bin,
                    "-fsSL",
                    "--retry",
                    "3",
                    "--retry-delay",
                    "2",
                    "--connect-timeout",
                    "30",
                    "--max-time",
                    "240",
                    "-C",
                    "-",
                    "-A",
                    "xiaonuo-bench-local-reviewer",
                    "-o",
                    str(dest),
                    url,
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0 and dest.is_file() and dest.stat().st_size > 0:
                return
            time.sleep(attempt * 2)
        dest.unlink(missing_ok=True)

    last_err: Exception | None = None
    for attempt in range(1, 6):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "xiaonuo-bench-local-reviewer"})
            with urllib.request.urlopen(req, timeout=180) as resp, dest.open("wb") as out:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
            return
        except Exception as exc:
            last_err = exc
            dest.unlink(missing_ok=True)
            time.sleep(attempt * 2)
    raise RuntimeError(f"下载失败（已重试 5 次）：{last_err}")


def fetch_pr_manifest(pr_meta: dict, repo: str) -> tuple[str, dict]:
    files = [f["path"] for f in pr_meta.get("files") or []]
    if not files:
        raise SystemExit("PR 未包含任何变更文件。")
    bad = [f for f in files if not (f.startswith("community/submissions/") and f.endswith(".json"))]
    if bad or len(files) != 1:
        raise SystemExit(
            f"零膨胀门禁拦截：社区 PR 只能包含 1 个 community/submissions/*.json，实际变更：{files}"
        )
    rel_path = files[0]
    owner = (pr_meta.get("headRepositoryOwner") or {}).get("login") or repo.split("/")[0]
    head_repo_name = (pr_meta.get("headRepository") or {}).get("name") or repo.split("/")[1]
    branch = pr_meta["headRefName"]
    raw_url = f"https://raw.githubusercontent.com/{owner}/{head_repo_name}/{branch}/{rel_path}"
    try:
        req = urllib.request.Request(raw_url, headers={"User-Agent": "xiaonuo-bench-local-reviewer"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            content = resp.read().decode("utf-8")
    except Exception:
        # 兜底走 gh api 读取 PR 分支文件
        api_res = run_cmd([
            "gh", "api",
            f"repos/{owner}/{head_repo_name}/contents/{rel_path}?ref={branch}",
            "--jq", ".content",
        ])
        if api_res.returncode != 0:
            raise SystemExit(f"读取 PR 清单文件失败：{(api_res.stderr or api_res.stdout).strip()}")
        import base64
        content = base64.b64decode(api_res.stdout.strip()).decode("utf-8")
    return rel_path, json.loads(content)


def import_blind_pack(archive: Path, suite_dir: Path, pack_id: str) -> tuple[Path, Path | None]:
    """将复核通过的双区匿名包还原到对应基准的 leaderboard/blind/<pack_id>/ 与 blind-maps/。"""
    target_pack = suite_dir / "leaderboard" / "blind" / pack_id
    target_maps = suite_dir / "leaderboard" / "blind-maps"
    target_pack.mkdir(parents=True, exist_ok=True)
    target_maps.mkdir(parents=True, exist_ok=True)

    imported_map: Path | None = None
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile() or member.issym() or member.islnk():
                continue
            name = member.name.lstrip("./")
            if name.startswith("pack/"):
                rel = name[len("pack/"):]
                dest = (target_pack / rel).resolve()
                if not str(dest).startswith(str(target_pack.resolve())):
                    raise ValueError(f"非法路径：{member.name}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is not None:
                    dest.write_bytes(src.read())
            elif name.startswith("meta/") and name.endswith(".blind-map.json"):
                fname = Path(name).name
                dest = target_maps / fname
                src = tf.extractfile(member)
                if src is not None:
                    dest.write_bytes(src.read())
                    imported_map = dest
    return target_pack, imported_map


def main() -> None:
    parser = argparse.ArgumentParser(description="维护者本机一键拉取社区 PR 并在官方评测机重跑复核")
    parser.add_argument("pr", help="PR 编号（如 1）或完整 PR 链接")
    parser.add_argument("--repo", default=UPSTREAM_REPO, help=f"目标仓库（默认 {UPSTREAM_REPO}）")
    parser.add_argument("--skip-objective", action="store_true", help="仅做哈希与合规审计，跳过客观压测")
    parser.add_argument("--import-pack", action="store_true", help="复核通过后还原双区匿名包到本机基准盲评目录，衔接盲评与出榜")
    parser.add_argument("--write-verified", action="store_true", help="将本机核验单写入 community/verified/<suite>/")
    parser.add_argument("--post-comment", action="store_true", help="将本机复核报告回帖至该 GitHub PR")
    args = parser.parse_args()

    pr_num = parse_pr_number(args.pr)
    print(f"=== [1/4] 拉取 PR #{pr_num} 信息并校验零膨胀变更 ===")
    pr_meta = fetch_pr_meta(pr_num, args.repo)
    rel_path, manifest = fetch_pr_manifest(pr_meta, args.repo)
    archive_url = (manifest.get("archiveUrl") or "").strip()
    if not archive_url.startswith("https://"):
        raise SystemExit("拒绝复核：PR 清单缺少有效的 HTTPS archiveUrl。")
    print(f"PR 标题：{pr_meta['title']}")
    print(f"清单文件：{rel_path}")
    print(f"归档地址：{archive_url}")

    with tempfile.TemporaryDirectory(prefix="xiaonuo-review-") as tmp:
        tmp_path = Path(tmp)
        archive_path = tmp_path / "pack.tar.gz"
        manifest_path = tmp_path / "manifest.json"
        report_path = tmp_path / "local-report.md"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        print("\n=== [2/4] 下载公开匿名包并校验 SHA-256 ===")
        download_file(archive_url, archive_path)
        actual_sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        expected_sha = manifest.get("archiveSha256", "")
        if actual_sha != expected_sha:
            raise SystemExit(f"SHA-256 校验失败！期望 {expected_sha}，实际 {actual_sha}")
        print(f"下载完成：{archive_path.stat().st_size / 1024:.1f} KB，SHA-256 匹配通过。")

        print("\n=== [3/4] 在本机官方评测环境执行合规审计与真实客观复算 ===", flush=True)
        cmd = [
            sys.executable,
            str(HERE / "verify_submission.py"),
            "--archive", str(archive_path),
            "--manifest", str(manifest_path),
            "--archive-url", archive_url,
            "--issue-url", pr_meta["url"],
            "--report-out", str(report_path),
        ]
        if args.skip_objective:
            cmd.append("--skip-objective")
        if args.write_verified:
            cmd.append("--write-verified")

        res = subprocess.run(cmd, cwd=str(REPO_ROOT), text=True)
        if res.returncode != 0:
            raise SystemExit(f"本机复核未通过（退出码 {res.returncode}），已中止导入与回帖。")

        print("\n=== [4/4] 收尾动作 ===")
        if args.import_pack:
            cfg = json.loads((HERE / "suites-config.json").read_text(encoding="utf-8"))
            suite_info = next((s for s in cfg["openSuites"] if s["key"] == manifest["suite"]), None)
            if not suite_info:
                raise SystemExit(f"未知开放基准：{manifest['suite']}")
            suite_dir = REPO_ROOT / suite_info["dir"]
            pack_id = manifest.get("packId") or manifest["submissionId"]
            dst_pack, dst_map = import_blind_pack(archive_path, suite_dir, pack_id)
            print(f"已还原双区匿名包至：{dst_pack}")
            if dst_map:
                print(f"已还原盲评映射至：{dst_map}")
            print("接下来可直接交给独立评委盲评（judge_submit.py）并运行官方 finalize.py 合榜。")

        if args.post_comment and report_path.is_file():
            body = report_path.read_text(encoding="utf-8").replace(
                "社区实测自动体检与客观复算报告",
                "官方评测机本地复核报告（统一硬件口径）",
            )
            body_file = tmp_path / "comment.md"
            body_file.write_text(body, encoding="utf-8")
            c_res = run_cmd([
                "gh", "pr", "comment", pr_num,
                "--repo", args.repo,
                "--body-file", str(body_file),
            ])
            if c_res.returncode != 0:
                raise SystemExit(f"回帖失败：{(c_res.stderr or c_res.stdout).strip()}")
            print(f"已将本机官方复核报告公开回帖至 PR #{pr_num}。")

        if not args.import_pack and not args.post_comment:
            print("本机一键复核通过（只读模式，未改动本地榜单目录）。如需还原匿名包衔接盲评可加 `--import-pack`。")


if __name__ == "__main__":
    main()
