from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from ..domain.knowledge import KnowledgeRecord
from ..domain.proposals import (
    Approval,
    CreateRecord,
    ProposalProvenance,
    ProposalStatus,
    ReviseRecord,
)
from ..knowledge_store import load_record
from ..migrations import get_schema_version
from ..proposal_store import (
    ProposalIntegrityError,
    get_approval,
    load_revision,
    proposal_digest,
)
from ..store import ProjectStore
from .native_delivery import load_native_story


class AppliedProposalOrigin(BaseModel):
    title: str
    rationale: str
    provenance: ProposalProvenance | None
    approval: Approval


class NativeStoryOrigin(BaseModel):
    story_id: UUID
    story_revision: int
    story_digest: str
    source: str
    approved_by: str
    approved_at: datetime


class RecordProvenance(BaseModel):
    record: KnowledgeRecord
    origin: AppliedProposalOrigin | NativeStoryOrigin | None = None


def get_record_provenance(
    store: ProjectStore, record_id: UUID, revision: int | None = None
) -> RecordProvenance:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        record = load_record(connection, record_id, revision)
        if get_schema_version(connection) >= 22:
            native = connection.execute(
                """SELECT story_id FROM native_delivery_story_graph_records
                   WHERE record_id = ? AND record_revision = ?""",
                (str(record.id), record.revision),
            ).fetchone()
            if native is not None:
                story = load_native_story(connection, UUID(native["story_id"]))
                if story.approved_by is None or story.approved_at is None:
                    raise ProposalIntegrityError("The story record has no matching owner approval.")
                return RecordProvenance(
                    record=record,
                    origin=NativeStoryOrigin(
                        story_id=story.id,
                        story_revision=story.revision,
                        story_digest=story.digest,
                        source=story.plan.source,
                        approved_by=story.approved_by,
                        approved_at=story.approved_at,
                    ),
                )
        matches = connection.execute(
            """
            SELECT
                proposal.id,
                proposal.status,
                proposal.current_revision,
                approval.proposal_revision
            FROM proposal_approvals AS approval
            JOIN change_proposals AS proposal ON proposal.id = approval.proposal_id
            JOIN change_proposal_revisions AS revision
                ON revision.proposal_id = approval.proposal_id
                AND revision.revision = approval.proposal_revision
            WHERE EXISTS (
                SELECT 1 FROM json_each(revision.payload, '$.operations') AS operation
                WHERE json_extract(operation.value, '$.operation') IN (
                    'create_record',
                    'revise_record'
                )
                    AND json_extract(operation.value, '$.record.id') = ?
                    AND json_extract(operation.value, '$.record.revision') = ?
            )
            LIMIT 2
            """,
            (str(record_id), record.revision),
        ).fetchall()

        if not matches:
            return RecordProvenance(record=record)
        if len(matches) > 1:
            raise ProposalIntegrityError("Multiple approvals claim the same record revision.")

        match = matches[0]
        proposal_id = UUID(match["id"])
        stored = load_revision(connection, proposal_id, match["proposal_revision"])
        approval = get_approval(connection, proposal_id)
        if (
            approval is None
            or match["status"] != ProposalStatus.APPLIED
            or match["current_revision"] != stored.revision
            or approval.proposal_digest != proposal_digest(stored)
            or not any(
                isinstance(operation, (CreateRecord, ReviseRecord)) and operation.record == record
                for operation in stored.operations
            )
        ):
            raise ProposalIntegrityError(
                "The recorded approval does not match the record's origin."
            )

        return RecordProvenance(
            record=record,
            origin=AppliedProposalOrigin(
                title=stored.title,
                rationale=stored.rationale,
                provenance=stored.provenance,
                approval=approval,
            ),
        )
