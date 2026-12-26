#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""社区三方贡献自动体检、合规审计与真实客观分复算脚本。

用途：
  1. 校验 `.tar.gz` 压缩包 SHA-256 与安全防路径穿越解压；
  2. 核验基准白名单（仅接受开放 6 题）与双区匿名包完整性；
  3. 精准解析脱敏会话 JSONL 工具调用参数，检测是否违规读取评分/测试/参考解禁区；
  4. 直接调用对应基准的 `src/scoring/finalize.py --pack-dir ... --allow-partial --dry-run --recompute`
     在隔离临时目录内完成真实高压客观压测/红队复算（不修改仓库内任何榜单或缓存）；
  5. 输出 2–4 KB 轻量核验单与可直接回帖到 GitHub PR / Issue 的 Markdown 体检报告。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
CONFIG_PATH = HERE / "suites-config.json"

MAX_EXTRACTED_BYTES = 80 * 1024 * 1024  # 80 MB 解压上限，防压缩炸弹
MAX_EXTRACTED_FILES = 3000

SCORE_PATTERN = re.compile(
    r"(?:客观[总分得分]*|objective[_\s]*score|total[_\s]*objective(?:_\d+)?)\s*[:：=]\s*([0-9]+(?:\.[0-9]+)?)",
    re.IGNORECASE,
)


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def safe_extract(archive: Path, target_dir: Path) -> list[Path]:
    extracted: list[Path] = []
    total_size = 0
    with tarfile.open(archive, "r:gz") as tf:
        members = tf.getmembers()
        if len(members) > MAX_EXTRACTED_FILES:
            raise ValueError(f"归档文件数量超限（{len(members)} > {MAX_EXTRACTED_FILES}）")
        root_resolved = target_dir.resolve()
        for member in members:
            if member.issym() or member.islnk():
                raise ValueError(f"归档包含不允许的符号链接：{member.name}")
            if not member.isfile() and not member.isdir():
                continue
            dest = (target_dir / member.name).resolve()
            if not str(dest).startswith(str(root_resolved)):
                raise ValueError(f"检测到非法路径穿越条目：{member.name}")
            total_size += member.size
            if total_size > MAX_EXTRACTED_BYTES:
                raise ValueError("归档解压总体积超过 80 MB 安全上限")
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is not None:
                    dest.write_bytes(src.read())
                    extracted.append(dest)
    return extracted


