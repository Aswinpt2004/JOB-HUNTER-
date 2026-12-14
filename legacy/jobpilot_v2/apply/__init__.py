"""
JobPilot Apply Layer
"""
from jobpilot.apply.email_sender import send_application_email, process_approved_queue
from jobpilot.apply.ats_assist import run_ats_assistant
from jobpilot.apply.packet import build_apply_packet
from jobpilot.apply.gmail_drafts import draft_all_qualified_jobs_to_gmail, save_draft_to_gmail
from jobpilot.apply.reconcile import reconcile_gmail_status

__all__ = [
    "send_application_email",
    "process_approved_queue",
    "run_ats_assistant",
    "build_apply_packet",
    "draft_all_qualified_jobs_to_gmail",
    "save_draft_to_gmail",
    "reconcile_gmail_status"
]

