#!/usr/bin/env python3
"""开源硬件发布前审查 Agent —— 发布前静态审查工具（仅 Python 标准库）。

审查一个硬件项目文件夹，检查：
  1. BOM CSV 完整性（缺 MPN / 封装 footprint / 数量 qty）
  2. 位号（designator）重复、位号个数与 qty 不一致
  3. 3D 模型引用缺失 / 指向不存在的文件
  4. LICENSE 许可证文件是否存在、是否为空、是否可识别
  5. README 与发布文档（CHANGELOG / release 说明）是否齐全
  6. 停产风险关键词（obsolete / EOL / NRND / 停产 等）

输出 Markdown + JSON 报告，每条发现带 severity（error / warning / info）。

用法：
    python3 hw_audit.py <项目文件夹> [--out-dir reports] [--format both|md|json] [--strict]

退出码：0 = 无 error（--strict 时无 warning 也才为 0）；1 = 存在 error；2 = 参数/路径错误。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

TOOL_NAME = "开源硬件发布前审查 Agent"
TOOL_VERSION = "1.0.0"

SEVERITIES = ("error", "warning", "info")
SCORE_PENALTY = {"error": 15, "warning": 5, "info": 1}

# BOM 表头别名（归一化后匹配：小写、去空格/下划线/连字符）
COLUMN_ALIASES: dict[str, set[str]] = {
    "designator": {"designator", "ref", "reference", "refdes", "位号", "标号", "位号标识"},
    "mpn": {
        "mpn", "manufacturerpartnumber", "manufacturerpart", "partnumber",
        "manufacturerpn", "型号", "料号", "器件型号", "制造商型号",
    },
    "footprint": {"footprint", "package", "封装", "封装形式"},
    "qty": {"qty", "quantity", "count", "数量", "用量"},
    "value": {"value", "comment", "值", "参数值", "规格"},
    "model3d": {
        "3dmodel", "model3d", "3d", "model", "step", "stp",
        "3d模型", "模型", "三维模型",
    },
    "description": {"description", "desc", "note", "notes", "status", "lifecycle", "描述", "备注", "状态", "生命周期"},
}

# 停产风险关键词：(关键词, severity)
OBSOLETE_KEYWORDS: list[tuple[str, str]] = [
    ("obsolete", "error"),
    ("discontinued", "error"),
    ("end of life", "error"),
    ("eol", "error"),
    ("停产", "error"),
    ("已淘汰", "error"),
    ("nrnd", "warning"),
    ("not recommended for new design", "warning"),
    ("not recommended", "warning"),
    ("不推荐用于新设计", "warning"),
    ("不推荐", "warning"),
    ("last time buy", "warning"),
    ("ltb", "warning"),
]

LICENSE_FILENAMES = {"license", "license.md", "license.txt", "copying", "copying.md", "copying.txt"}
LICENSE_MARKERS = {
    "MIT": ("mit license", "permission is hereby granted, free of charge"),
    "Apache-2.0": ("apache license", "version 2.0"),
    "GPL": ("gnu general public license",),
    "BSD": ("redistribution and use in source and binary forms",),
    "CERN-OHL": ("cern open hardware licence", "cern open hardware license"),
}

README_SECTIONS: list[tuple[str, tuple[str, ...]]] = [
    ("项目介绍/功能", ("介绍", "功能", "overview", "features", "简介")),
    ("硬件说明", ("硬件", "原理图", "pcb", "hardware", "bom")),
    ("使用/复现方法", ("使用", "复现", "安装", "焊接", "usage", "getting started", "build")),
    ("许可证", ("许可证", "license", "开源协议")),
]

RELEASE_DOC_PATTERNS = (
    "changelog.md", "changelog.txt", "changelog",
    "release.md", "releases.md", "release-notes.md", "发布说明.md", "更新日志.md",
)


@dataclass
class Finding:
    code: str
    severity: str  # error | warning | info
    category: str
    message: str
    location: str = ""
    suggestion: str = ""


@dataclass
class AuditResult:
    project: str
    project_name: str
    tool: str = TOOL_NAME
    tool_version: str = TOOL_VERSION
    generated_at: str = ""
    bom_file: str | None = None
    bom_rows: int = 0
    score: int = 100
    status: str = "PASS"  # PASS | WARN | FAIL
    summary: dict[str, int] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)

    def to_dict(self) -> dict:
        data = asdict(self)
        return data


def _normalize_header(header: str) -> str:
    return re.sub(r"[\s_\-./()（）]+", "", header.strip().lower())


def _read_text(path: Path) -> str:
    """优先 UTF-8（兼容 BOM），失败时回退 GB18030，覆盖国内 EDA 导出编码。"""
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def find_bom_file(root: Path) -> Path | None:
    """优先找文件名含 bom 的 CSV；否则找表头含位号列的 CSV。"""
    csv_files = sorted(p for p in root.rglob("*.csv") if p.is_file())
    csv_files += sorted(p for p in root.rglob("*.CSV") if p.is_file() and p not in csv_files)
    for path in csv_files:
        if "bom" in path.name.lower():
            return path
    for path in csv_files:
        try:
            first_line = _read_text(path).splitlines()[0] if _read_text(path).splitlines() else ""
        except OSError:
            continue
        headers = {_normalize_header(h) for h in re.split(r"[,;\t]", first_line)}
        if headers & COLUMN_ALIASES["designator"]:
            return path
    return None


def _map_columns(fieldnames: list[str]) -> dict[str, str]:
    """把实际表头映射到逻辑列名 {逻辑名: 实际表头}。"""
    mapping: dict[str, str] = {}
    for raw in fieldnames:
        if raw is None:
            continue
        normalized = _normalize_header(raw)
        for logical, aliases in COLUMN_ALIASES.items():
            if normalized in aliases and logical not in mapping:
                mapping[logical] = raw
                break
    return mapping


def _split_designators(cell: str) -> list[str]:
    return [t for t in re.split(r"[,;，；\s]+", cell.strip()) if t]


def _check_obsolete(text: str, location: str, findings: list[Finding], seen: set[tuple[str, str]]) -> None:
    lowered = text.lower()
    for keyword, severity in OBSOLETE_KEYWORDS:
        # 英文短词用词边界匹配，避免误伤（如 "eol" 出现在其它单词里）
        if re.fullmatch(r"[a-z ]+", keyword):
            hit = re.search(rf"\b{re.escape(keyword)}\b", lowered) is not None
        else:
            hit = keyword in text
        if hit and (location, keyword) not in seen:
            seen.add((location, keyword))
            findings.append(Finding(
                code="OBSOLETE_RISK",
                severity=severity,
                category="停产风险",
                message=f"检出停产风险关键词「{keyword}」：{text.strip()[:80]}",
                location=location,
                suggestion="确认器件生命周期状态；如已停产/NRND，请更换在产替代料并更新 BOM。",
            ))
            return  # 同一位置只报最严重的一条（关键词表已按严重度排序）


def audit_bom(root: Path, result: AuditResult) -> None:
    findings = result.findings
    bom_path = find_bom_file(root)
    if bom_path is None:
        findings.append(Finding(
            code="BOM_MISSING", severity="error", category="BOM 完整性",
            message="项目中未找到 BOM CSV 文件（文件名含 bom 的 .csv，或表头含位号列的 .csv）。",
            location=str(root),
            suggestion="从嘉立创EDA 导出 BOM 为 CSV 并放入项目文件夹（如 bom.csv）。",
        ))
        return

    result.bom_file = str(bom_path.relative_to(root)) if bom_path.is_relative_to(root) else str(bom_path)
    text = _read_text(bom_path)
    # 兼容分号分隔的导出
    sample = text.splitlines()[0] if text.splitlines() else ""
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    if not reader.fieldnames:
        findings.append(Finding(
            code="BOM_EMPTY", severity="error", category="BOM 完整性",
            message="BOM 文件为空或无表头。", location=result.bom_file,
            suggestion="重新导出包含表头的 BOM CSV。",
        ))
        return

    columns = _map_columns([h for h in reader.fieldnames if h])
    for logical, label in (("designator", "位号 designator"), ("mpn", "MPN 型号"),
                           ("footprint", "封装 footprint"), ("qty", "数量 qty")):
        if logical not in columns:
            findings.append(Finding(
                code="BOM_COLUMN_MISSING", severity="error", category="BOM 完整性",
                message=f"BOM 缺少必需列：{label}。",
                location=result.bom_file,
                suggestion=f"在 BOM 中补充 {label} 列后重新导出。",
            ))
    if "model3d" not in columns:
        findings.append(Finding(
            code="MODEL3D_COLUMN_MISSING", severity="warning", category="3D 模型",
            message="BOM 无 3D 模型引用列，无法核对器件 3D 模型是否齐全。",
            location=result.bom_file,
            suggestion="为 BOM 增加 3D Model 列，填写每个器件的 .step 模型引用。",
        ))

    rows = [row for row in reader if any((v or "").strip() for v in row.values() if v is not None)]
    result.bom_rows = len(rows)
    if not rows:
        findings.append(Finding(
            code="BOM_EMPTY", severity="error", category="BOM 完整性",
            message="BOM 只有表头、没有器件行。", location=result.bom_file,
            suggestion="确认导出时选中了全部器件后重新导出。",
        ))
        return

    designator_counter: Counter[str] = Counter()
    obsolete_seen: set[tuple[str, str]] = set()

    for index, row in enumerate(rows, start=2):  # CSV 第 1 行是表头
        loc = f"{result.bom_file}:L{index}"

        def cell(logical: str) -> str:
            header = columns.get(logical)
            return (row.get(header) or "").strip() if header else ""

        designators = _split_designators(cell("designator")) if "designator" in columns else []
        if "designator" in columns and not designators:
            findings.append(Finding(
                code="DESIGNATOR_MISSING", severity="error", category="BOM 完整性",
                message="该行位号为空。", location=loc,
                suggestion="填写位号（如 R1），位号是贴片与维修定位的唯一标识。",
            ))
        designator_counter.update(designators)
        label = ",".join(designators) if designators else f"第{index}行"

        if "mpn" in columns and not cell("mpn"):
            findings.append(Finding(
                code="MPN_MISSING", severity="error", category="BOM 完整性",
                message=f"器件 {label} 缺 MPN（制造商型号），无法采购/替代核对。",
                location=loc, suggestion="补齐制造商完整型号，如 RC0603FR-0710KL。",
            ))
        if "footprint" in columns and not cell("footprint"):
            findings.append(Finding(
                code="FOOTPRINT_MISSING", severity="error", category="BOM 完整性",
                message=f"器件 {label} 缺封装 footprint，无法核对焊盘与贴片。",
                location=loc, suggestion="补齐封装，如 0603 / SOT-23-5 / QFN-32。",
            ))

        qty_value: int | None = None
        if "qty" in columns:
            raw_qty = cell("qty")
            if not raw_qty:
                findings.append(Finding(
                    code="QTY_MISSING", severity="error", category="BOM 完整性",
                    message=f"器件 {label} 缺数量 qty。", location=loc,
                    suggestion="填写该行器件数量（正整数）。",
                ))
            else:
                try:
                    qty_float = float(raw_qty)
                    if qty_float != int(qty_float) or qty_float <= 0:
                        raise ValueError
                    qty_value = int(qty_float)
                except ValueError:
                    findings.append(Finding(
                        code="QTY_INVALID", severity="error", category="BOM 完整性",
                        message=f"器件 {label} 数量 qty「{raw_qty}」不是正整数。",
                        location=loc, suggestion="数量应为正整数，如 4。",
                    ))
        if qty_value is not None and designators and qty_value != len(designators):
            findings.append(Finding(
                code="QTY_MISMATCH", severity="warning", category="BOM 完整性",
                message=f"器件 {label} 位号个数（{len(designators)}）与 qty（{qty_value}）不一致。",
                location=loc, suggestion="核对位号列表与数量，避免少贴/多贴。",
            ))

        if "model3d" in columns:
            model_ref = cell("model3d")
            if not model_ref:
                findings.append(Finding(
                    code="MODEL3D_MISSING", severity="warning", category="3D 模型",
                    message=f"器件 {label} 缺 3D 模型引用，结构干涉检查会漏检。",
                    location=loc, suggestion="补充 .step 模型引用，如 models/R_0603.step。",
                ))
            elif "/" in model_ref or "\\" in model_ref:
                model_path = (root / model_ref.replace("\\", "/"))
                alt_path = (bom_path.parent / model_ref.replace("\\", "/"))
                if not model_path.exists() and not alt_path.exists():
                    findings.append(Finding(
                        code="MODEL3D_FILE_NOT_FOUND", severity="warning", category="3D 模型",
                        message=f"器件 {label} 的 3D 模型引用「{model_ref}」指向不存在的文件。",
                        location=loc, suggestion="把模型文件放入项目，或修正引用路径。",
                    ))

        # 停产风险：扫描整行文本（描述/状态/型号等任意列）
        row_text = " ".join((v or "") for v in row.values() if v)
        _check_obsolete(row_text, loc, findings, obsolete_seen)

    for designator, count in sorted(designator_counter.items()):
        if count > 1:
            findings.append(Finding(
                code="DESIGNATOR_DUPLICATE", severity="error", category="位号重复",
                message=f"位号 {designator} 在 BOM 中出现 {count} 次，贴片/维修定位会冲突。",
                location=result.bom_file,
                suggestion="在原理图中重新标注（Annotate）确保位号唯一后重新导出 BOM。",
            ))


def audit_license(root: Path, result: AuditResult) -> None:
    findings = result.findings
    license_path = next(
        (p for p in sorted(root.iterdir()) if p.is_file() and p.name.lower() in LICENSE_FILENAMES),
        None,
    )
    if license_path is None:
        findings.append(Finding(
            code="LICENSE_MISSING", severity="error", category="许可证",
            message="项目根目录无 LICENSE / COPYING 许可证文件，开源发布时他人无权使用/复现。",
            location=str(root),
            suggestion="添加 LICENSE 文件并写明许可证全文（如 MIT / Apache-2.0 / CERN-OHL）。",
        ))
        return
    content = _read_text(license_path)
    if len(content.strip()) < 50:
        findings.append(Finding(
            code="LICENSE_EMPTY", severity="warning", category="许可证",
            message=f"许可证文件 {license_path.name} 内容过短（{len(content.strip())} 字符），疑似未写全文。",
            location=license_path.name, suggestion="写入许可证标准全文，而不只是许可证名称。",
        ))
        return
    lowered = content.lower()
    recognized = [name for name, markers in LICENSE_MARKERS.items()
                  if any(marker in lowered for marker in markers)]
    if recognized:
        findings.append(Finding(
            code="LICENSE_OK", severity="info", category="许可证",
            message=f"许可证文件 {license_path.name} 已识别为 {'/'.join(recognized)}。",
            location=license_path.name,
        ))
    else:
        findings.append(Finding(
            code="LICENSE_UNRECOGNIZED", severity="warning", category="许可证",
            message=f"许可证文件 {license_path.name} 存在，但未识别出常见许可证文本（MIT/Apache/GPL/BSD/CERN-OHL）。",
            location=license_path.name, suggestion="确认使用的是标准许可证全文，避免自创条款造成合规歧义。",
        ))


def audit_docs(root: Path, result: AuditResult) -> None:
    findings = result.findings
    readme = next(
        (p for p in sorted(root.iterdir())
         if p.is_file() and p.name.lower() in {"readme.md", "readme.txt", "readme"}),
        None,
    )
    if readme is None:
        findings.append(Finding(
            code="README_MISSING", severity="error", category="发布文档",
            message="项目根目录无 README，他人无法了解项目用途与复现方法。",
            location=str(root),
            suggestion="添加 README.md：项目介绍、硬件说明、使用/复现方法、许可证。",
        ))
    else:
        content = _read_text(readme)
        if len(content.strip()) < 200:
            findings.append(Finding(
                code="README_TOO_SHORT", severity="warning", category="发布文档",
                message=f"README 内容过短（{len(content.strip())} 字符），不足以支撑他人复现。",
                location=readme.name,
                suggestion="补充项目介绍、硬件说明、使用/复现方法与许可证章节。",
            ))
        lowered = content.lower()
        for section, keywords in README_SECTIONS:
            if not any(kw.lower() in lowered for kw in keywords):
                findings.append(Finding(
                    code="README_SECTION_MISSING", severity="warning", category="发布文档",
                    message=f"README 缺「{section}」相关内容。",
                    location=readme.name,
                    suggestion=f"在 README 中增加「{section}」章节。",
                ))

    release_doc = None
    for candidate in root.rglob("*"):
        if candidate.is_file() and candidate.name.lower() in RELEASE_DOC_PATTERNS:
            release_doc = candidate
            break
    if release_doc is None:
        findings.append(Finding(
            code="RELEASE_DOC_MISSING", severity="warning", category="发布文档",
            message="未找到 CHANGELOG / 发布说明文档，版本变更无从追溯。",
            location=str(root),
            suggestion="添加 CHANGELOG.md，记录每个版本的硬件/BOM 变更。",
        ))


def audit_project(project_dir: str | Path) -> AuditResult:
    root = Path(project_dir).expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"项目文件夹不存在或不是目录：{root}")
    result = AuditResult(
        project=str(root),
        project_name=root.name,
        generated_at=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    )
    audit_bom(root, result)
    audit_license(root, result)
    audit_docs(root, result)

    order = {name: i for i, name in enumerate(SEVERITIES)}
    result.findings.sort(key=lambda f: (order[f.severity], f.category, f.code, f.location))
    result.summary = {sev: sum(1 for f in result.findings if f.severity == sev) for sev in SEVERITIES}
    result.score = max(0, 100 - sum(SCORE_PENALTY[f.severity] for f in result.findings
                                     if f.code != "LICENSE_OK"))
    result.status = "FAIL" if result.summary["error"] else ("WARN" if result.summary["warning"] else "PASS")
    return result


def render_markdown(result: AuditResult) -> str:
    status_zh = {"PASS": "✅ 通过", "WARN": "⚠️ 有警告", "FAIL": "❌ 不通过"}[result.status]
    lines = [
        f"# 硬件发布前审查报告：{result.project_name}",
        "",
        f"- 工具：{result.tool} v{result.tool_version}",
        f"- 生成时间：{result.generated_at}",
        f"- 项目路径：`{result.project}`",
        f"- BOM 文件：`{result.bom_file or '未找到'}`（器件行 {result.bom_rows}）",
        f"- 结论：**{status_zh}**（{result.status}）　评分：**{result.score}/100**",
        f"- 发现统计：error {result.summary.get('error', 0)} · "
        f"warning {result.summary.get('warning', 0)} · info {result.summary.get('info', 0)}",
        "",
        "评分规则：100 分起扣，error −15、warning −5、info −1（许可证识别成功不扣分），最低 0 分。",
        "",
    ]
    if not result.findings:
        lines += ["无任何发现，项目可发布。", ""]
    for severity, title in (("error", "❌ Error（必须修复）"),
                            ("warning", "⚠️ Warning（建议修复）"),
                            ("info", "ℹ️ Info（提示）")):
        group = [f for f in result.findings if f.severity == severity]
        if not group:
            continue
        lines += [f"## {title}（{len(group)}）", "",
                  "| 代码 | 类别 | 位置 | 问题 | 建议 |",
                  "|---|---|---|---|---|"]
        for f in group:
            def esc(text: str) -> str:
                return text.replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| `{f.code}` | {esc(f.category)} | `{esc(f.location)}` | "
                f"{esc(f.message)} | {esc(f.suggestion)} |"
            )
        lines.append("")
    lines += [
        "---",
        "本报告由静态审查生成：停产风险为关键词提示，需人工核对器件生命周期；",
        "3D 模型仅核对引用与文件存在性，不做结构干涉仿真。",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hw_audit.py",
        description=f"{TOOL_NAME}：审查硬件项目文件夹并输出 Markdown + JSON 报告。",
    )
    parser.add_argument("project", help="硬件项目文件夹路径")
    parser.add_argument("--out-dir", default="reports", help="报告输出目录（默认 reports/）")
    parser.add_argument("--format", choices=("both", "md", "json"), default="both",
                        help="报告格式（默认 both）")
    parser.add_argument("--strict", action="store_true", help="严格模式：有 warning 也返回退出码 1")
    args = parser.parse_args(argv)

    try:
        result = audit_project(args.project)
    except NotADirectoryError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    if args.format in ("both", "md"):
        md_path = out_dir / "audit-report.md"
        md_path.write_text(render_markdown(result), encoding="utf-8")
        written.append(md_path)
    if args.format in ("both", "json"):
        json_path = out_dir / "audit-report.json"
        json_path.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        written.append(json_path)

    print(f"[{result.status}] {result.project_name} 评分 {result.score}/100 · "
          f"error {result.summary['error']} · warning {result.summary['warning']} · "
          f"info {result.summary['info']}")
    for path in written:
        print(f"报告已写入：{path}")
    if result.summary["error"] or (args.strict and result.summary["warning"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