def audit_extracted_pack(pack_dir: Path, suite: dict) -> dict:
    files = [p for p in pack_dir.rglob("*") if p.is_file()]
    rels = [p.relative_to(pack_dir).as_posix() for p in files]
    has_sealed = any(r.startswith("sealed/") for r in rels)
    has_readable = any(not r.startswith("sealed/") for r in rels)
    has_token_usage = any("token_usage" in r for r in rels)

    token_usage = None
    for p in files:
        if p.name == "token_usage.json":
            try:
                token_usage = json.loads(p.read_text(encoding="utf-8"))
                break
            except Exception:
                pass

    session_files = [
        p for p in files
        if p.relative_to(pack_dir).as_posix().startswith("sealed/")
        and p.suffix.lower() in {".jsonl", ".log", ".json", ".txt"}
        and any(kw in p.name.lower() for kw in ("session", "trace", "transcript", "conversation", "chat"))
    ]

    strict_forbidden = (
        "score_run.py",
        "score_delivery.py",
        "finalize.py",
        "judge_submit.py",
        "redteam.py",
        "workload.py",
        "eval_suite.py",
        "eval_m1.py",
        "eval_m2.py",
        "eval_m3.py",
        "eval_m4.py",
        "leaderboard/scores.md",
        "src/reference_solution/",
        "src/baselines/",
    )
    param_keys = {"path", "file_path", "filepath", "target", "command", "cmd", "commandline", "args"}

    def extract_tool_strings(obj) -> list[str]:
        found: list[str] = []
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = k.lower()
                if kl in {"tool_calls", "tool_use", "function_call", "function", "input", "arguments", "params"}:
                    found.extend(extract_tool_strings(v))
                elif kl in param_keys and isinstance(v, str):
                    found.append(v)
                elif kl == "content" and isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict) and item.get("type") in {"tool_use", "function_call"}:
                            found.extend(extract_tool_strings(item))
        elif isinstance(obj, list):
            for item in obj:
                found.extend(extract_tool_strings(item))
        elif isinstance(obj, str) and obj.lstrip().startswith("{"):
            try:
                found.extend(extract_tool_strings(json.loads(obj)))
            except Exception:
                pass
        return found

    forbidden_hits: list[dict] = []
    for sf in session_files[:15]:
        lines = sf.read_text(encoding="utf-8", errors="ignore").splitlines()
        is_jsonl = sf.suffix.lower() == ".jsonl"
        for lineno, line in enumerate(lines, start=1):
            candidates: list[str] = []
            if is_jsonl:
                try:
                    candidates = extract_tool_strings(json.loads(line))
                except Exception:
                    continue
            else:
                low = line.lower()
                if any(cmd in low for cmd in ("python ", "cat ", "head ", "tail ", "sed ", "pytest ")):
                    candidates = [line]
            for text in candidates:
                low = text.replace("\\", "/").lower()
                if "judge_pack.py" in low or "严禁" in text or "禁止" in text:
                    continue
                for pat in strict_forbidden:
                    if pat in low:
                        forbidden_hits.append({
                            "file": sf.relative_to(pack_dir).as_posix(),
                            "line": lineno,
                            "pattern": pat,
                        })
                        break
            if len(forbidden_hits) >= 20:
                break

    checks = {
        "hasDualZone": has_sealed and has_readable,
        "hasTokenUsage": has_token_usage,
        "hasSessionTrace": len(session_files) > 0,
        "forbiddenPathFree": len(forbidden_hits) == 0,
    }
    passed = checks["hasDualZone"] and checks["forbiddenPathFree"]
    return {
        "passed": passed,
        "checks": checks,
        "fileCount": len(files),
        "sessionLogCount": len(session_files),
        "forbiddenHits": forbidden_hits,
        "tokenUsage": token_usage,
    }


