#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""社区三方贡献一键封包与本地预检工具（零 Git 膨胀方案）。

用途：
  将选手通过各基准 `src/scoring/judge_pack.py` 生成的双区匿名包，
  打包为单个干净的 `.tar.gz` 压缩归档 + 2~4 KB 的纯文本 `manifest.json`，
  并执行本地合规预检，避免将大体积二进制/日志直接合入主仓库 Git 历史。

示例：
  python community/pack_submission.py \
    --suite global-settle \
    --pack-dir global-settle-xiaonuo/leaderboard/blind/<pack_id> \
    --model "DeepSeek-V4" \
    --effort high \
    --harness "claude-code" \
    --contributor "your-github-id"
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import tarfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
CONFIG_PATH = HERE / "suites-config.json"

SKIP_NAMES = {"__pycache__", ".DS_Store", "Thumbs.db", ".pytest_cache", ".mypy_cache"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".pyd", ".tmp"}
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024  # 20 MB，兼容 GitHub Issue 25 MB 附件上限


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def find_open_suite(cfg: dict, suite_key: str) -> dict:
    for item in cfg["openSuites"]:
        if suite_key in {item["key"], item["dir"], Path(item["dir"]).name}:
            return item
    closed = {c["key"]: c["reason"] for c in cfg.get("closedSuites", [])}
    if suite_key in closed:
        raise SystemExit(f"错误：基准 {suite_key} 暂未开放三方贡献（原因：{closed[suite_key]}）")
    known = ", ".join(s["key"] for s in cfg["openSuites"])
    raise SystemExit(f"错误：未知的开放基准 {suite_key!r}，第一批开放列表：{known}")


def sanitize_slug(raw: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", raw.strip()).strip("-._")
    return slug[:64] or "unknown"


def find_blind_map(suite_dir: Path, pack_id: str) -> Path | None:
    maps_dir = suite_dir / "leaderboard" / "blind-maps"
    if not maps_dir.is_dir():
        return None
    matches = sorted(maps_dir.glob(f"*{pack_id}*.blind-map.json"))
    return matches[0] if matches else None


def quick_scan_pack(pack_dir: Path, forbidden_paths: list[str]) -> dict:
    """检查双区结构、token 自报、会话轨迹以及明显禁区读取痕迹。"""
    files = [
        p for p in pack_dir.rglob("*")
        if p.is_file() and p.name not in SKIP_NAMES and p.suffix.lower() not in SKIP_SUFFIXES
        and not any(part in SKIP_NAMES for part in p.parts)
    ]
    rels = [p.relative_to(pack_dir).as_posix() for p in files]
    has_sealed = any(r.startswith("sealed/") for r in rels)
    has_readable = any(not r.startswith("sealed/") for r in rels)
    has_token_usage = any("token_usage" in r for r in rels)
    session_files = [
        p for p in files
        if p.relative_to(pack_dir).as_posix().startswith("sealed/")
        and (p.suffix.lower() in {".jsonl", ".log", ".json", ".txt"} and any(
            kw in p.name.lower() for kw in ("session", "trace", "transcript", "conversation", "chat")
        ))
    ]

    warnings: list[str] = []
    if not has_sealed:
        warnings.append("未发现 sealed/ 离线统分封存区，请确认是使用官方 judge_pack.py 生成的双区匿名包。")
    if not has_readable:
        warnings.append("未发现顶层盲评可读区文件。")
    if not has_token_usage:
        warnings.append("未在包内发现 token_usage 记录（不影响客观分，但建议如实填写）。")
    if not session_files:
        warnings.append("sealed/ 中未检测到明显的会话轨迹文件（建议在 judge_pack 时传入底层会话日志以提高可信度）。")

    # 精准扫描工具调用参数中的禁区路径（解析 JSONL 的 tool_calls/tool_use，避免误伤文档或文件内容输出）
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
            # 只深入工具调用节点，跳过大段 prose / content / thinking / output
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

    suspect_hits: list[dict] = []
    for sf in session_files[:10]:
        try:
            lines = sf.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            continue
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
                        suspect_hits.append({
                            "file": sf.relative_to(pack_dir).as_posix(),
                            "line": lineno,
                            "pattern": pat,
                        })
                        break
            if len(suspect_hits) >= 20:
                break

    if suspect_hits:
        warnings.append(f"在会话日志中检测到 {len(suspect_hits)} 处疑似触碰禁区路径的关键词，审核侧将重点复核。")

    # 提取会话日志里真实记录过的底层模型字段，便于核对是否与申报模型一致
    detected_models: list[str] = []
    seen_models: set[str] = set()
    for sf in session_files[:10]:
        if sf.suffix.lower() != ".jsonl":
            continue
        try:
            for line in sf.read_text(encoding="utf-8", errors="ignore").splitlines():
                obj = json.loads(line)
                if isinstance(obj, dict):
                    val = obj.get("model")
                    if isinstance(val, str) and val.strip() and val.strip() not in seen_models:
                        seen_models.add(val.strip())
                        detected_models.append(val.strip())
        except Exception:
            continue

    return {
        "fileCount": len(files),
        "hasSealed": has_sealed,
        "hasReadable": has_readable,
        "hasTokenUsage": has_token_usage,
        "sessionLogCount": len(session_files),
        "detectedModels": detected_models[:10],
        "suspectHits": suspect_hits,
        "warnings": warnings,
        "precheckPassed": has_sealed and has_readable,
    }


def check_draft_empty(suite_dir: Path) -> bool:
    draft = suite_dir / "draft"
    if not draft.exists():
        return True
    remaining = [p for p in draft.rglob("*") if p.is_file() and p.name != ".gitkeep"]
    return len(remaining) == 0


def build_archive(pack_dir: Path, blind_map: Path | None, out_tar: Path) -> tuple[str, int]:
    out_tar.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out_tar, "w:gz", compresslevel=9) as tf:
        for p in sorted(pack_dir.rglob("*"), key=lambda x: x.relative_to(pack_dir).as_posix()):
            if not p.is_file():
                continue
            if p.name in SKIP_NAMES or p.suffix.lower() in SKIP_SUFFIXES:
                continue
            if any(part in SKIP_NAMES for part in p.parts):
                continue
            arcname = f"pack/{p.relative_to(pack_dir).as_posix()}"
            tf.add(p, arcname=arcname, recursive=False)
        if blind_map and blind_map.is_file():
            tf.add(blind_map, arcname=f"meta/{blind_map.name}", recursive=False)

    data = out_tar.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    return sha256, len(data)


