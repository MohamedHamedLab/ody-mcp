"""Register and read immutable implementation candidates.

A candidate is one exact commit under one exact contract revision. Registration
resolves a mutable-looking reference to a full commit, refuses branch, tag and
working-tree names, computes the contract's path scope at that commit and
stores the verdict. A candidate with violations is recorded, not refused: the
owner and reviewer see the finding. Rows are append-only and never updated or
deleted.

A candidate inherits nothing from an earlier candidate. Changing the candidate
therefore makes evidence recorded against another candidate inapplicable.
"""

import hashlib
import json
import re
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError

from ..domain.candidates import (
    MAX_CANDIDATE_UNAUTHORIZED_PATHS,
    CandidateScopeReasonCount,
    CandidateScopeSummary,
    ImplementationCandidate,
)
from ..domain.implementation import ImplementationScopeArgumentError
from ..implementation_store import ImplementationContractError, load_contract
from ..integrations.git import (
    GitNotARepositoryError,
    is_ancestor,
    resolve_commit,
    resolve_repository_root,
    symbolic_ref_name,
)
from ..store import ProjectStore, require_schema_version
from .implementation_baseline import load_contract_baseline
from .scope_check import ScopeCheck, ScopeVerdict, check_scope

_FEATURE = "Implementation candidates"
_MINIMUM_SCHEMA = 16

_HEX_OBJECT_NAME = re.compile(r"^[0-9a-fA-F]{4,64}$")
_WORKING_TREE_TOKENS = frozenset(("worktree", "working-tree", "working_tree"))

_MUTABLE_REFERENCE_MESSAGE = (
    "An implementation candidate must name an immutable commit. A branch, tag, "
    "HEAD or working tree is mutable, so register a full or abbreviated hexadecimal "
    "commit object name instead."
)

_CANDIDATE_COLUMNS = (
    "id",
    "contract_id",
    "contract_revision",
    "baseline_commit",
    "candidate_commit",
    "scope_verdict",
    "scope_summary",
    "created_at",
    "created_by",
    "digest",
)


class ImplementationCandidateArgumentError(ImplementationScopeArgumentError):
    """A candidate registration argument is invalid or names a mutable reference."""


class ImplementationCandidateNotFoundError(ImplementationScopeArgumentError):
    """No implementation candidate is stored under the requested id."""


class ImplementationCandidateConflictError(ImplementationContractError):
    """An existing candidate row does not match its recomputed digest."""


def _require_schema(connection) -> int:
    return require_schema_version(connection, feature=_FEATURE, minimum=_MINIMUM_SCHEMA)


def _validate_created_by(created_by: str) -> str:
    if not isinstance(created_by, str) or not created_by.strip():
        raise ImplementationCandidateArgumentError("A candidate author is required.")
    return created_by.strip()


def _resolve_candidate_commit(root, candidate_commit: str) -> str:
    if not isinstance(candidate_commit, str) or not candidate_commit:
        raise ImplementationCandidateArgumentError(_MUTABLE_REFERENCE_MESSAGE)

    token = candidate_commit
    if (
        token.upper() == "HEAD"
        or token == "@"
        or token.startswith("refs/")
        or token.lower() in _WORKING_TREE_TOKENS
        or not _HEX_OBJECT_NAME.fullmatch(token)
    ):
        raise ImplementationCandidateArgumentError(_MUTABLE_REFERENCE_MESSAGE)

    # An unknown object name is not a mutable reference; it is a missing
    # commit and keeps its own COMMIT_NOT_FOUND identity.
    resolved = resolve_commit(root, token)

    if symbolic_ref_name(root, token) is not None:
        raise ImplementationCandidateArgumentError(
            f"{token!r} names a symbolic reference, which is mutable. " + _MUTABLE_REFERENCE_MESSAGE
        )
    if not resolved.lower().startswith(token.lower()):
        raise ImplementationCandidateArgumentError(
            f"{token!r} does not name the resolved commit {resolved}. " + _MUTABLE_REFERENCE_MESSAGE
        )
    return resolved


