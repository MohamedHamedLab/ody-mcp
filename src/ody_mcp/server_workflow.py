"""MCP tool registrations for the lean workflow profile and trusted runner."""

from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from mcp.server.mcpserver import Context

from .application.check_runner import run_checkpoint_verification_async
from .application.story_build_readiness import story_build_readiness
from .application.workflow_tools import ReviewFindingInput
from .application.workflow_tools import (
    record_checkpoint_review as record_review_and_findings,
)
from .domain.reviews import ReviewType
from .store import ProjectStore


def register_workflow_tools(
    register_tool: Callable[[], Callable[[Callable[..., Any]], Callable[..., Any]]],
    store: ProjectStore,
) -> None:
    """Register workflow-oriented MCP tools on the server."""

    @register_tool()
    def get_story_build_readiness(
        story: str | None = None,
        feature: str | None = None,
    ) -> list[dict[str, Any]]:
        """Compute dependency order, plan digests, and build readiness for Markdown delivery."""
        project_root = Path(store.get_summary().repository_root)
        return [
            step.model_dump(mode="json")
            for step in story_build_readiness(project_root, story, feature=feature)
        ]

    @register_tool()
    async def verify_checkpoint(
        commit: str = "HEAD",
        checkpoint_path: str | None = None,
        contract_id: UUID | None = None,
        contract_revision: int | None = None,
        checkpoint_id: UUID | None = None,
        check_names: list[str] | None = None,
        record_evidence: bool = True,
        register_candidate: bool = True,
        author: str = "ody-runner",
        built_summary: str | None = None,
        how_summary: str | None = None,
        acceptance_criterion_ids: list[UUID] | None = None,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Run .ody.toml checks asynchronously with progress updates and record evidence."""

        async def report(completed: int, total: int, message: str) -> None:
            if context is None:
                return
            try:
                await context.report_progress(progress=completed, total=total, message=message)
            except Exception:
                return

        result = await run_checkpoint_verification_async(
            store,
            commit=commit,
            checkpoint_path=checkpoint_path,
            contract_id=contract_id,
            contract_revision=contract_revision,
            checkpoint_id=checkpoint_id,
            check_names=check_names,
            record_evidence=record_evidence,
            register_candidate=register_candidate,
            author=author,
            built_summary=built_summary,
            how_summary=how_summary,
            acceptance_criterion_ids=acceptance_criterion_ids,
            progress_callback=report,
        )
        return result.model_dump(mode="json")

    @register_tool()
    def record_checkpoint_review(
        candidate_id: UUID,
        review_type: ReviewType,
        reviewer: str,
        summary: str,
        findings: list[ReviewFindingInput] | None = None,
    ) -> dict[str, Any]:
        """Record a review with findings and return updated acceptance readiness."""
        outcome = record_review_and_findings(
            store,
            candidate_id=candidate_id,
            review_type=review_type,
            reviewer=reviewer,
            summary=summary,
            findings=findings or (),
        )
        return outcome.model_dump(mode="json")
