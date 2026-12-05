import hashlib
import json
import sqlite3
from uuid import UUID

from pydantic import ValidationError

from .domain.proposals import (
    Approval,
    ChangeProposal,
    ProposalRevision,
    ProposalStatus,
)
from .store import ProjectStore


class ProposalStoreError(Exception):
    pass


class ProposalNotFoundError(ProposalStoreError):
    pass


class ProposalRevisionConflictError(ProposalStoreError):
    pass


class DuplicateProposalError(ProposalStoreError):
    pass


class ProposalStateError(ProposalStoreError):
    pass


class ProposalIntegrityError(ProposalStoreError):
    pass


class ProposalIdentityMismatchError(ProposalStoreError):
    pass


_DUPLICATE_CONSTRAINTS = {
    "SQLITE_CONSTRAINT_PRIMARYKEY",
    "SQLITE_CONSTRAINT_UNIQUE",
}


def _sqlite_condition(error: sqlite3.IntegrityError) -> str:
    return getattr(error, "sqlite_errorname", type(error).__name__)


def _is_duplicate_constraint(error: sqlite3.IntegrityError) -> bool:
    return _sqlite_condition(error) in _DUPLICATE_CONSTRAINTS


def canonical_payload(revision: ProposalRevision) -> str:
    """
    Serialize a proposal revision into its canonical JSON text.

    The canonical form is produced by:

        json.dumps(
            revision.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

    and the resulting string is encoded as UTF-8. It is deterministic
    because object keys are sorted, separators emit no whitespace, and
    Pydantic's JSON mode has fixed representations for UUIDs (hyphenated
    lowercase strings), enums (their values), tuples (JSON arrays), and
    timestamps (ISO-8601, with ``Z`` for UTC).
    """

    return json.dumps(
        revision.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def proposal_digest(revision: ProposalRevision) -> str:
    """
    Return the SHA-256 hexdigest of the canonical proposal payload.

    The stored payload is this exact canonical text, so the digest can
    be recomputed from either the model or the persisted bytes.
    """

    return hashlib.sha256(canonical_payload(revision).encode("utf-8")).hexdigest()


def _proposal_from_row(row) -> ChangeProposal:
    return ChangeProposal(
        id=UUID(row["id"]),
        status=ProposalStatus(row["status"]),
        current_revision=row["current_revision"],
        created_at=row["created_at"],
    )


def _revision_from_row(row, *, proposal_id: UUID) -> ProposalRevision:
    payload = row["payload"]

    if hashlib.sha256(payload.encode("utf-8")).hexdigest() != row["digest"]:
        raise ProposalIntegrityError(
            f"Stored proposal payload does not match its digest: "
            f"{proposal_id}@{row['revision']}"
        )

    try:
        revision = ProposalRevision.model_validate_json(payload)

    except ValidationError as error:
        raise ProposalIntegrityError(
            f"Stored proposal payload is invalid: {proposal_id}@{row['revision']}"
        ) from error

    if proposal_digest(revision) != row["digest"]:
        raise ProposalIntegrityError(
            f"Stored proposal payload is not canonical: {proposal_id}@{row['revision']}"
        )

    if revision.proposal_id != proposal_id or revision.revision != row["revision"]:
        raise ProposalIntegrityError(
            f"Stored proposal payload identity does not match its row: "
            f"{proposal_id}@{row['revision']}"
        )

    return revision


def load_proposal(
    connection: sqlite3.Connection,
    proposal_id: UUID,
) -> ChangeProposal:
    row = connection.execute(
        """
        SELECT *
        FROM change_proposals
        WHERE id = ?
        """,
        (str(proposal_id),),
    ).fetchone()

    if row is None:
        raise ProposalNotFoundError(f"Change proposal not found: {proposal_id}")

    return _proposal_from_row(row)


def load_revision(
    connection: sqlite3.Connection,
    proposal_id: UUID,
    revision: int,
) -> ProposalRevision:
    row = connection.execute(
        """
        SELECT payload, digest, revision
        FROM change_proposal_revisions
        WHERE proposal_id = ?
          AND revision = ?
        """,
        (str(proposal_id), revision),
    ).fetchone()

    if row is None:
        raise ProposalNotFoundError(
            f"Proposal revision not found: {proposal_id}@{revision}"
        )

    return _revision_from_row(row, proposal_id=proposal_id)


def insert_approval(
    connection: sqlite3.Connection,
    approval: Approval,
) -> Approval:
    connection.execute(
        """
        INSERT INTO proposal_approvals (
            id,
            proposal_id,
            proposal_revision,
            proposal_digest,
            approved_by,
            approved_at,
            base_graph_revision,
            applied_graph_revision
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(approval.id),
            str(approval.proposal_id),
            approval.proposal_revision,
            approval.proposal_digest,
            approval.approved_by,
            approval.approved_at.isoformat(),
            approval.base_graph_revision,
            approval.applied_graph_revision,
        ),
    )

    return approval


def get_approval(
    connection: sqlite3.Connection,
    proposal_id: UUID,
) -> Approval | None:
    row = connection.execute(
        """
        SELECT *
        FROM proposal_approvals
        WHERE proposal_id = ?
        """,
        (str(proposal_id),),
    ).fetchone()

    if row is None:
        return None

    return Approval(
        id=UUID(row["id"]),
        proposal_id=UUID(row["proposal_id"]),
        proposal_revision=row["proposal_revision"],
        proposal_digest=row["proposal_digest"],
        approved_by=row["approved_by"],
        approved_at=row["approved_at"],
        base_graph_revision=row["base_graph_revision"],
        applied_graph_revision=row["applied_graph_revision"],
    )


class ProposalStore:
    def __init__(self, project_store: ProjectStore):
        self.project_store = project_store

    def create_proposal(
        self,
        revision: ProposalRevision,
    ) -> ProposalRevision:
        if revision.revision != 1:
            raise ProposalRevisionConflictError(
                "New proposals must start at revision 1."
            )

        payload = canonical_payload(revision)
        digest = proposal_digest(revision)
        timestamp = revision.created_at.isoformat()

        with self.project_store.connect(require_schema=True) as connection:
            connection.execute("BEGIN IMMEDIATE")

            try:
                connection.execute(
                    """
                    INSERT INTO change_proposals (
                        id,
                        status,
                        current_revision,
                        created_at
                    )
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        str(revision.proposal_id),
                        ProposalStatus.DRAFT.value,
                        1,
                        timestamp,
                    ),
                )

            except sqlite3.IntegrityError as error:
                if _is_duplicate_constraint(error):
                    raise DuplicateProposalError(
                        f"Proposal identity already exists: {revision.proposal_id}"
                    ) from error

                raise ProposalStoreError(
                    f"Proposal write failed: {_sqlite_condition(error)}."
                ) from error

            try:
                connection.execute(
                    """
                    INSERT INTO change_proposal_revisions (
                        proposal_id,
                        revision,
                        base_graph_revision,
                        payload,
                        digest,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(revision.proposal_id),
                        revision.revision,
                        revision.base_graph_revision,
                        payload,
                        digest,
                        timestamp,
                    ),
                )

            except sqlite3.IntegrityError as error:
                raise ProposalStoreError(
                    f"Proposal revision write failed: {_sqlite_condition(error)}."
                ) from error

            return revision

    def append_revision(
        self,
        proposal_id: UUID,
        revision: ProposalRevision,
        *,
        expected_revision: int,
    ) -> ProposalRevision:
        if revision.proposal_id != proposal_id:
            raise ProposalIdentityMismatchError(
                f"Proposal payload identity {revision.proposal_id} "
                f"does not match target proposal {proposal_id}."
            )

        payload = canonical_payload(revision)
        digest = proposal_digest(revision)
        timestamp = revision.created_at.isoformat()

        with self.project_store.connect(require_schema=True) as connection:
            connection.execute("BEGIN IMMEDIATE")

            proposal = connection.execute(
                """
                SELECT status, current_revision
                FROM change_proposals
                WHERE id = ?
                """,
                (str(proposal_id),),
            ).fetchone()

            if proposal is None:
                raise ProposalNotFoundError(f"Change proposal not found: {proposal_id}")

            if proposal["status"] != ProposalStatus.DRAFT.value:
                raise ProposalStateError(f"Proposal {proposal_id} is not a draft.")

            if proposal["current_revision"] != expected_revision:
                raise ProposalRevisionConflictError(
                    f"Expected revision {expected_revision}, "
                    f"but current revision is "
                    f"{proposal['current_revision']}."
                )

            if revision.revision != expected_revision + 1:
                raise ProposalRevisionConflictError(
                    f"Expected revision {expected_revision + 1}, "
                    f"but payload revision is {revision.revision}."
                )

            try:
                connection.execute(
                    """
                    INSERT INTO change_proposal_revisions (
                        proposal_id,
                        revision,
                        base_graph_revision,
                        payload,
                        digest,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(proposal_id),
                        revision.revision,
                        revision.base_graph_revision,
                        payload,
                        digest,
                        timestamp,
                    ),
                )

            except sqlite3.IntegrityError as error:
                if _is_duplicate_constraint(error):
                    raise ProposalRevisionConflictError(
                        f"Proposal revision {revision.revision} already exists."
                    ) from error

                raise ProposalStoreError(
                    f"Proposal revision write failed: {_sqlite_condition(error)}."
                ) from error

            try:
                result = connection.execute(
                    """
                    UPDATE change_proposals
                    SET current_revision = ?
                    WHERE id = ?
                      AND current_revision = ?
                      AND status = 'draft'
                    """,
                    (
                        revision.revision,
                        str(proposal_id),
                        expected_revision,
                    ),
                )

            except sqlite3.IntegrityError as error:
                raise ProposalRevisionConflictError(
                    "Optimistic proposal update failed."
                ) from error

            if result.rowcount != 1:
                raise ProposalRevisionConflictError(
                    "Proposal revision changed concurrently."
                )

            return revision

    def get_proposal(
        self,
        proposal_id: UUID,
    ) -> ChangeProposal:
        with self.project_store.connect(require_schema=True) as connection:
            return load_proposal(connection, proposal_id)

    def get_revision(
        self,
        proposal_id: UUID,
        revision: int,
    ) -> ProposalRevision:
        with self.project_store.connect(require_schema=True) as connection:
            return load_revision(connection, proposal_id, revision)

    def get_history(
        self,
        proposal_id: UUID,
    ) -> list[ProposalRevision]:
        with self.project_store.connect(require_schema=True) as connection:
            rows = connection.execute(
                """
                SELECT payload, digest, revision
                FROM change_proposal_revisions
                WHERE proposal_id = ?
                ORDER BY revision ASC
                """,
                (str(proposal_id),),
            ).fetchall()

            if not rows:
                raise ProposalNotFoundError(f"Change proposal not found: {proposal_id}")

            return [_revision_from_row(row, proposal_id=proposal_id) for row in rows]

    def list_proposals(
        self,
        status: ProposalStatus | None = None,
    ) -> list[ChangeProposal]:
        query = """
            SELECT *
            FROM change_proposals
        """

        parameters = []

        if status is not None:
            query += " WHERE status = ?"
            parameters.append(status.value)

        query += " ORDER BY created_at, id"

        with self.project_store.connect(require_schema=True) as connection:
            rows = connection.execute(query, parameters).fetchall()

            return [_proposal_from_row(row) for row in rows]