def _require_baseline(connection, contract_id: UUID, revision: int):
    baseline = load_contract_baseline(connection, contract_id, revision)
    if baseline is None:
        raise ImplementationCandidateArgumentError(
            "The contract revision records no repository root and no baseline commit; "
            "an implementation candidate requires both."
        )

    missing: list[str] = []
    if baseline.repository_root is None:
        missing.append("repository root")
    if baseline.baseline_commit is None:
        missing.append("baseline commit")

    if missing:
        if len(missing) == 2:
            raise ImplementationCandidateArgumentError(
                "The contract revision records neither a repository root nor a baseline "
                "commit; an implementation candidate requires both."
            )
        raise ImplementationCandidateArgumentError(
            f"The contract revision records no {missing[0]}; an implementation candidate "
            "requires one."
        )

    if not baseline.captured:
        raise ImplementationCandidateArgumentError(
            "The contract revision has no captured baseline; an implementation candidate "
            "requires a repository root and baseline commit captured at authorization."
        )

    return baseline


def _summary_from_check(check: ScopeCheck) -> CandidateScopeSummary:
    unauthorized = check.unauthorized_paths

    reason_counts: dict[str, int] = {}
    for item in unauthorized:
        reason_counts[item.reason] = reason_counts.get(item.reason, 0) + 1

    unique_paths = sorted({item.path for item in unauthorized})
    visible_paths = unique_paths[:MAX_CANDIDATE_UNAUTHORIZED_PATHS]
    omitted = len(unique_paths) - len(visible_paths)

    if not check.checked:
        verdict = "unchecked"
    elif check.verdict is ScopeVerdict.CLEAN:
        verdict = "clean"
    else:
        verdict = "violations"

    unchecked_reason = check.reasons[0].code.value if not check.checked and check.reasons else None

    return CandidateScopeSummary(
        verdict=verdict,
        changed_path_count=len(check.changed_paths),
        authorized_path_count=len(check.authorized_paths),
        unauthorized_path_count=len(unauthorized),
        unsupported_path_count=len(check.unsupported),
        ignored_pre_existing_count=len(check.ignored_pre_existing),
        unauthorized_by_reason=tuple(
            CandidateScopeReasonCount(reason=reason, count=reason_counts[reason])
            for reason in sorted(reason_counts)
        ),
        unauthorized_paths=tuple(visible_paths),
        omitted_unauthorized_path_count=omitted,
        unchecked_reason=unchecked_reason,
    )


