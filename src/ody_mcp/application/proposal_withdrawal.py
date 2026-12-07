"""Supported draft withdrawal.

Withdrawal abandons a draft proposal. It records who withdrew it, when and
optionally why, and ends further revision or approval. It is ordinary draft
management rather than an owner-authority operation because it can only
reduce what may happen: it never applies operations, retires records or
touches engineering knowledge, relationships or the graph revision.
"""

from datetime import UTC, datetime
from uuid import UUID

from ..domain.proposals import ChangeProposal, ProposalStatus
from ..proposal_store import ProposalStateError, load_proposal
from ..store import ProjectStore, require_schema_version


class ProposalWithdrawalError(Exception):
    pass


class InvalidWithdrawalArgumentError(ProposalWithdrawalError):
    pass


def withdraw_proposal(
    project_store: ProjectStore,
    proposal_id: UUID,
    *,
    withdrawn_by: str,
    reason: str | None = None,
) -> ChangeProposal:
    """
    Withdraw a draft proposal, recording attribution and time.

    An already withdrawn proposal is returned unchanged, including its
    original timestamp, regardless of the new arguments. Applied proposals
    cannot be withdrawn. Nothing outside the proposal's lifecycle state is
    modified.
    """

    if not withdrawn_by.strip():
        raise InvalidWithdrawalArgumentError("An attributor is required to withdraw a proposal.")

    if reason is not None and not reason.strip():
        raise InvalidWithdrawalArgumentError("A withdrawal reason must contain text.")

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")

        require_schema_version(
            connection,
            feature="Proposal withdrawal",
            minimum=10,
        )

        proposal = load_proposal(connection, proposal_id)

        if proposal.status is ProposalStatus.WITHDRAWN:
            return proposal

        if proposal.status is not ProposalStatus.DRAFT:
            raise ProposalStateError(
                f"Proposal {proposal_id} is {proposal.status.value}, not draft."
            )

        withdrawn_at = datetime.now(UTC)
        stored_reason = reason.strip() if reason is not None else None

        updated = connection.execute(
            """
            UPDATE change_proposals
            SET status = 'withdrawn',
                withdrawn_at = ?,
                withdrawn_by = ?,
                withdrawn_reason = ?
            WHERE id = ?
              AND status = 'draft'
            """,
            (
                withdrawn_at.isoformat(),
                withdrawn_by.strip(),
                stored_reason,
                str(proposal_id),
            ),
        )

        if updated.rowcount != 1:
            raise ProposalStateError(f"Proposal {proposal_id} changed concurrently.")

        return load_proposal(connection, proposal_id)
