import sqlite3
from datetime import UTC, datetime
from uuid import UUID

from .domain.evidence import (
    EvidencePage,
    ImplementationEvidence,
    RecordedEvidence,
    SourceCommit,
)
from .domain.knowledge import Behavior, RecordKind
from .implementation_store import (
    ImplementationContractError,
    decode_contract_revision,
    load_contract,
)
from .integrity import decode_payload, require_matching
from .knowledge_store import load_record
from .migrations import get_schema_version
from .request_receipt_store import RequestConflictError
from .store import ProjectStore, require_schema_version


class EvidenceStoreError(Exception):
    pass


class EvidenceIntegrityError(EvidenceStoreError):
    pass


class EvidenceConflictError(EvidenceStoreError, RequestConflictError):
    pass


def decode_evidence(payload: str, *, row: sqlite3.Row) -> RecordedEvidence:
    context = f"Implementation evidence {row['id']}"
    evidence = decode_payload(
        RecordedEvidence.model_validate_json,
        payload,
        error=EvidenceIntegrityError,
        context=context,
    )
    contract_id = UUID(row["contract_id"]) if row["contract_id"] is not None else None
    require_matching(
        evidence.id,
        UUID(row["id"]),
        error=EvidenceIntegrityError,
        context=context,
        field="id",
    )
    require_matching(
        evidence.record_id,
        UUID(row["record_id"]),
        error=EvidenceIntegrityError,
        context=context,
        field="record_id",
    )
    require_matching(
        evidence.record_revision,
        row["record_revision"],
        error=EvidenceIntegrityError,
        context=context,
        field="record_revision",
    )
    require_matching(
        evidence.source_commit,
        row["source_commit"],
        error=EvidenceIntegrityError,
        context=context,
        field="source_commit",
    )
    require_matching(
        evidence.contract_id,
        contract_id,
        error=EvidenceIntegrityError,
        context=context,
        field="contract_id",
    )
    return evidence


def _evidence_identity_columns(connection: sqlite3.Connection) -> str:
    if get_schema_version(connection) >= 7:
        return "payload, id, record_id, record_revision, source_commit, contract_id"
    return "payload, id, record_id, record_revision, source_commit, NULL AS contract_id"


def _covering_unusable_revision(
    connection: sqlite3.Connection,
    contract_id: UUID,
    record_id: UUID,
    record_revision: int,
) -> tuple[int, str, str | None, str | None, int | None] | None:
    """Find the contract revision that covered a record but no longer authorizes.

    Superseded and revoked revisions are searched newest revision first, so the
    most recent recorded reason wins when more than one revision covered the
    record. Undecodable payloads are skipped; integrity is never weakened by
    this read-only search.
    """
    if get_schema_version(connection) < 14:
        return None

    rows = connection.execute(
        """
        SELECT revision, payload, digest, state,
               revoked_by, revocation_reason, superseded_by_revision
        FROM implementation_contract_revisions
        WHERE contract_id = ? AND state IN ('revoked', 'superseded')
        ORDER BY revision DESC
        """,
        (str(contract_id),),
    ).fetchall()
    for row in rows:
        try:
            contract = decode_contract_revision(
                contract_id, row["revision"], row["payload"], row["digest"]
            )
        except ImplementationContractError:
            continue
        if any(
            record.id == record_id and record.revision == record_revision
            for record in contract.scope.records
        ):
            return (
                row["revision"],
                row["state"],
                row["revoked_by"],
                row["revocation_reason"],
                row["superseded_by_revision"],
            )
    return None


def _unusable_revision_evidence_message(
    revision: int,
    state: str,
    revoked_by: str | None,
    revocation_reason: str | None,
    superseded_by_revision: int | None,
) -> str:
    if state == "superseded":
        if superseded_by_revision is not None:
            return (
                f"Implementation contract revision {revision} is superseded by "
                f"revision {superseded_by_revision} and does not accept evidence."
            )
        return (
            f"Implementation contract revision {revision} is superseded and does "
            "not accept evidence."
        )

    details = []
    if revoked_by is not None:
        details.append(f"by {revoked_by}")
    if revocation_reason is not None:
        details.append(f"for reason: {revocation_reason}")
    suffix = f" ({', '.join(details)})" if details else ""
    return (
        f"Implementation contract revision {revision} is revoked{suffix} and does "
        "not accept evidence."
    )