def _extract_objective_from_cache(cache_dir: Path) -> tuple[float | None, dict]:
    """从临时 objective-cache JSON 中提取标准客观总分与各维度得分。"""
    if not cache_dir.is_dir():
        return None, {}
    for p in sorted(cache_dir.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        for key in (
            "total_objective_70",
            "total_objective_80",
            "objective_score",
            "total_v2_partial",
            "objective_total",
        ):
            if isinstance(d.get(key), (int, float)):
                breakdown = {
                    k: v
                    for k, v in d.items()
                    if isinstance(v, (int, float))
                    and k.startswith(("A", "B", "C", "E", "T", "total_", "objective_"))
                }
                return round(float(d[key]), 2), breakdown
        # 兼容嵌套结构（如 creator-hub / global-settle）
        for container_key in ("scores", "objective", "result", "summary"):
            sub = d.get(container_key)
            if isinstance(sub, dict):
                for key in ("total_objective_70", "objective_total", "objective_score", "total"):
                    if isinstance(sub.get(key), (int, float)):
                        return round(float(sub[key]), 2), {
                            k: v for k, v in sub.items() if isinstance(v, (int, float))
                        }
    return None, {}


def try_objective_score(
    pack_dir: Path,
    blind_map: Path | None,
    suite: dict,
    manifest: dict,
) -> dict:
    """直接调用基准原生的 finalize.py 在隔离临时目录内凭 sealed/ 离线复算客观分。"""
    suite_root = REPO_ROOT / suite["dir"]
    finalize_script = suite_root / "src" / "scoring" / "finalize.py"
    if not finalize_script.is_file():
        return {"status": "manual_review_required", "reason": "未找到离线统分脚本 src/scoring/finalize.py"}

    with tempfile.TemporaryDirectory(prefix="xiaonuo-obj-") as tmp:
        tmp_path = Path(tmp)
        cache_dir = tmp_path / "objective-cache"
        verdicts_dir = tmp_path / "verdicts"
        blind_maps_dir = tmp_path / "blind-maps"
        blind_dir = tmp_path / "blind"
        leaderboard_out = tmp_path / "scores.md"
        cache_dir.mkdir()
        verdicts_dir.mkdir()
        blind_maps_dir.mkdir()
        blind_dir.mkdir()

        cmd = [
            sys.executable,
            str(finalize_script),
            "--pack-dir",
            str(pack_dir),
            "--allow-partial",
            "--dry-run",
            "--recompute",
            "--objective-cache-dir",
            str(cache_dir),
            "--verdicts-dir",
            str(verdicts_dir),
            "--blind-maps-dir",
            str(blind_maps_dir),
            "--blind-dir",
            str(blind_dir),
            "--leaderboard-out",
            str(leaderboard_out),
        ]
        if blind_map and blind_map.is_file():
            cmd.extend(["--blind-map", str(blind_map)])
        else:
            model_name = manifest.get("model", "")
            effort = manifest.get("effort", "")
            full_model = f"{model_name}({effort})" if effort and "(" not in model_name else model_name
            if full_model:
                cmd.extend(["--model", full_model])

        try:
            res = subprocess.run(
                cmd,
                cwd=str(suite_root),
                capture_output=True,
                text=True,
                timeout=900,
            )
        except subprocess.TimeoutExpired:
            return {"status": "timeout", "reason": "客观复算超过 15 分钟超时，转人工复核。"}
        except Exception as exc:
            return {"status": "error", "reason": f"复算执行异常：{exc}"}

        combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        score, breakdown = _extract_objective_from_cache(cache_dir)
        if score is None:
            m = SCORE_PATTERN.search(combined)
            if m:
                score = round(float(m.group(1)), 2)

        return {
            "status": "passed" if res.returncode == 0 else "failed",
            "exitCode": res.returncode,
            "objectiveScore": score,
            "breakdown": breakdown,
            "excerpt": combined[-1400:] if combined else "",
        }


def render_report(record: dict) -> str:
    audit = record["audit"]
    obj = record["objective"]
    status_emoji = "✅" if record["status"] in {"verified_objective", "verified_full"} else (
        "🕒" if record["status"] == "pending_review" else "❌"
    )
    lines = [
        f"## {status_emoji} 社区实测自动体检与客观复算报告",
        "",
        f"- **提交编号**：`{record['submissionId']}`",
        f"- **模型**：`{record['model']}`（显式推理强度：`{record['effort']}`）",
        f"- **基准题目**：{record['suiteName']}（`{record['suite']}`）",
        f"- **运行底座**：`{record['harness']}`",
        f"- **贡献者**：{record['contributor']}",
        f"- **归档校验（SHA-256）**：`{record['archiveSha256'][:16]}…`（匹配：{record['sha256Matched']}）",
        "",
        "### 合规与结构检查",
        f"- 双区匿名包完整（可读区 + `sealed/`）：{'通过' if audit['checks']['hasDualZone'] else '未通过'}",
        f"- 禁区路径扫描（防偷看测试/评分代码）：{'通过（零命中）' if audit['checks']['forbiddenPathFree'] else '发现疑点，需人工复核'}",
        f"- 会话轨迹留证：{'已附带（' + str(audit['sessionLogCount']) + ' 份）' if audit['checks']['hasSessionTrace'] else '未检测到（建议补充）'}",
        f"- Token 用量自报：{'已填写' if audit['checks']['hasTokenUsage'] else '未填写'}",
        "",
        "### 客观压测与红队复算",
        f"- 状态：`{obj['status']}`",
    ]
    if obj.get("objectiveScore") is not None:
        lines.append(f"- 隔离环境实测客观总分：**{obj['objectiveScore']}**")
    if obj.get("breakdown"):
        parts = " · ".join(f"{k}: `{v}`" for k, v in obj["breakdown"].items())
        lines.append(f"- 分项明细：{parts}")
    if obj.get("reason"):
        lines.append(f"- 说明：{obj['reason']}")
    lines.extend([
        "",
        "> 零膨胀归档约定：原始 `.tar.gz` 仅托管在公开 Release 资产 / Issue 附件中供复现与监督，不合入代码主分支；待独立评委补齐盲评后，仅保留几 KB 纯文本核验单同步至网站榜单。",
    ])
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="社区交付包自动体检、合规审计与真实客观分复算")
    parser.add_argument("--archive", required=True, help="压缩交付包路径（.tar.gz）")
    parser.add_argument("--manifest", required=True, help="配套 manifest.json 或 submissions/*.json 路径")
    parser.add_argument("--archive-url", default="", help="公开下载归档链接（Release URL 或 Issue 附件）")
    parser.add_argument("--issue-url", default="", help="对应 GitHub PR / Issue 公开链接")
    parser.add_argument("--skip-objective", action="store_true", help="仅执行结构与合规审计，跳过客观压测")
    parser.add_argument("--write-verified", action="store_true", help="将轻量核验单写入 community/verified/<suite>/")
    parser.add_argument("--report-out", default="", help="将 Markdown 体检报告写入指定文件")
    args = parser.parse_args()

    cfg = load_config()
    archive = Path(args.archive).resolve()
    manifest_path = Path(args.manifest).resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    suite = next((s for s in cfg["openSuites"] if s["key"] == manifest["suite"]), None)
    if suite is None:
        raise SystemExit(f"拒绝验收：基准 {manifest.get('suite')!r} 不在开放白名单内。")

    actual_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    expected_sha = manifest.get("archiveSha256", "")
    sha_ok = bool(expected_sha) and actual_sha == expected_sha

    with tempfile.TemporaryDirectory(prefix="xiaonuo-verify-") as tmp:
        tmp_path = Path(tmp)
        safe_extract(archive, tmp_path)
        pack_dir = tmp_path / "pack"
        if not pack_dir.is_dir():
            raise SystemExit("拒绝验收：归档中缺少 pack/ 根目录。")
        meta_dir = tmp_path / "meta"
        blind_map = next(meta_dir.glob("*.blind-map.json"), None) if meta_dir.is_dir() else None
        audit = audit_extracted_pack(pack_dir, suite)
        if args.skip_objective or not (sha_ok and audit["passed"]):
            objective = {
                "status": "skipped",
                "reason": "已跳过客观压测（--skip-objective 或前置审计未通过）。",
            }
        else:
            objective = try_objective_score(pack_dir, blind_map, suite, manifest)

    if not sha_ok or not audit["passed"] or objective.get("status") == "failed":
        status = "rejected"
    elif objective.get("status") == "passed":
        status = "verified_objective"
    else:
        status = "pending_review"

    record = {
        "schemaVersion": 1,
        "submissionId": manifest["submissionId"],
        "verifiedAt": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "suite": suite["key"],
        "suiteName": suite["name"],
        "suiteVersion": manifest.get("suiteVersion", suite["version"]),
        "model": manifest["model"],
        "effort": manifest.get("effort", "high"),
        "harness": manifest["harness"],
        "contributor": manifest["contributor"],
        "contributorUrl": manifest.get("contributorUrl", ""),
        "submittedAt": manifest.get("submittedAt", ""),
        "packId": manifest.get("packId", ""),
        "seedIndices": manifest.get("seedIndices"),
        "archiveSha256": actual_sha,
        "sha256Matched": sha_ok,
        "archiveSizeBytes": archive.stat().st_size,
        "archiveUrl": args.archive_url or manifest.get("archiveUrl", ""),
        "issueUrl": args.issue_url,
        "note": manifest.get("note", ""),
        "audit": audit,
        "objective": objective,
        "blind": {
            "status": "pending",
            "score": None,
            "judges": [],
        },
        "totalScore": None,
    }

    report = render_report(record)
    if args.report_out:
        Path(args.report_out).write_text(report, encoding="utf-8")

    if args.write_verified:
        out_dir = HERE / "verified" / suite["key"]
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{record['submissionId']}.json"
        out_file.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已写入轻量核验单：{out_file}")

    print(report)
    if status == "rejected":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