def main() -> None:
    parser = argparse.ArgumentParser(description="将匿名盲评包压为社区提交归档并做本地预检")
    parser.add_argument("--suite", required=True, help="开放基准 key，如 global-settle / silicon-rider")
    parser.add_argument("--pack-dir", required=True, help="judge_pack.py 生成的 leaderboard/blind/<pack_id> 目录")
    parser.add_argument("--model", required=True, help="在榜模型基础名称（如 DeepSeek V4.1 Flash 1214）")
    parser.add_argument("--effort", required=True, choices=["low", "medium", "high", "xhigh", "max", "ultra"], help="显式推理强度（必填，不接受 default）")
    parser.add_argument("--harness", required=True, help="使用的客户端/底座（如 dsh / claude / codex / mcode / zcode）")
    parser.add_argument("--resolved-model", required=True, help="底座实际调用的底层模型 ID（必填，须与 hbus models 输出一致，禁止留空或写 default）")
    parser.add_argument("--provider", required=True, help="实际调用渠道/提供方（必填，如 native/deepseek-official、huaweicloud、minimax）")
    parser.add_argument("--contributor", required=True, help="贡献者署名（建议 GitHub 用户名）")
    parser.add_argument("--contributor-url", default="", help="贡献者主页链接（选填）")
    parser.add_argument("--note", default="", help="运行环境、并发情况或补充说明（选填）")
    parser.add_argument("--blind-map", default="", help="可选：显式指定 blind-map.json 路径")
    parser.add_argument("--out-dir", default="community/outbox", help="输出目录（默认 community/outbox，已忽略不入 Git）")
    args = parser.parse_args()

    cfg = load_config()
    suite = find_open_suite(cfg, args.suite)
    suite_dir = REPO_ROOT / suite["dir"]

    resolved_model = args.resolved_model.strip()
    provider = args.provider.strip()
    if not resolved_model or resolved_model.lower() in {"default", "auto", "unknown", "none"}:
        raise SystemExit("错误：--resolved-model 必须填写实际运行的底层模型 ID（不能为 default/auto/unknown）。")
    if not provider or provider.lower() in {"default", "auto", "unknown", "none"}:
        raise SystemExit("错误：--provider 必须填写实际调用渠道/厂商（如 native/deepseek-official、huaweicloud、minimax）。")

    pack_dir = Path(args.pack_dir).resolve()
    if not pack_dir.is_dir():
        raise SystemExit(f"错误：找不到匿名包目录 {pack_dir}")

    if not check_draft_empty(suite_dir):
        raise SystemExit(f"错误：{suite['dir']}/draft/ 尚未清空，请先清理临时文件后再封包。")

    pack_id = pack_dir.name
    blind_map = Path(args.blind_map).resolve() if args.blind_map else find_blind_map(suite_dir, pack_id)

    scan = quick_scan_pack(pack_dir, suite.get("forbiddenPaths", []))
    if not scan["precheckPassed"]:
        print("预检未通过：")
        for w in scan["warnings"]:
            print(f"  - {w}")
        raise SystemExit(2)

    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    submission_id = f"{suite['key']}-{sanitize_slug(args.model)}-{ts}-{pack_id[:8]}"
    out_dir = (REPO_ROOT / args.out_dir).resolve() if not Path(args.out_dir).is_absolute() else Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    archive_path = out_dir / f"{submission_id}.tar.gz"
    sha256, size_bytes = build_archive(pack_dir, blind_map, archive_path)
    if size_bytes > MAX_ARCHIVE_BYTES:
        raise SystemExit(
            f"错误：压缩包体积 {size_bytes / 1024 / 1024:.2f} MB 超过 20 MB 上限，请排查是否误包含 node_modules 或大型临时文件。"
        )

    manifest = {
        "schemaVersion": 1,
        "submissionId": submission_id,
        "submittedAt": datetime.now(timezone.utc).isoformat(),
        "suite": suite["key"],
        "suiteDir": suite["dir"],
        "suiteVersion": suite["version"],
        "model": args.model.strip(),
        "effort": args.effort.strip(),
        "harness": args.harness.strip(),
        "resolvedModel": resolved_model,
        "provider": provider,
        "contributor": args.contributor.strip(),
        "contributorUrl": args.contributor_url.strip() or (
            f"https://github.com/{args.contributor.strip().lstrip('@')}"
            if re.fullmatch(r"@?[A-Za-z0-9-]+", args.contributor.strip())
            else ""
        ),
        "packId": pack_id,
        "seedIndices": suite.get("seedIndices"),
        "archiveFile": archive_path.name,
        "archiveSha256": sha256,
        "archiveSizeBytes": size_bytes,
        "hasBlindMap": bool(blind_map and blind_map.is_file()),
        "note": args.note.strip(),
        "precheck": scan,
    }

    manifest_path = out_dir / f"{submission_id}.manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    issue_md_path = out_dir / f"{submission_id}.issue.md"
    issue_md = "\n".join([
        f"### 社区实测提交：{manifest['model']} · {suite['name']}",
        "",
        "> 请将下方的 `.tar.gz` 压缩包拖拽上传到本 Issue 正文或首条评论中（**不要**将压缩包直接提交进 Git 仓库分支）。",
        "",
        f"- 压缩包文件：`{archive_path.name}`（{size_bytes / 1024:.1f} KB）",
        f"- SHA-256：`{sha256}`",
        "",
        "```json",
        json.dumps(manifest, ensure_ascii=False, indent=2),
        "```",
        "",
    ])
    issue_md_path.write_text(issue_md, encoding="utf-8")

    print("=== 社区交付包封包完成（零 Git 膨胀模式） ===")
    print(f"提交编号：{submission_id}")
    print(f"压缩归档：{archive_path} ({size_bytes / 1024:.1f} KB)")
    print(f"轻量清单：{manifest_path}")
    print(f"Issue 模板：{issue_md_path}")
    if scan["warnings"]:
        print("\n提示信息：")
        for w in scan["warnings"]:
            print(f"  - {w}")
    print("\n下一步：")
    print(f"  1. 打开 https://github.com/{cfg['repo']}/issues/new?template=community-submission.yml")
    print(f"  2. 将 {archive_path.name} 拖入上传为 Issue 附件，并粘贴 {manifest_path.name} 的 JSON 内容。")
    print("  3. 自动校验流水线会在评论区回复合规审计与客观压测结果，通过后只将轻量核验单合入主仓。")


if __name__ == "__main__":
    main()
