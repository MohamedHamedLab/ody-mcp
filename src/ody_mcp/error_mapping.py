import sqlite3

from .application.implementation_acceptance import ImplementationAcceptanceConflictError
from .application.implementation_candidates import ImplementationCandidateConflictError
from .application.proposal_approval import (
    ProposalApprovalError,
    ProposalApprovalIntegrityError,
    ProposalApprovalMismatchError,
    ProposalBlockingQuestionsError,
    ProposalDigestMismatchError,
    ProposalGraphStaleError,
    ProposalNotCurrentError,
    ProposalNotDraftError,
    ProposalRevisionStaleError,
)
from .application.proposal_drafting import (
    ProposalDraftingError,
    StaleGraphRevisionError,
)
from .application.proposal_withdrawal import ProposalWithdrawalError
from .application.proposal_workflow import ProposalExecutionError
from .application.queries import QueryError
from .domain.implementation import ImplementationScopeArgumentError
from .domain.text import SingleLineTextError
from .errors import AuthorizationRequiredError, ErrorCode, PublicFailure
from .evidence_store import EvidenceIntegrityError, EvidenceStoreError
from .implementation_store import (
    ImplementationAuthorizationRequiredError,
    ImplementationContractError,
)
from .integrations.git import (
    GitArgumentError,
    GitCommandError,
    GitNotARepositoryError,
    GitObjectNotFoundError,
    GitUnavailableError,
)
from .knowledge_store import (
    AmbiguousRecordQueryError,
    DuplicateRecordError,
    KnowledgeStoreError,
    RecordIntegrityError,
    RecordKindChangeError,
    RecordNotFoundError,
    RevisionConflictError,
)
from .migrations import MigrationError
from .proposal_store import (
    DuplicateProposalError,
    ProposalIdentityMismatchError,
    ProposalIntegrityError,
    ProposalNotFoundError,
    ProposalRevisionConflictError,
    ProposalStateError,
    ProposalStoreError,
)
from .relationship_store import (
    DependencyCycleError,
    DuplicateRelationshipError,
    MissingReferenceError,
    ReferenceKindMismatchError,
    RelationshipNotActiveError,
    RelationshipNotFoundError,
    RelationshipStoreError,
)
from .request_receipt_store import RequestConflictError
from .store import (
    ProjectMismatchError,
    ProjectNotFoundError,
    ProjectStoreError,
    SchemaMetadataInvalidError,
    SchemaMigrationMissingError,
    SchemaUpgradeRequiredError,
    SchemaVersionUnsupportedError,
)

