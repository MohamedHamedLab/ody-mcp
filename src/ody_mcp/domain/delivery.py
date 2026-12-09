"""The owner-reviewed outcome and ordered checkpoint outline for one story."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .text import SingleLineText

Title = Annotated[SingleLineText, Field(max_length=90)]
StoryText = Annotated[SingleLineText, Field(max_length=280)]


class DeliveryStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Title
    outcome: StoryText
    check: StoryText


class DeliveryStoryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Title
    actor: StoryText
    outcome: StoryText
    benefit: StoryText
    expected_behavior: Annotated[tuple[StoryText, ...], Field(min_length=1, max_length=8)]
    approach: StoryText
    end_to_end_check: StoryText
    checkpoints: Annotated[tuple[DeliveryStep, ...], Field(min_length=1, max_length=12)]
    allowed_paths: Annotated[tuple[SingleLineText, ...], Field(min_length=1)]
    source: StoryText

    @model_validator(mode="after")
    def unique_checkpoints(self):
        titles = {step.title.casefold() for step in self.checkpoints}
        if len(titles) != len(self.checkpoints):
            raise ValueError("Checkpoint titles must be unique within the story.")
        return self


class NativeScopeApproval(BaseModel):
    """Graph approval that authorizes defining a native checkpoint scope."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    story_id: UUID
    story_revision: int = Field(ge=1)
    story_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    approved_by: StoryText
    approved_at: datetime
    base_graph_revision: int = Field(ge=0)
    applied_graph_revision: int = Field(ge=1)

    @property
    def proposal_id(self) -> UUID:
        """Compatibility key for the existing contract storage column."""
        return self.story_id

    @property
    def proposal_revision(self) -> int:
        return self.story_revision

    @property
    def proposal_digest(self) -> str:
        return self.story_digest
