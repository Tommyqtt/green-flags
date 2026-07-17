"""Unit tests for the canonical Markdown report renderer."""

import json
from datetime import UTC, datetime
from pathlib import Path

from greenflags.reporting import (
    render_report_markdown,
    report_payload_with_markdown,
    write_report_audit_files,
)
from greenflags.schemas import Citation, Platform, Report, ReportSection, WebCitation, WebSourceType


def _sample_report() -> Report:
    return Report(
        title="日本签证避雷报告",
        summary="用户帖子集中提到材料真实性和领区要求。建议先核对官方材料口径，再决定是否找代办。",
        scope_note="先按普通旅游签证场景总结",
        sections=[
            ReportSection(
                heading="材料造假风险",
                risk_level="high",
                description="帖子显示，代办建议使用不真实材料会放大拒签风险。",
                recommended_action="拒绝任何虚假流水或不真实在职证明，逐项核对领区材料。",
                citations=[
                    Citation(
                        platform=Platform.XHS,
                        author_pseudonym="用户A",
                        excerpt="代办机构让人补假流水",
                        url="https://example.com/p1",
                        upvotes=42,
                    )
                ],
                web_citations=[
                    WebCitation(
                        source_name="使领馆示例页",
                        source_type=WebSourceType.OFFICIAL,
                        title="日本签证材料说明",
                        excerpt="官方材料清单和照片规格需要核对",
                        url="https://example.com/official",
                        trust_score=0.95,
                    )
                ],
            ),
            ReportSection(
                heading="领区口径不一致",
                risk_level="medium",
                description="不同领区对材料细节的要求可能不同。",
                recommended_action="提交前按自己的户籍、工作地和递签地核对领区说明。",
                citations=[
                    Citation(
                        platform=Platform.ZHIHU,
                        author_pseudonym="用户B",
                        excerpt="领区差异没核对",
                        url="https://example.com/p2",
                    )
                ],
            ),
        ],
        sources_used=8,
        web_sources_used=1,
        generated_at=datetime(2026, 6, 19, 12, 0, tzinfo=UTC),
    )


def test_render_report_markdown_includes_report_artifact_sections():
    markdown = render_report_markdown(_sample_report())

    assert markdown.startswith("# 日本签证避雷报告")
    assert "## Evidence Snapshot" in markdown
    assert "Web sources reviewed" in markdown
    assert "```mermaid" in markdown
    assert "pie showData" in markdown
    assert '"High": 1' in markdown
    assert '"Medium": 1' in markdown
    assert "## Risk Matrix" in markdown
    assert "| 1 | 高风险 | 材料造假风险 |" in markdown
    assert "[^1]" in markdown
    assert "[^w1]" in markdown
    assert '[^1]: [xhs] 用户A, 42 upvotes: "代办机构让人补假流水"' in markdown
    assert '[^w1]: [official] 使领馆示例页 / 日本签证材料说明' in markdown
    assert "## Method Notes" in markdown


def test_report_payload_with_markdown_preserves_json_fields():
    payload = report_payload_with_markdown(_sample_report())

    assert payload["title"] == "日本签证避雷报告"
    assert payload["sections"][0]["risk_level"] == "high"
    assert payload["markdown"].startswith("# 日本签证避雷报告")


def test_write_report_audit_files_persists_markdown_and_json(tmp_path):
    payload = report_payload_with_markdown(_sample_report())

    audited = write_report_audit_files(
        payload,
        query="我想避雷办理日本签证",
        platforms=["xhs", "zhihu"],
        session_id="test-session",
        audit_dir=tmp_path,
    )

    markdown_path = Path(audited["audit"]["markdown_path"])
    json_path = Path(audited["audit"]["json_path"])

    assert markdown_path.exists()
    assert json_path.exists()
    assert markdown_path.read_text(encoding="utf-8").startswith("# 日本签证避雷报告")

    sidecar = json.loads(json_path.read_text(encoding="utf-8"))
    assert sidecar["query"] == "我想避雷办理日本签证"
    assert sidecar["platforms"] == ["xhs", "zhihu"]
    assert sidecar["report"]["audit"]["markdown_path"] == audited["audit"]["markdown_path"]
