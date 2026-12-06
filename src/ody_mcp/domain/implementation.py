from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .knowledge import Behavior, NonEmptyText, Requirement
from .proposals import Approval

ImplementationRecord = Annotated[Requirement | Behavior, Field(discriminator="kind")]
ContractState = Literal["authorized", "stale"]


class ImplementationScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approval: Approval
    title: NonEmptyText
    records: tuple[ImplementationRecord, ...] = Field(min_length=1)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class ImplementationContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    scope: ImplementationScope
    authorized_by: NonEmptyText
    authorized_at: datetime
    authorized_graph_revision: int = Field(ge=1)
