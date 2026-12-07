from typing import Literal

from pydantic import BaseModel, Field


class ProjectIdentity(BaseModel):
    id: str
    name: str
    repository_root: str
    created_at: str


class ProjectSummary(BaseModel):
    project_id: str
    project: str
    status: Literal["initialized"]
    repository_root: str
    schema_version: int
    graph_revision: int

    # Corrupt or missing metadata raises SCHEMA_METADATA_INVALID; it is not a status value.
    schema_status: Literal[
        "current",
        "upgrade_available",
        "unsupported_older",
        "unsupported_newer",
    ]
    supported_schema_versions: dict[str, int]
    ody_version: str
    build_identity: str | None = None
    mcp_protocol_version: str | None = None
    profile: str | None = None
    capabilities: dict[str, bool]
    tool_inventory: list[str] = Field(default_factory=list)
