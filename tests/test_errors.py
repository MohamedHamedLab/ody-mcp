import sqlite3

import pytest

from ody_mcp.application.proposal_approval import (
    ProposalApprovalError,
    ProposalApprovalIntegrityError,
    ProposalBlockingQuestionsError,
    ProposalDigestMismatchError,
    ProposalGraphStaleError,
    ProposalNotDraftError,
    ProposalRevisionStaleError,
)
from ody_mcp.application.proposal_drafting import (
    ProposalDraftingError,
    StaleGraphRevisionError,
)
from ody_mcp.application.proposal_withdrawal import (
    InvalidWithdrawalArgumentError,
    ProposalWithdrawalError,
)
from ody_mcp.application.proposal_workflow import ProposalExecutionError
from ody_mcp.application.queries import QueryError
from ody_mcp.error_mapping import public_failure
from ody_mcp.errors import AuthorizationRequiredError, ErrorCode, PublicFailure
from ody_mcp.evidence_store import EvidenceStoreError
from ody_mcp.implementation_store import (
    ImplementationAuthorizationRequiredError,
    ImplementationContractError,
)
from ody_mcp.knowledge_store import (
    AmbiguousRecordQueryError,
    DuplicateRecordError,
    KnowledgeStoreError,
    RecordKindChangeError,
    RecordNotFoundError,
    RevisionConflictError,
)
from ody_mcp.migrations import MigrationError
from ody_mcp.proposal_store import (
    DuplicateProposalError,
    ProposalIdentityMismatchError,
    ProposalIntegrityError,
    ProposalNotFoundError,
    ProposalRevisionConflictError,
    ProposalStateError,
    ProposalStoreError,
)
from ody_mcp.relationship_store import (
    DependencyCycleError,
    DuplicateRelationshipError,
    MissingReferenceError,
    ReferenceKindMismatchError,
    RelationshipNotActiveError,
    RelationshipNotFoundError,
    RelationshipStoreError,
)
from ody_mcp.store import (
    ProjectMismatchError,
    ProjectNotFoundError,
    ProjectStoreError,
    SchemaMetadataInvalidError,
    SchemaMigrationMissingError,
    SchemaUpgradeRequiredError,
    SchemaVersionUnsupportedError,
)


def test_public_failure_renders_code_and_message() -> None:
    failure = PublicFailure(
        code=ErrorCode.RECORD_NOT_FOUND,
        message="Record does not exist.",
        retryable=False,
    )

    assert failure.render() == "RECORD_NOT_FOUND: Record does not exist."