def _summary_json(summary: CandidateScopeSummary) -> str:
    return json.dumps(
        summary.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _candidate_digest(
    *,
    candidate_id: str,
    contract_id: str,
    contract_revision: int,
    baseline_commit: str,
    candidate_commit: str,
    scope_verdict: str,
    scope_summary_text: str,
    created_at: str,
    created_by: str,
) -> str:
    document = {
        "id": candidate_id,
        "contract_id": contract_id,
        "contract_revision": contract_revision,
        "baseline_commit": baseline_commit,
        "candidate_commit": candidate_commit,
        "scope_verdict": scope_verdict,
        "scope_summary": json.loads(scope_summary_text),
        "created_at": created_at,
        "created_by": created_by,
    }
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _digest_from_row(row) -> str:
    return _candidate_digest(
        candidate_id=row["id"],
        contract_id=row["contract_id"],
        contract_revision=row["contract_revision"],
        baseline_commit=row["baseline_commit"],
        candidate_commit=row["candidate_commit"],
        scope_verdict=row["scope_verdict"],
        scope_summary_text=row["scope_summary"],
        created_at=row["created_at"],
        created_by=row["created_by"],
    )


def _candidate_from_row(row) -> ImplementationCandidate:
    try:
        summary = CandidateScopeSummary.model_validate_json(row["scope_summary"])
        return ImplementationCandidate(
            id=UUID(row["id"]),
            contract_id=UUID(row["contract_id"]),
            contract_revision=row["contract_revision"],
            baseline_commit=row["baseline_commit"],
            candidate_commit=row["candidate_commit"],
            scope_verdict=row["scope_verdict"],
            scope_summary=summary,
            created_at=datetime.fromisoformat(row["created_at"]),
            created_by=row["created_by"],
            digest=row["digest"],
        )
    except (ValidationError, ValueError, TypeError):
        raise ImplementationCandidateConflictError(
            f"Implementation candidate {row['id']} does not store a valid candidate document."
        ) from None


def _select_candidate(connection, contract_id: UUID, revision: int, candidate_commit: str):
    return connection.execute(
        f"""
        SELECT {", ".join(_CANDIDATE_COLUMNS)}
        FROM implementation_candidates
        WHERE contract_id = ? AND contract_revision = ? AND candidate_commit = ?
        """,
        (str(contract_id), revision, candidate_commit),
    ).fetchone()


def _existing_candidate(row) -> ImplementationCandidate:
    candidate = _candidate_from_row(row)
    if _digest_from_row(row) != row["digest"]:
        raise ImplementationCandidateConflictError(
            f"Implementation candidate {row['id']} does not match its recorded digest."
        )
    return candidate


def register_implementation_candidate(
    store: ProjectStore,
    contract_id: UUID,
    revision: int,
    candidate_commit: str,
    created_by: str,
) -> ImplementationCandidate:
    """Register one immutable commit under one exact contract revision."""
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ImplementationCandidateArgumentError(
            "Implementation contract revision must be an integer greater than or equal to 1."
        )
    author = _validate_created_by(created_by)

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        load_contract(connection, contract_id, revision)
        baseline = _require_baseline(connection, contract_id, revision)

    try:
        repository_root = resolve_repository_root(baseline.repository_root)
    except GitNotARepositoryError:
        raise ImplementationCandidateArgumentError(
            f"The recorded repository root {baseline.repository_root!r} no longer resolves "
            "to a Git worktree, so the candidate commit cannot be checked."
        ) from None

    resolved_baseline = resolve_commit(repository_root, baseline.baseline_commit)
    resolved_candidate = _resolve_candidate_commit(repository_root, candidate_commit)

    if not is_ancestor(repository_root, resolved_baseline, resolved_candidate):
        raise ImplementationCandidateArgumentError(
            f"The baseline commit {resolved_baseline} is not an ancestor of the candidate "
            f"commit {resolved_candidate}, so the candidate does not describe this "
            "implementation."
        )

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        existing = _select_candidate(connection, contract_id, revision, resolved_candidate)
        if existing is not None:
            return _existing_candidate(existing)

    check = check_scope(
        store,
        contract_id,
        revision,
        resolved_candidate,
        include_untracked=False,
    )
    summary = _summary_from_check(check)
    summary_text = _summary_json(summary)

    created_at = datetime.now(UTC)
    created_at_text = created_at.isoformat()

    candidate = ImplementationCandidate(
        id=uuid4(),
        contract_id=contract_id,
        contract_revision=revision,
        baseline_commit=resolved_baseline,
        candidate_commit=resolved_candidate,
        scope_verdict=summary.verdict,
        scope_summary=summary,
        created_at=created_at,
        created_by=author,
        digest="0" * 64,
    )
    digest = _candidate_digest(
        candidate_id=str(candidate.id),
        contract_id=str(candidate.contract_id),
        contract_revision=candidate.contract_revision,
        baseline_commit=candidate.baseline_commit,
        candidate_commit=candidate.candidate_commit,
        scope_verdict=candidate.scope_verdict,
        scope_summary_text=summary_text,
        created_at=created_at_text,
        created_by=candidate.created_by,
    )
    candidate = candidate.model_copy(update={"digest": digest})

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)
        load_contract(connection, contract_id, revision)
        existing = _select_candidate(connection, contract_id, revision, resolved_candidate)
        if existing is not None:
            return _existing_candidate(existing)

        connection.execute(
            """
            INSERT INTO implementation_candidates (
                id, contract_id, contract_revision, baseline_commit, candidate_commit,
                scope_verdict, scope_summary, created_at, created_by, digest
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(candidate.id),
                str(candidate.contract_id),
                candidate.contract_revision,
                candidate.baseline_commit,
                candidate.candidate_commit,
                candidate.scope_verdict,
                summary_text,
                created_at_text,
                candidate.created_by,
                candidate.digest,
            ),
        )

    return candidate


def get_implementation_candidate(
    store: ProjectStore,
    candidate_id: UUID,
) -> ImplementationCandidate:
    """Read one stored candidate and verify its digest."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        row = connection.execute(
            f"""
            SELECT {", ".join(_CANDIDATE_COLUMNS)}
            FROM implementation_candidates
            WHERE id = ?
            """,
            (str(candidate_id),),
        ).fetchone()

    if row is None:
        raise ImplementationCandidateNotFoundError(
            f"Implementation candidate not found: {candidate_id}"
        )
    return _existing_candidate(row)
