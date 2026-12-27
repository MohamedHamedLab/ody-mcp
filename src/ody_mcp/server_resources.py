"""Read-only MCP Resources and reusable Prompts for Ody MCP."""

import json
from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from .application.engineering_handoff import get_engineering_handoff
from .application.feature_map import read_delivery_with_feature_maps
from .store import ProjectStore, SchemaUpgradeRequiredError


def _json_text(payload: Any) -> str:
    return json.dumps(payload, indent=2, default=str)


def register_resources_and_prompts(
    server: MCPServer,
    store: ProjectStore,
    profile: str,
) -> None:
    """Register core read-only resources and workflow prompts on ``server``."""

    @server.resource(
        "ody://project/summary",
        name="project_summary",
        title="Project summary",
        description="Persistent project identity, schema version, graph revision, and profile.",
        mime_type="application/json",
    )
    def project_summary_resource() -> str:
        summary = store.get_summary(tolerate_incompatible=True).model_copy(
            update={"profile": profile}
        )
        return _json_text(summary.model_dump(mode="json"))

    @server.resource(
        "ody://engineering/handoff",
        name="engineering_handoff",
        title="Engineering handoff",
        description="Bounded read-only context bundle for resuming a fresh session.",
        mime_type="application/json",
    )
    def engineering_handoff_resource() -> str:
        try:
            handoff = get_engineering_handoff(store, None)
        except SchemaUpgradeRequiredError as error:
            return _json_text({"available": False, "reason": str(error)})
        return _json_text(handoff.model_dump(mode="json"))

    @server.resource(
        "ody://delivery/overview",
        name="delivery_overview",
        title="Delivery overview",
        description="Saved Markdown delivery stories, checkpoints, and feature maps.",
        mime_type="application/json",
    )
    def delivery_overview_resource() -> str:
        project_root = Path(store.get_summary().repository_root)
        delivery = read_delivery_with_feature_maps(project_root, store, None)
        return _json_text(delivery.model_dump(mode="json"))

    @server.prompt(
        name="ody_resume",
        title="Resume delivery",
        description="Get a concise live snapshot of what is built, stopped, and next.",
    )
    def ody_resume_prompt(target: str = "") -> str:
        scope = f" focused on '{target}'" if target.strip() else ""
        return (
            f"Resume this Ody project{scope}. Call get_markdown_delivery, "
            "get_story_build_readiness, and get_engineering_handoff (read-only). "
            "Reply in ~8 short lines with: Built, Stopped at, and Next."
        )

    @server.prompt(
        name="ody_plan",
        title="Plan feature",
        description="Create one lean story plan with minimal checkpoints and update FEATURE-MAP.",
    )
    def ody_plan_prompt(feature: str) -> str:
        return (
            f"Plan the feature '{feature}' using the story-delivery skill. "
            "Inspect saved delivery state first, draft one lean story with minimal "
            "checkpoints under delivery/, update FEATURE-MAP.json, and ask only "
            "real product/design decisions before surfacing the /ody/build command."
        )

    @server.prompt(
        name="ody_build",
        title="Build and verify",
        description="Implement, run verify_checkpoint, silently review, and sync in one shot.",
    )
    def ody_build_prompt(target: str) -> str:
        return (
            f"Build and verify '{target}'. Delegate implementation to builder, commit clean "
            "changes, run verify_checkpoint (passing concise built_summary and how_summary so "
            "the board and Knowledge Graph sync automatically), run a fresh-context reviewer "
            "check, fix blocking defects, and reply with Built, How, Checks, and Next."
        )

    @server.prompt(
        name="ody_review",
        title="Independent review",
        description="Review a candidate diff, scope, and trusted verification output.",
    )
    def ody_review_prompt(target: str) -> str:
        return (
            f"Perform a fresh-context review of '{target}'. Inspect the git diff, "
            "run check_implementation_scope when a native contract exists, trust "
            "verify_checkpoint evidence over prose, and record native findings with "
            "record_checkpoint_review."
        )