class EvidenceStore:
    def __init__(self, project_store: ProjectStore):
        self.project_store = project_store

    @staticmethod
    def _check_schema(connection: sqlite3.Connection) -> None:
        require_schema_version(
            connection,
            feature="Implementation evidence",
            minimum=6,
        )

    @staticmethod
    def _record_revision(
        connection: sqlite3.Connection, record_id: UUID, revision: int | None
    ) -> tuple[int, int]:
        row = connection.execute(
            """
            SELECT record.kind, MAX(revisions.revision) AS current_revision,
                   MAX(CASE WHEN revisions.revision = ? THEN 1 ELSE 0 END) AS has_revision
            FROM engineering_records AS record
            JOIN engineering_record_revisions AS revisions ON revisions.record_id = record.id
            WHERE record.id = ?
            GROUP BY record.id
            """,
            (revision, str(record_id)),
        ).fetchone()
        if row is None or (revision is not None and not row["has_revision"]):
            raise EvidenceStoreError("The referenced engineering record revision does not exist.")
        if row["kind"] not in (RecordKind.REQUIREMENT, RecordKind.BEHAVIOR):
            raise EvidenceStoreError("Evidence must reference a requirement or behavior.")
        current_revision = row["current_revision"]
        return revision if revision is not None else current_revision, current_revision

    def record(self, evidence: ImplementationEvidence) -> RecordedEvidence:
        with self.project_store.connect(require_schema=True) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._check_schema(connection)
            existing = connection.execute(
                f"SELECT {_evidence_identity_columns(connection)} "
                "FROM implementation_evidence WHERE id = ?",
                (str(evidence.id),),
            ).fetchone()
            if existing is not None:
                recorded = decode_evidence(existing["payload"], row=existing)
                if recorded.model_dump(exclude={"recorded_at"}) != evidence.model_dump():
                    raise EvidenceConflictError(
                        "This evidence ID is already bound to different content."
                    )
                return recorded

            self._record_revision(connection, evidence.record_id, evidence.record_revision)
            if evidence.contract_id is not None:
                try:
                    contract = load_contract(connection, evidence.contract_id)
                except ImplementationContractError as error:
                    raise EvidenceStoreError(str(error)) from error
                if not any(
                    record.id == evidence.record_id and record.revision == evidence.record_revision
                    for record in contract.scope.records
                ):
                    unusable = _covering_unusable_revision(
                        connection,
                        evidence.contract_id,
                        evidence.record_id,
                        evidence.record_revision,
                    )
                    if unusable is not None:
                        raise EvidenceStoreError(_unusable_revision_evidence_message(*unusable))
                    raise EvidenceStoreError(
                        "The referenced record revision is outside the implementation contract."
                    )

            if evidence.verification is not None and evidence.verification.acceptance_criterion_ids:
                record = load_record(connection, evidence.record_id, evidence.record_revision)
                if not isinstance(record, Behavior) or not set(
                    evidence.verification.acceptance_criterion_ids
                ) <= {criterion.id for criterion in record.acceptance_criteria}:
                    raise EvidenceStoreError(
                        "Acceptance criterion IDs must belong to the referenced behavior revision."
                    )

            recorded_at = datetime.now(UTC)
            recorded = RecordedEvidence(**evidence.model_dump(), recorded_at=recorded_at)
            columns = "id, record_id, record_revision, source_commit, payload, recorded_at"
            values = (
                str(evidence.id),
                str(evidence.record_id),
                evidence.record_revision,
                evidence.source_commit,
                recorded.model_dump_json(),
                recorded_at.isoformat(),
            )
            if evidence.contract_id is not None:
                columns += ", contract_id"
                values += (str(evidence.contract_id),)
            placeholders = ", ".join("?" for _ in values)
            connection.execute(
                f"INSERT INTO implementation_evidence ({columns}) VALUES ({placeholders})",
                values,
            )
            return recorded

    def list(
        self,
        record_id: UUID,
        revision: int | None,
        source_commit: SourceCommit | None,
        limit: int,
        offset: int,
    ) -> EvidencePage:
        with self.project_store.connect(require_schema=True) as connection:
            connection.execute("BEGIN")
            self._check_schema(connection)
            record_revision, current_revision = self._record_revision(
                connection, record_id, revision
            )
            scope = """
                FROM implementation_evidence
                WHERE record_id = ? AND record_revision = ?
                  AND (? IS NULL OR source_commit = ?)
            """
            parameters = (str(record_id), record_revision, source_commit, source_commit)
            total = connection.execute("SELECT COUNT(*) " + scope, parameters).fetchone()[0]
            rows = connection.execute(
                "SELECT "
                + _evidence_identity_columns(connection)
                + scope
                + " ORDER BY recorded_at DESC, id DESC LIMIT ? OFFSET ?",
                (*parameters, limit, offset),
            ).fetchall()

        return EvidencePage(
            record_id=record_id,
            record_revision=record_revision,
            current_record_revision=current_revision,
            source_commit=source_commit,
            evidence=[decode_evidence(row["payload"], row=row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
        )
