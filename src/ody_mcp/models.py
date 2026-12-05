from typing import Literal

from pydantic import BaseModel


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