_MAPPINGS: tuple[tuple[type[BaseException], ErrorCode], ...] = (
    (ProjectNotFoundError, ErrorCode.PROJECT_NOT_FOUND),
    (ProjectMismatchError, ErrorCode.PROJECT_MISMATCH),
    (SchemaUpgradeRequiredError, ErrorCode.SCHEMA_UPGRADE_REQUIRED),
    (SchemaVersionUnsupportedError, ErrorCode.SCHEMA_VERSION_UNSUPPORTED),
    (SchemaMigrationMissingError, ErrorCode.SCHEMA_MIGRATION_MISSING),
    (SchemaMetadataInvalidError, ErrorCode.SCHEMA_METADATA_INVALID),
    (ProjectStoreError, ErrorCode.INTERNAL_ERROR),
    (RecordNotFoundError, ErrorCode.RECORD_NOT_FOUND),
    (DuplicateRecordError, ErrorCode.REQUEST_CONFLICT),
    (RevisionConflictError, ErrorCode.REVISION_CONFLICT),
    (RecordKindChangeError, ErrorCode.RECORD_INTEGRITY_ERROR),
    (RecordIntegrityError, ErrorCode.RECORD_INTEGRITY_ERROR),
    (AmbiguousRecordQueryError, ErrorCode.INVALID_ARGUMENT),
    (KnowledgeStoreError, ErrorCode.RECORD_INTEGRITY_ERROR),
    (ProposalNotFoundError, ErrorCode.PROPOSAL_NOT_FOUND),
    (ProposalRevisionConflictError, ErrorCode.REVISION_CONFLICT),
    (DuplicateProposalError, ErrorCode.REQUEST_CONFLICT),
    (ProposalStateError, ErrorCode.PROPOSAL_NOT_DRAFT),
    (ProposalIntegrityError, ErrorCode.PROPOSAL_INTEGRITY_ERROR),
    (ProposalIdentityMismatchError, ErrorCode.PROPOSAL_INTEGRITY_ERROR),
    (ProposalStoreError, ErrorCode.PROPOSAL_INTEGRITY_ERROR),
    (StaleGraphRevisionError, ErrorCode.PROPOSAL_STALE),
    (ProposalDraftingError, ErrorCode.INVALID_ARGUMENT),
    (ProposalNotDraftError, ErrorCode.PROPOSAL_NOT_DRAFT),
    (ProposalNotCurrentError, ErrorCode.PROPOSAL_NOT_CURRENT),
    (ProposalRevisionStaleError, ErrorCode.PROPOSAL_STALE),
    (ProposalGraphStaleError, ErrorCode.PROPOSAL_STALE),
    (ProposalDigestMismatchError, ErrorCode.PROPOSAL_DIGEST_MISMATCH),
    (ProposalBlockingQuestionsError, ErrorCode.APPROVAL_BLOCKED),
    (ProposalApprovalIntegrityError, ErrorCode.APPROVAL_MISMATCH),
    (ProposalApprovalMismatchError, ErrorCode.APPROVAL_MISMATCH),
    (ProposalApprovalError, ErrorCode.APPROVAL_BLOCKED),
    (RelationshipNotFoundError, ErrorCode.RELATIONSHIP_INVALID),
    (DuplicateRelationshipError, ErrorCode.RELATIONSHIP_INVALID),
    (DependencyCycleError, ErrorCode.RELATIONSHIP_INVALID),
    (MissingReferenceError, ErrorCode.RELATIONSHIP_INVALID),
    (ReferenceKindMismatchError, ErrorCode.RELATIONSHIP_INVALID),
    (RelationshipNotActiveError, ErrorCode.RELATIONSHIP_INVALID),
    (RelationshipStoreError, ErrorCode.RELATIONSHIP_INVALID),
    (RequestConflictError, ErrorCode.REQUEST_CONFLICT),
    (EvidenceIntegrityError, ErrorCode.EVIDENCE_INTEGRITY_ERROR),
    (EvidenceStoreError, ErrorCode.EVIDENCE_INVALID),
    (GitArgumentError, ErrorCode.INVALID_ARGUMENT),
    (GitNotARepositoryError, ErrorCode.INVALID_ARGUMENT),
    (GitObjectNotFoundError, ErrorCode.COMMIT_NOT_FOUND),
    (GitUnavailableError, ErrorCode.GIT_UNAVAILABLE),
    (GitCommandError, ErrorCode.INTERNAL_ERROR),
    (
        ImplementationAuthorizationRequiredError,
        ErrorCode.AUTHORIZATION_REQUIRED,
    ),
    (AuthorizationRequiredError, ErrorCode.AUTHORIZATION_REQUIRED),
    (ImplementationAcceptanceConflictError, ErrorCode.REQUEST_CONFLICT),
    (ImplementationScopeArgumentError, ErrorCode.INVALID_ARGUMENT),
    (SingleLineTextError, ErrorCode.INVALID_ARGUMENT),
    (ImplementationCandidateConflictError, ErrorCode.REQUEST_CONFLICT),
    (ImplementationContractError, ErrorCode.CONTRACT_STALE),
    (ProposalExecutionError, ErrorCode.INVALID_ARGUMENT),
    (ProposalWithdrawalError, ErrorCode.INVALID_ARGUMENT),
    (QueryError, ErrorCode.INVALID_ARGUMENT),
    (MigrationError, ErrorCode.SCHEMA_VERSION_UNSUPPORTED),
    (sqlite3.Error, ErrorCode.INTERNAL_ERROR),
)


_HINTS: dict[ErrorCode, str] = {
    ErrorCode.PROJECT_NOT_FOUND: "Run `ody-mcp init` to initialize the project database.",
    ErrorCode.SCHEMA_UPGRADE_REQUIRED: "Run `ody-mcp migrate --state <db>` to upgrade the schema.",
    ErrorCode.CONTRACT_STALE: (
        "Call `get_implementation_contract_history` or `get_engineering_handoff` to inspect "
        "the current authorized revision."
    ),
    ErrorCode.AUTHORIZATION_REQUIRED: (
        "Ask the human owner to run the required approval/authorization CLI command."
    ),
    ErrorCode.PROPOSAL_STALE: (
        "Reload the current graph revision with `get_project_summary` and revise the draft."
    ),
    ErrorCode.REVISION_CONFLICT: (
        "Fetch the latest revision before retrying with the updated expected revision."
    ),
    ErrorCode.COMMIT_NOT_FOUND: (
        "Confirm the commit SHA exists in this repository and retry with a valid commit."
    ),
    ErrorCode.GIT_UNAVAILABLE: "Ensure `git` is installed and accessible inside the project root.",
    ErrorCode.SCOPE_VIOLATION: (
        "Run `check_implementation_scope` to inspect unauthorized paths before continuing."
    ),
}


def public_failure(exc: BaseException) -> PublicFailure | None:
    for exception_type, code in _MAPPINGS:
        if isinstance(exc, exception_type):
            return PublicFailure(
                code=code,
                message=str(exc),
                retryable=code is ErrorCode.INTERNAL_ERROR,
                hint=_HINTS.get(code),
            )

    return None
