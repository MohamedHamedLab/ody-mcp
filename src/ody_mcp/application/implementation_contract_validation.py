"""Read-only implementation contract validation.

Eligibility reported here means that no known blocker was found. It does not
mean that the contract has been verified as safe to proceed: several checks
require capabilities that do not exist yet and are reported explicitly as
``not_checked``.
"""

import re
from enum import StrEnum
from typing import cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.implementation import (
    BASELINE_COMMIT_PATTERN,
    ContractRevisionState,
    ImplementationContract,
)
from ..domain.knowledge import Behavior
from ..implementation_store import (
    ImplementationContractError,
    decode_contract_revision,
)
from ..knowledge_store import KnowledgeStoreError, RecordNotFoundError, load_record
from ..proposal_store import (
    ProposalStoreError,
    get_approval,
    load_revision,
    proposal_digest,
)
from ..store import ProjectStore, require_schema_version
from .proposal_workflow import current_graph_revision


class ContractIssueCategory(StrEnum):
    STRUCTURAL = "structural"
    ENGINEERING_BINDING = "engineering_binding"
    SCOPE_COMPLETENESS = "scope_completeness"
    UNCHECKED = "unchecked"


class ContractIssueCode(StrEnum):
    CONTRACT_MISSING = "contract_missing"
    CONTRACT_REVISION_MISSING = "contract_revision_missing"
    CONTRACT_DOCUMENT_INVALID = "contract_document_invalid"
    CONTRACT_REVISION_NOT_CURRENT = "contract_revision_not_current"
    CONTRACT_STATE_NOT_AUTHORIZED = "contract_state_not_authorized"
    PROPOSAL_APPROVAL_MISSING = "proposal_approval_missing"
    PROPOSAL_LINEAGE_MISMATCH = "proposal_lineage_mismatch"
    SCOPED_RECORD_MISSING = "scoped_record_missing"
    SCOPED_RECORD_SUPERSEDED = "scoped_record_superseded"
    NO_IMPLEMENTABLE_BEHAVIOR = "no_implementable_behavior"
    CONSTRAINING_DECISION_CHANGED = "constraining_decision_changed"
    CRITERION_NOT_IN_BEHAVIOR = "criterion_not_in_behavior"
    ALLOWED_PATHS_MISSING = "allowed_paths_missing"
    BASELINE_COMMIT_MISSING = "baseline_commit_missing"
    BASELINE_COMMIT_INVALID = "baseline_commit_invalid"
    UNRESOLVED_IMPLEMENTATION_QUESTION = "unresolved_implementation_question"
    BASELINE_COMMIT_UNVERIFIED = "baseline_commit_unverified"
    DIFF_SCOPE_UNVERIFIED = "diff_scope_unverified"
    VERIFICATION_SPEC_UNVERIFIED = "verification_spec_unverified"
    SYMBOL_RESTRICTIONS_UNSUPPORTED = "symbol_restrictions_unsupported"


class ContractIssueSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    NOT_CHECKED = "not_checked"


class ContractIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    category: ContractIssueCategory
    code: ContractIssueCode
    severity: ContractIssueSeverity
    message: str
    subject_id: UUID | None = None


