from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .knowledge import RecordKind


class RelationshipKind(StrEnum):
    SATISFIES = "satisfies"
    BELONGS_TO = "belongs_to"
    CONSTRAINS = "constrains"
    DEPENDS_ON = "depends_on"


class RecordReference(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    id: UUID
    kind: RecordKind


ALLOWED_RELATIONSHIPS = {
    RelationshipKind.SATISFIES: {
        (RecordKind.STORY, RecordKind.REQUIREMENT),
        (RecordKind.BEHAVIOR, RecordKind.REQUIREMENT),
    },
    RelationshipKind.BELONGS_TO: {
        (RecordKind.BEHAVIOR, RecordKind.STORY),
    },
    RelationshipKind.CONSTRAINS: {
        (RecordKind.DECISION, RecordKind.BEHAVIOR),
        (RecordKind.DECISION, RecordKind.STORY),
        (RecordKind.DECISION, RecordKind.REQUIREMENT),
    },
    RelationshipKind.DEPENDS_ON: {
        (RecordKind.REQUIREMENT, RecordKind.REQUIREMENT),
        (RecordKind.STORY, RecordKind.STORY),
        (RecordKind.BEHAVIOR, RecordKind.BEHAVIOR),
        (RecordKind.DECISION, RecordKind.DECISION),
    },
}


class Relationship(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    id: UUID
    source: RecordReference
    target: RecordReference
    kind: RelationshipKind

    @model_validator(mode="after")
    def validate_relationship(self):
        if self.source.id == self.target.id:
            raise ValueError("Self-referencing relationships are not allowed.")

        pair = (self.source.kind, self.target.kind)

        if pair not in ALLOWED_RELATIONSHIPS[self.kind]:
            raise ValueError(
                f"Invalid relationship: "
                f"{self.source.kind} "
                f"{self.kind} "
                f"{self.target.kind}"
            )

        return self


class StoredRelationship(Relationship):
    introduced_at_revision: int = Field(ge=1)
    retired_at_revision: int | None = Field(
        default=None,
        ge=1,
    )

    @property
    def is_active(self) -> bool:
        return self.retired_at_revision is None

    @model_validator(mode="after")
    def validate_lifetime(self):
        if (
            self.retired_at_revision is not None
            and self.retired_at_revision <= self.introduced_at_revision
        ):
            raise ValueError("Retirement must occur after introduction.")

        return self
