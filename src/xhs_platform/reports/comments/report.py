"""Evidence-linked Markdown and immutable publication through the existing registry."""

import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from xhs_platform.contracts.core import CoreError
from xhs_platform.reports.datasets.package import sha
from xhs_platform.reports.runs.files import atomic_json, read_json
from xhs_platform.reports.runs.lifecycle import artifact_hashes, run_lock
from xhs_platform.reports.runs.snapshot import verify_input
from .analysis import aggregate


def escape(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def render(run, stats):
    run = Path(run)
    state = read_json(run / "run.json")
    coverage = read_json(run / "input/coverage.json")
    req = state["request"]
    payload = read_json(run / "input/request.json")
    lines = [
        f"# {req['title']}",
        "",
        f"研究问题：{req['question']}",
        "",
        f"任务：`{req['task_id']}`；数据截止：{read_json(run / 'input/manifest.json')['data_cutoff_at']}。",
        "",
        "## 采集与分析覆盖",
        "",
        f"计划 {coverage['planned']} 篇；达到配置深度 {coverage['completed']} 篇；有返回 {coverage['attempted']} 篇；有评论样本 {coverage['with_samples']} 篇。",
        f"一级 {coverage['root_count']} 条，回复 {coverage['reply_count']} 条；已审阅 {stats['reviewed']}/{stats['analyzable']} 条可分析评论，待审阅 {stats['unprocessed']} 条，正文缺口 {stats['content_gaps']} 条。",
        f"可去重评论账号 {stats['known_participants']} 个（按评论用户ID去重，只排除已确认作者）；作者上下文 {stats['author_context_comments']} 条。作者ID尚未与评论用户ID对齐的笔记 {stats['author_identity_unknown_notes']} 篇，这些笔记不能可靠区分作者与外部用户。",
        "",
        "范围："
        + (
            "单篇公开可访问评论，未完成的一级/回复仍保留缺口。"
            if payload["mode"] == "single"
            else f"关键词{payload['keyword']}，{payload['scope']}计划；点赞来自本次发现样本，只是采集优先级，不代表全站排名。"
        ),
        "",
        "## 用户需求线索",
        "",
    ]
    if not stats["themes"]:
        lines += ["当前没有已验证引文支持的需求主题；不据此判断用户没有需求。", ""]
    if payload["mode"] == "keyword":
        discovery = coverage.get("discovery", {})
        lines += [
            f"候选目标 {discovery.get('target', payload.get('candidate_target', '未知'))}；实际发现 {coverage.get('discovered', coverage['planned'])}；本次排除 {coverage.get('excluded', 0)}；未开始 {coverage.get('unstarted', 0)}；核实0评论 {coverage.get('verified_zero', 0)}。发现阶段存在缺口：{discovery.get('incomplete', False)}。候选目标是本次预算配置，不代表全平台笔记总量。",
            "",
        ]
    for t in stats["themes"]:
        lines += [
            f"### {t['title']}",
            "",
            f"证据评论 {t['comment_count']} 条 / 笔记 {t['note_count']} 篇 / 可去重账号 {t['known_user_count']} 个；身份缺失评论 {t['unknown_user_comments']} 条；作者上下文 {t['author_context_count']} 条。",
            "",
            *t["summaries"],
            "",
        ]
        if t["suggestions"]:
            lines += ["待验证的产品方向：", *t["suggestions"], ""]
        for e in t["evidence"]:
            note, comment = e["comment_key"].split("/", 1)
            lines += [
                f"- [原笔记](https://www.xiaohongshu.com/explore/{note}) · 评论 `{comment}` · 冻结引用 `{e['comment_key']}`",
                "",
            ]
            lines += ["> " + part for part in e["quote"].splitlines()] + [""]
    lines += [
        "## 笔记处理明细",
        "",
        "| 笔记 | 状态 | 一级/回复 | 结束依据或缺口 |",
        "|---|---|---|---|",
    ]
    for t in coverage["targets"]:
        c = t["coverage_json"]
        lines.append(
            f"| {escape(t['note_id'])} | {escape(t['status'])} | {c.get('root_count', 0)}/{c.get('reply_count', 0)} | {escape(t.get('stop_reason') or ('未开始' if not c else '处理中'))}；一级结束={c.get('root_end', '未知')}；未完回复线程={len(c.get('open_reply_roots', []))}；页面计数差={c.get('count_difference', '未知')} |"
        )
    if stats.get("analysis_notes"):
        lines += ["", "## 分析备注", "", *stats["analysis_notes"]]
    lines += [
        "",
        "## 结论的适用范围",
        "",
        "主题、产品方向和未满足需求是Codex基于原文作出的研究判断；统计由程序按ID集合计算。点赞不是独立用户数或付费意愿，未采集和未分析部分不能推断。报告保留本次冻结事实；重新分析生成新版本，不修改原评论。",
        "",
    ]
    return "\n".join(lines)


def finalize(run, draft=None, sources=None):
    run = Path(run)
    with run_lock(run):
        state = read_json(run / "run.json")
        verify_input(run, require_current_skill=False)
        from xhs_platform.reports.runs.lifecycle import verify_report_files

        if state["status"] in ("completed", "register_pending"):
            if draft and sha(Path(draft).read_bytes()) != state["report_sha256"]:
                raise CoreError("REPORT_ALREADY_PUBLISHED", "conflict")
            return verify_report_files(run)
        # Deterministic renderer owns quotes/counts; free-form text remains in validated themes.
        if draft is not None:
            raise CoreError("COMMENT_USE_VALIDATED_ANALYSIS", "validation")
        stats = aggregate(run)
        atomic_json(run / "analysis/summary.json", stats)
        content = render(run, stats)
        name = "笔记评论需求研究_" + state["run_id"] + ".md"
        temporary = run / (".draft-" + uuid4().hex)
        try:
            temporary.write_text(content)
            os.link(temporary, run / name)
        finally:
            temporary.unlink(missing_ok=True)
        state.update(
            status="register_pending",
            stage="register",
            report_path=name,
            report_sha256=sha(content.encode()),
            sources_sha256=sha((run / "sources.json").read_bytes()),
            generated_at=datetime.now(UTC).isoformat(),
            artifacts=artifact_hashes(run),
        )
        atomic_json(run / "run.json", state)
        return verify_report_files(run)
