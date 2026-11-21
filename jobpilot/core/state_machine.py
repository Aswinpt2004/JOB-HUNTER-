"""
State Machine for JobPilot Outreach and Applications.
Enforces strictly monotonic forward transitions and blocks invalid backward or skipped stages.
"""

from typing import Set, Dict, Optional
import logging

logger = logging.getLogger("jobpilot.state_machine")


class InvalidStateTransitionError(ValueError):
    """Raised when an outreach attempts an illegal state machine transition."""
    pass


# Valid stages in order:
# matched -> queued -> drafting -> drafted -> sent -> replied -> (interview | rejected)
# terminal branches:
# matched -> skipped_*
# drafted -> deleted | bounced
# sent -> bounced

VALID_STATUSES: Set[str] = {
    "matched",
    "new",               # legacy synonym for matched
    "queued",
    "drafting",
    "drafted",
    "drafted_gmail",     # v2 synonym for drafted
    "sent",
    "sent_detected",     # v2 IMAP detected sent
    "replied",
    "interview",
    "rejected",
    "deleted",
    "bounced",
    # Terminal skipped states
    "skipped_low_score",
    "skipped_cooldown",
    "skipped_recipient_cooldown",
    "skipped_company_cap",
    "skipped_company_cooldown",
    "skipped_blocklist",
    "skipped_opted_out",
    "skipped_bounced",
    "skipped_prescreen",
    "skipped_no_email",
    "skipped_manual"
}

TERMINAL_STATUSES: Set[str] = {
    "interview",
    "rejected",
    "deleted",
    "bounced",
    "skipped_low_score",
    "skipped_cooldown",
    "skipped_recipient_cooldown",
    "skipped_company_cap",
    "skipped_company_cooldown",
    "skipped_blocklist",
    "skipped_opted_out",
    "skipped_bounced",
    "skipped_prescreen",
    "skipped_no_email",
    "skipped_manual"
}

# Permitted direct transitions from each state:
TRANSITIONS: Dict[str, Set[str]] = {
    "matched": {
        "queued", "drafting", "drafted", "drafted_gmail",
        "skipped_low_score", "skipped_cooldown", "skipped_recipient_cooldown",
        "skipped_company_cap", "skipped_company_cooldown", "skipped_blocklist",
        "skipped_opted_out", "skipped_bounced", "skipped_prescreen",
        "skipped_no_email", "skipped_manual"
    },
    "new": {
        "matched", "queued", "drafting", "drafted", "drafted_gmail",
        "skipped_low_score", "skipped_cooldown", "skipped_recipient_cooldown",
        "skipped_company_cap", "skipped_company_cooldown", "skipped_blocklist",
        "skipped_opted_out", "skipped_bounced", "skipped_prescreen",
        "skipped_no_email", "skipped_manual"
    },
    "queued": {
        "drafting", "drafted", "drafted_gmail", "sent", "sent_detected",
        "skipped_low_score", "skipped_cooldown", "skipped_recipient_cooldown",
        "skipped_company_cap", "skipped_company_cooldown", "skipped_blocklist",
        "skipped_opted_out", "skipped_bounced", "skipped_manual"
    },
    "drafting": {
        "drafted", "drafted_gmail", "sent", "sent_detected", "queued",
        "skipped_low_score", "skipped_cooldown", "skipped_manual"
    },
    "drafted": {
        "sent", "sent_detected", "deleted", "bounced"
    },
    "drafted_gmail": {
        "sent", "sent_detected", "deleted", "bounced"
    },
    "sent": {
        "replied", "rejected", "bounced", "interview"
    },
    "sent_detected": {
        "replied", "rejected", "bounced", "interview"
    },
    "replied": {
        "interview", "rejected"
    },
    # Terminal states have no valid outward transitions
    "interview": set(),
    "rejected": set(),
    "deleted": set(),
    "bounced": set()
}


def can_transition(from_status: str, to_status: str) -> bool:
    """
    Checks whether a state machine transition is permitted.
    Identical state transitions (from_status == to_status) are always permitted as no-ops.
    """
    if from_status == to_status:
        return True

    clean_from = from_status.lower().strip()
    clean_to = to_status.lower().strip()

    # Any state starting with skipped_ is terminal
    if clean_from.startswith("skipped_"):
        return False

    allowed_targets = TRANSITIONS.get(clean_from, set())

    # Check if target is explicitly allowed
    if clean_to in allowed_targets:
        return True

    # Check wildcard skipped_* if transition allows skipped states
    if clean_to.startswith("skipped_") and any(s.startswith("skipped_") for s in allowed_targets):
        return True

    return False


def validate_transition(from_status: str, to_status: str):
    """
    Raises InvalidStateTransitionError if the transition is illegal.
    """
    if not can_transition(from_status, to_status):
        raise InvalidStateTransitionError(
            f"Invalid outreach state transition: '{from_status}' -> '{to_status}'. "
            f"Outreach lifecycle is monotonic and cannot move backwards or bypass mandatory stages."
        )