@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (ProjectNotFoundError("missing"), ErrorCode.PROJECT_NOT_FOUND),
        (ProjectMismatchError("mismatch"), ErrorCode.PROJECT_MISMATCH),
        (SchemaUpgradeRequiredError("old"), ErrorCode.SCHEMA_UPGRADE_REQUIRED),
        (
            SchemaVersionUnsupportedError("future"),
            ErrorCode.SCHEMA_VERSION_UNSUPPORTED,
        ),
        (
            SchemaMigrationMissingError("migration"),
            ErrorCode.SCHEMA_MIGRATION_MISSING,
        ),
        (SchemaMetadataInvalidError("metadata"), ErrorCode.SCHEMA_METADATA_INVALID),
        (ProjectStoreError("store"), ErrorCode.INTERNAL_ERROR),
        (RecordNotFoundError("record"), ErrorCode.RECORD_NOT_FOUND),
        (DuplicateRecordError("duplicate"), ErrorCode.REQUEST_CONFLICT),
        (RevisionConflictError("revision"), ErrorCode.REVISION_CONFLICT),
        (RecordKindChangeError("kind"), ErrorCode.RECORD_INTEGRITY_ERROR),
        (KnowledgeStoreError("knowledge"), ErrorCode.RECORD_INTEGRITY_ERROR),
        (ProposalNotFoundError("proposal"), ErrorCode.PROPOSAL_NOT_FOUND),
        (
            ProposalRevisionConflictError("revision"),
            ErrorCode.REVISION_CONFLICT,
        ),
        (DuplicateProposalError("duplicate"), ErrorCode.REQUEST_CONFLICT),
        (ProposalStateError("state"), ErrorCode.PROPOSAL_NOT_DRAFT),
        (ProposalIntegrityError("integrity"), ErrorCode.PROPOSAL_INTEGRITY_ERROR),
        (
            ProposalIdentityMismatchError("identity"),
            ErrorCode.PROPOSAL_INTEGRITY_ERROR,
        ),
        (ProposalStoreError("store"), ErrorCode.PROPOSAL_INTEGRITY_ERROR),
        (StaleGraphRevisionError("stale"), ErrorCode.PROPOSAL_STALE),
        (ProposalDraftingError("drafting"), ErrorCode.INVALID_ARGUMENT),
        (ProposalNotDraftError("draft"), ErrorCode.PROPOSAL_NOT_DRAFT),
        (ProposalRevisionStaleError("stale"), ErrorCode.PROPOSAL_STALE),
        (ProposalGraphStaleError("stale"), ErrorCode.PROPOSAL_STALE),
        (ProposalDigestMismatchError("digest"), ErrorCode.PROPOSAL_DIGEST_MISMATCH),
        (
            ProposalBlockingQuestionsError("blocked"),
            ErrorCode.APPROVAL_BLOCKED,
        ),
        (
            ProposalApprovalIntegrityError("integrity"),
            ErrorCode.APPROVAL_MISMATCH,
        ),
        (ProposalApprovalError("approval"), ErrorCode.APPROVAL_BLOCKED),
        (
            RelationshipNotFoundError("relationship"),
            ErrorCode.RELATIONSHIP_INVALID,
        ),
        (
            DuplicateRelationshipError("relationship"),
            ErrorCode.RELATIONSHIP_INVALID,
        ),
        (DependencyCycleError("cycle"), ErrorCode.RELATIONSHIP_INVALID),
        (MissingReferenceError("reference"), ErrorCode.RELATIONSHIP_INVALID),
        (
            ReferenceKindMismatchError("reference"),
            ErrorCode.RELATIONSHIP_INVALID,
        ),
        (
            RelationshipNotActiveError("relationship"),
            ErrorCode.RELATIONSHIP_INVALID,
        ),
        (RelationshipStoreError("relationship"), ErrorCode.RELATIONSHIP_INVALID),
        (EvidenceStoreError("evidence"), ErrorCode.EVIDENCE_INVALID),
        (
            ImplementationAuthorizationRequiredError("terminal"),
            ErrorCode.AUTHORIZATION_REQUIRED,
        ),
        (AuthorizationRequiredError("terminal"), ErrorCode.AUTHORIZATION_REQUIRED),
        (ImplementationContractError("contract"), ErrorCode.CONTRACT_STALE),
        (ProposalExecutionError("execution"), ErrorCode.INVALID_ARGUMENT),
        (ProposalWithdrawalError("withdrawal"), ErrorCode.INVALID_ARGUMENT),
        (
            InvalidWithdrawalArgumentError("argument"),
            ErrorCode.INVALID_ARGUMENT,
        ),
        (
            AmbiguousRecordQueryError("ambiguous"),
            ErrorCode.INVALID_ARGUMENT,
        ),
        (QueryError("query"), ErrorCode.INVALID_ARGUMENT),
        (MigrationError("migration"), ErrorCode.SCHEMA_VERSION_UNSUPPORTED),
        (sqlite3.OperationalError("database"), ErrorCode.INTERNAL_ERROR),
    ],
)
def test_mapped_exception_yields_expected_code(
    error: BaseException, expected_code: ErrorCode
) -> None:
    failure = public_failure(error)

    assert failure is not None
    assert failure.code is expected_code
    assert failure.message == str(error)


def test_unmapped_exception_returns_none() -> None:
    assert public_failure(RuntimeError("unexpected")) is None


def test_internal_error_is_retryable() -> None:
    failure = public_failure(ProjectStoreError("store"))

    assert failure is not None
    assert failure.retryable is True


def test_record_not_found_is_not_retryable() -> None:
    failure = public_failure(RecordNotFoundError("record"))

    assert failure is not None
    assert failure.retryable is False


def test_public_failure_includes_actionable_recovery_hints() -> None:
    from ody_mcp.store import ProjectNotFoundError, SchemaUpgradeRequiredError

    missing = public_failure(ProjectNotFoundError("no db"))
    assert missing is not None
    assert missing.hint is not None
    assert "Hint:" in missing.render()
    assert "ody-mcp init" in missing.render()

    upgrade = public_failure(SchemaUpgradeRequiredError("old schema"))
    assert upgrade is not None
    assert upgrade.hint is not None
    assert "ody-mcp migrate" in upgrade.render()

    contract = public_failure(ImplementationContractError("stale"))
    assert contract is not None
    assert contract.hint is not None
    assert "get_implementation_contract_history" in contract.render()
