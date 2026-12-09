"""Built-in operating profiles that decide which MCP tools a server exposes.

A profile limits the tool surface an MCP client can call. It is a cooperative
boundary, not a security sandbox: it does not stop the same OS account from
opening the database or editing files directly.
"""

PROFILE_NAMES = ("reader", "drafter", "implementer", "reviewer", "full")


class ProfileError(Exception):
    """Base class for operating-profile errors."""


class UnknownProfileError(ProfileError):
    """Raised when a profile name is not one of the built-in profiles."""


class StoreProfileMismatchError(ProfileError):
    """Raised when a profile is combined with a store opened in the wrong mode."""


class ToolManifestDriftError(ProfileError):
    """Raised when the tool manifest and the registered tool surface disagree."""


# Read-only tools safe for the reader profile. validate_proposal is excluded
# because it runs BEGIN IMMEDIATE.
READER_TOOLS = frozenset(
    {
        "get_project_summary",
        "get_engineering_handoff",
        "get_markdown_delivery",
        "get_record",
        "list_records",
        "search_records",
        "get_record_history",
        "get_record_provenance",
        "get_relationships",
        "get_story",
        "get_delivery_story",
        "get_story_graph",
        "analyze_impact",
        "get_traceability_report",
        "list_implementation_evidence",
        "get_implementation_contract",
        "get_implementation_contract_history",
        "list_implementation_contracts",
        "validate_implementation_contract",
        "check_implementation_scope",
        "get_implementation_candidate",
        "get_acceptance_readiness",
        "get_implementation_review",
        "list_review_findings",
        "get_implementation_checkpoint",
        "list_implementation_checkpoints",
        "get_proposal",
        "list_proposals",
        "get_proposal_history",
        "compare_proposal_revisions",
    }
)

DRAFTER_TOOL_ADDITIONS = frozenset(
    {
        "draft_change",
        "save_delivery_story",
        "revise_proposal",
        "withdraw_proposal",
        "validate_proposal",
    }
)

IMPLEMENTER_TOOL_ADDITIONS = frozenset(
    {
        "record_implementation_evidence",
        "revise_implementation_contract",
        "register_implementation_candidate",
        "start_implementation_checkpoint",
        "record_implementation_checkpoint_update",
        "attach_implementation_candidate",
        "complete_implementation_checkpoint",
    }
)

REVIEWER_TOOL_ADDITIONS = frozenset(
    {
        "record_implementation_review",
        "record_review_finding",
        "update_review_finding",
    }
)


def _build_manifest() -> dict[str, tuple[str, ...]]:
    exposed_by_profile = {
        "reader": set(READER_TOOLS),
        "drafter": set(READER_TOOLS) | DRAFTER_TOOL_ADDITIONS,
        "implementer": set(READER_TOOLS) | IMPLEMENTER_TOOL_ADDITIONS,
        "reviewer": set(READER_TOOLS) | REVIEWER_TOOL_ADDITIONS,
        "full": (
            set(READER_TOOLS)
            | DRAFTER_TOOL_ADDITIONS
            | IMPLEMENTER_TOOL_ADDITIONS
            | REVIEWER_TOOL_ADDITIONS
        ),
    }

    manifest: dict[str, tuple[str, ...]] = {}
    for tool in sorted(exposed_by_profile["full"]):
        manifest[tool] = tuple(name for name in PROFILE_NAMES if tool in exposed_by_profile[name])
    return manifest


TOOL_PROFILES: dict[str, tuple[str, ...]] = _build_manifest()


# Kept only for historical compatibility checks. Production servers do not
# publish proposal tools.
LEGACY_PROPOSAL_TOOLS = frozenset(
    {
        "draft_change",
        "revise_proposal",
        "withdraw_proposal",
        "validate_proposal",
        "get_proposal",
        "list_proposals",
        "get_proposal_history",
        "compare_proposal_revisions",
    }
)


def tools_for_profile(profile: str, *, _legacy: bool = False) -> frozenset[str]:
    """Return the tool names a profile exposes, derived from the current manifest."""
    if profile not in PROFILE_NAMES:
        raise UnknownProfileError(
            f"Unknown profile '{profile}'. Choose one of: {', '.join(PROFILE_NAMES)}."
        )
    return frozenset(
        tool
        for tool, profiles in TOOL_PROFILES.items()
        if profile in profiles and (_legacy or tool not in LEGACY_PROPOSAL_TOOLS)
    )