class ImplementationContractValidation(BaseModel):
    """The result of validating one implementation contract revision.

    ``eligible`` is True exactly when no issue has ``error`` severity.
    Warnings and ``not_checked`` findings never make a contract ineligible,
    so eligibility means "no known blocker", not "verified safe to proceed".
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_id: UUID
    revision: int | None
    current_revision: int | None
    state: ContractRevisionState | None
    eligible: bool
    issues: tuple[ContractIssue, ...]
    checked_at_graph_revision: int


_CATEGORY_RANK = {
    ContractIssueCategory.STRUCTURAL: 0,
    ContractIssueCategory.ENGINEERING_BINDING: 1,
    ContractIssueCategory.SCOPE_COMPLETENESS: 2,
    ContractIssueCategory.UNCHECKED: 3,
}

_UNCHECKED_ISSUES = (
    ContractIssue(
        category=ContractIssueCategory.UNCHECKED,
        code=ContractIssueCode.BASELINE_COMMIT_UNVERIFIED,
        severity=ContractIssueSeverity.NOT_CHECKED,
        message=(
            "Baseline commit existence and repository identity were not checked; "
            "they require the Git adapter (Phase 4)."
        ),
    ),
    ContractIssue(
        category=ContractIssueCategory.UNCHECKED,
        code=ContractIssueCode.DIFF_SCOPE_UNVERIFIED,
        severity=ContractIssueSeverity.NOT_CHECKED,
        message=("Diff scope and allowed/prohibited path enforcement were not checked (Phase 4)."),
    ),
    ContractIssue(
        category=ContractIssueCategory.UNCHECKED,
        code=ContractIssueCode.VERIFICATION_SPEC_UNVERIFIED,
        severity=ContractIssueSeverity.NOT_CHECKED,
        message=(
            "Required verification specifications and per-criterion coverage by checks "
            "were not checked (Phase 5)."
        ),
    ),
    ContractIssue(
        category=ContractIssueCategory.UNCHECKED,
        code=ContractIssueCode.SYMBOL_RESTRICTIONS_UNSUPPORTED,
        severity=ContractIssueSeverity.NOT_CHECKED,
        message="Symbol-level restrictions are not supported and were not checked.",
    ),
)


def _issue(
    category: ContractIssueCategory,
    code: ContractIssueCode,
    message: str,
    *,
    subject_id: UUID | None = None,
) -> ContractIssue:
    return ContractIssue(
        category=category,
        code=code,
        severity=ContractIssueSeverity.ERROR,
        message=message,
        subject_id=subject_id,
    )


def _sort_key(issue: ContractIssue) -> tuple[int, str, str, str]:
    return (
        _CATEGORY_RANK[issue.category],
        issue.code.value,
        str(issue.subject_id or ""),
        issue.message,
    )


def _check_proposal_lineage(
    connection,
    contract: ImplementationContract,
    proposal_id: UUID,
    issues: list[ContractIssue],
) -> None:
    approval = get_approval(connection, proposal_id)
    if approval is None:
        issues.append(
            _issue(
                ContractIssueCategory.ENGINEERING_BINDING,
                ContractIssueCode.PROPOSAL_APPROVAL_MISSING,
                f"Proposal {proposal_id} has no recorded approval.",
                subject_id=proposal_id,
            )
        )
        return

    scoped = contract.scope.approval
    matches = (
        scoped.id == approval.id
        and scoped.proposal_revision == approval.proposal_revision
        and scoped.proposal_digest == approval.proposal_digest
    )
    if matches:
        try:
            saved = load_revision(connection, proposal_id, approval.proposal_revision)
        except ProposalStoreError:
            matches = False
        else:
            matches = proposal_digest(saved) == approval.proposal_digest

    if not matches:
        issues.append(
            _issue(
                ContractIssueCategory.ENGINEERING_BINDING,
                ContractIssueCode.PROPOSAL_LINEAGE_MISMATCH,
                (
                    f"The contract approval does not match the recorded approval for "
                    f"proposal {proposal_id}."
                ),
                subject_id=proposal_id,
            )
        )


def _check_scoped_records(
    connection,
    contract: ImplementationContract,
    issues: list[ContractIssue],
) -> None:
    records = sorted(contract.scope.records, key=lambda record: str(record.id))

    for record in records:
        try:
            load_record(connection, record.id, record.revision)
        except RecordNotFoundError:
            issues.append(
                _issue(
                    ContractIssueCategory.ENGINEERING_BINDING,
                    ContractIssueCode.SCOPED_RECORD_MISSING,
                    (f"Scoped revision {record.revision} of record {record.id} does not exist."),
                    subject_id=record.id,
                )
            )
            continue

        try:
            latest = load_record(connection, record.id)
        except RecordNotFoundError:
            issues.append(
                _issue(
                    ContractIssueCategory.ENGINEERING_BINDING,
                    ContractIssueCode.SCOPED_RECORD_MISSING,
                    f"Scoped record {record.id} does not exist.",
                    subject_id=record.id,
                )
            )
            continue

        if latest.revision != record.revision:
            issues.append(
                _issue(
                    ContractIssueCategory.ENGINEERING_BINDING,
                    ContractIssueCode.SCOPED_RECORD_SUPERSEDED,
                    (
                        f"Scoped record {record.id} has a newer revision "
                        f"({latest.revision}) than the contracted revision "
                        f"({record.revision})."
                    ),
                    subject_id=record.id,
                )
            )

    if contract.scope.work_type == "behavior_implementation" and not any(
        isinstance(record, Behavior) for record in records
    ):
        issues.append(
            _issue(
                ContractIssueCategory.ENGINEERING_BINDING,
                ContractIssueCode.NO_IMPLEMENTABLE_BEHAVIOR,
                "A behavior implementation contract scopes no behavior.",
            )
        )


def _check_constraining_decisions(
    connection,
    contract: ImplementationContract,
    issues: list[ContractIssue],
) -> None:
    scoped = {record.id: record for record in contract.scope.records}
    if not scoped:
        return

    placeholders = ", ".join("?" for _ in scoped)
    rows = connection.execute(
        f"""
        SELECT source_id, target_id
        FROM engineering_relationships
        WHERE kind = 'constrains'
          AND retired_at_revision IS NULL
          AND target_id IN ({placeholders})
        ORDER BY source_id, target_id
        """,
        tuple(str(record_id) for record_id in scoped),
    ).fetchall()

    seen: set[UUID] = set()
    for row in rows:
        decision_id = UUID(row["source_id"])
        if decision_id in seen:
            continue
        seen.add(decision_id)
        target = scoped[UUID(row["target_id"])]

        try:
            baseline = load_record(
                connection,
                decision_id,
                at_graph_revision=contract.authorized_graph_revision,
            )
            latest = load_record(connection, decision_id)
        except (KnowledgeStoreError, RecordNotFoundError):
            issues.append(
                _issue(
                    ContractIssueCategory.ENGINEERING_BINDING,
                    ContractIssueCode.CONSTRAINING_DECISION_CHANGED,
                    (
                        f"Constraining decision {decision_id} cannot be established "
                        f"at the contract's baseline graph revision for scoped record "
                        f"'{target.title}' ({target.id})."
                    ),
                    subject_id=decision_id,
                )
            )
            continue

        if baseline.revision != latest.revision:
            issues.append(
                _issue(
                    ContractIssueCategory.ENGINEERING_BINDING,
                    ContractIssueCode.CONSTRAINING_DECISION_CHANGED,
                    (
                        f"Constraining decision {decision_id} was revised after the "
                        f"contract was authorized; it constrains scoped record "
                        f"'{target.title}' ({target.id})."
                    ),
                    subject_id=decision_id,
                )
            )


def _check_criteria(
    connection, contract: ImplementationContract, issues: list[ContractIssue]
) -> None:
    for record in sorted(contract.scope.records, key=lambda item: str(item.id)):
        if not isinstance(record, Behavior):
            continue

        try:
            stored = load_record(connection, record.id, record.revision)
        except RecordNotFoundError:
            continue

        defined = (
            {criterion.id for criterion in stored.acceptance_criteria}
            if isinstance(stored, Behavior)
            else set()
        )
        foreign = sorted(
            (
                criterion.id
                for criterion in record.acceptance_criteria
                if criterion.id not in defined
            ),
            key=str,
        )
        if not foreign:
            continue

        names = ", ".join(str(criterion_id) for criterion_id in foreign)
        issues.append(
            _issue(
                ContractIssueCategory.ENGINEERING_BINDING,
                ContractIssueCode.CRITERION_NOT_IN_BEHAVIOR,
                (
                    f"Behavior {record.id} revision {record.revision} does not define "
                    f"contracted acceptance criteria: {names}."
                ),
                subject_id=record.id,
            )
        )


def _check_scope_completeness(
    contract: ImplementationContract, issues: list[ContractIssue]
) -> None:
    scope = contract.scope

    if scope.work_type == "behavior_implementation" and not scope.allowed_paths:
        issues.append(
            _issue(
                ContractIssueCategory.SCOPE_COMPLETENESS,
                ContractIssueCode.ALLOWED_PATHS_MISSING,
                "A behavior implementation contract records no allowed paths.",
            )
        )

    if scope.work_type == "behavior_implementation" and scope.baseline_commit is None:
        issues.append(
            _issue(
                ContractIssueCategory.SCOPE_COMPLETENESS,
                ContractIssueCode.BASELINE_COMMIT_MISSING,
                "A behavior implementation contract records no baseline commit.",
            )
        )
    elif scope.baseline_commit is not None and not re.fullmatch(
        BASELINE_COMMIT_PATTERN, scope.baseline_commit
    ):
        issues.append(
            _issue(
                ContractIssueCategory.SCOPE_COMPLETENESS,
                ContractIssueCode.BASELINE_COMMIT_INVALID,
                f"Baseline commit {scope.baseline_commit!r} is not a valid commit hash.",
            )
        )

    if scope.open_questions:
        issues.append(
            _issue(
                ContractIssueCategory.SCOPE_COMPLETENESS,
                ContractIssueCode.UNRESOLVED_IMPLEMENTATION_QUESTION,
                (
                    "Implementation scope has unresolved open questions. They carry no "
                    "blocking flag, so every entry is treated as blocking: "
                    f"{list(scope.open_questions)}."
                ),
            )
        )


def validate_implementation_contract(
    store: ProjectStore,
    contract_id: UUID,
    revision: int | None = None,
) -> ImplementationContractValidation:
    """Validate one implementation contract revision without modifying anything."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return validate_implementation_contract_at_connection(connection, contract_id, revision)


def validate_implementation_contract_at_connection(
    connection,
    contract_id: UUID,
    revision: int | None = None,
    *,
    require_authorized: bool = True,
) -> ImplementationContractValidation:
    """Validate a revision inside an existing connection.

    ``require_authorized=False`` omits the draft-state blocker so the
    authorisation operation can validate the revision it is about to authorize.
    Every other check is identical.
    """
    issues: list[ContractIssue] = []
    selected: int | None = None
    current_revision: int | None = None
    state: ContractRevisionState | None = None
    contract: ImplementationContract | None = None

    require_schema_version(
        connection,
        feature="Implementation contract validation",
        minimum=12,
    )
    checked_at_graph_revision = current_graph_revision(connection)

    row = connection.execute(
        """
        SELECT proposal_id, current_revision
        FROM implementation_contracts
        WHERE id = ?
        """,
        (str(contract_id),),
    ).fetchone()

    if row is None:
        issues.append(
            _issue(
                ContractIssueCategory.STRUCTURAL,
                ContractIssueCode.CONTRACT_MISSING,
                f"Implementation contract not found: {contract_id}.",
            )
        )
    else:
        proposal_id = UUID(row["proposal_id"])
        current_revision = row["current_revision"]
        selected = revision if revision is not None else current_revision

        if revision is not None and revision != current_revision:
            issues.append(
                _issue(
                    ContractIssueCategory.STRUCTURAL,
                    ContractIssueCode.CONTRACT_REVISION_NOT_CURRENT,
                    (
                        f"Revision {revision} is not current; the contract's current "
                        f"revision is {current_revision}."
                    ),
                )
            )

        revision_row = connection.execute(
            """
            SELECT revision, payload, digest, state
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = ?
            """,
            (str(contract_id), selected),
        ).fetchone()

        if revision_row is None:
            issues.append(
                _issue(
                    ContractIssueCategory.STRUCTURAL,
                    ContractIssueCode.CONTRACT_REVISION_MISSING,
                    f"Implementation contract revision {selected} does not exist.",
                )
            )
        else:
            state = cast(ContractRevisionState, revision_row["state"])
            if state != "authorized" and require_authorized:
                issues.append(
                    _issue(
                        ContractIssueCategory.STRUCTURAL,
                        ContractIssueCode.CONTRACT_STATE_NOT_AUTHORIZED,
                        (
                            f"Implementation contract revision {selected} is a draft and "
                            "does not authorize work."
                        ),
                    )
                )

            try:
                contract = decode_contract_revision(
                    contract_id,
                    selected,
                    revision_row["payload"],
                    revision_row["digest"],
                )
            except ImplementationContractError as error:
                issues.append(
                    _issue(
                        ContractIssueCategory.STRUCTURAL,
                        ContractIssueCode.CONTRACT_DOCUMENT_INVALID,
                        str(error),
                    )
                )
            else:
                if (
                    contract.id != contract_id
                    or str(contract.scope.approval.proposal_id) != row["proposal_id"]
                ):
                    issues.append(
                        _issue(
                            ContractIssueCategory.STRUCTURAL,
                            ContractIssueCode.CONTRACT_DOCUMENT_INVALID,
                            (
                                f"Implementation contract {contract_id} revision "
                                f"{selected} does not match its recorded identity."
                            ),
                        )
                    )
                    contract = None

    if contract is not None:
        _check_proposal_lineage(connection, contract, proposal_id, issues)
        _check_scoped_records(connection, contract, issues)
        _check_constraining_decisions(connection, contract, issues)
        _check_criteria(connection, contract, issues)
        _check_scope_completeness(contract, issues)

    issues.extend(_UNCHECKED_ISSUES)
    issues.sort(key=_sort_key)

    return ImplementationContractValidation(
        contract_id=contract_id,
        revision=selected if row is not None else revision,
        current_revision=current_revision,
        state=state,
        eligible=not any(issue.severity == ContractIssueSeverity.ERROR for issue in issues),
        issues=tuple(issues),
        checked_at_graph_revision=checked_at_graph_revision,
    )
