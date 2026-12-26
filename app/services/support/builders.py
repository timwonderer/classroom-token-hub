"""Support domain view-model builders (SPEC-UI-001 §VII, §IX).

Turn Issue rows and related support records into presentation objects for the
teacher and sysadmin support pages. Every timestamp leaves here as
presentation-ready text, localized through the canonical temporal resolver
(``app.utils.temporal_display``, SPEC-TIME-001); templates only print it.
"""

from __future__ import annotations

from app.models import Issue
from app.utils.opaque_refs import make_opaque_ref
from app.utils.temporal_display import format_date, format_timestamp
from app.services import obligations_service
from types import SimpleNamespace


def build_teacher_issue_view(ctx, issue, student_display_name, class_label):
    """Plain-dict view of an Issue row plus its resolved identity fields.

    ``teacher_reviewed_at``, ``sysadmin_resolved_at`` and ``closed_at`` stay
    alongside their display text because the detail page shows those sections
    only when the event happened.
    """
    return {
        'id': issue.id,
        'status': issue.status,
        'student_display_name': student_display_name,
        'class_label': class_label,
        'category': {'name': issue.category.name if issue.category else 'Unknown'},
        'issue_type': issue.issue_type,
        'related_transaction_id': issue.related_transaction_id,
        'student_explanation': issue.student_explanation or '',
        'student_expected_outcome': issue.student_expected_outcome,
        'submitted_at_display': format_timestamp(ctx, issue.submitted_at),
        'updated_at_display': format_timestamp(ctx, issue.updated_at),
        'escalated_at_display': format_timestamp(ctx, issue.escalated_at),
        'escalation_reason': issue.escalation_reason,
        'teacher_resolution': issue.teacher_resolution,
        'teacher_reviewed_at': issue.teacher_reviewed_at,
        'teacher_reviewed_at_display': format_timestamp(ctx, issue.teacher_reviewed_at),
        'teacher_notes': issue.teacher_notes,
        'teacher_diagnostic_note': issue.teacher_diagnostic_note,
        'sysadmin_notes': issue.sysadmin_notes,
        'sysadmin_resolved_at': issue.sysadmin_resolved_at,
        'sysadmin_resolved_at_display': format_timestamp(ctx, issue.sysadmin_resolved_at),
        'closed_at': issue.closed_at,
        'closed_at_display': format_timestamp(ctx, issue.closed_at),
        'closed_by_type': issue.closed_by_type,
        'context_snapshot': issue.context_snapshot,
        # The snapshot's frozen ISO timestamps, shown as class-local dates.
        'recent_transactions': [
            {**txn, 'date_display': format_date(ctx, txn.get('timestamp')) if txn.get('timestamp') else 'N/A'}
            for txn in ((issue.context_snapshot or {}).get('recent_transactions') or [])[:5]
        ],
        'page_url': issue.page_url,
        'system_metadata': issue.system_metadata,
        'share_class_name_with_sysadmin': issue.share_class_name_with_sysadmin,
        # Relationships resolved to plain lists by the caller when needed.
        'resolution_actions': [],
        'status_history': [],
    }


def build_resolution_action_view(ctx, action):
    """Plain-dict view of an IssueResolutionAction row."""
    return {
        'action_type': action.action_type,
        'action_description': action.action_description,
        'performed_by_type': action.performed_by_type,
        'performed_by_public_id': action.performed_by_public_id,
        'related_transaction_id': action.related_transaction_id,
        'amount_changed': action.amount_changed,
        'before_value': action.before_value,
        'after_value': action.after_value,
        'created_at_display': format_timestamp(ctx, action.created_at),
    }


def build_status_history_view(ctx, history):
    """Plain-dict view of an IssueStatusHistory row."""
    return {
        'previous_status': history.previous_status,
        'new_status': history.new_status,
        'changed_at_display': format_timestamp(ctx, history.changed_at),
        'changed_by_type': history.changed_by_type,
        'changed_by_public_id': history.changed_by_public_id,
        'notes': history.notes,
    }


def requester_view(issue, role):
    status = Issue.LEGACY_TO_CANONICAL_STATUS.get(issue.status, issue.status)
    return {
        "ref": make_opaque_ref("issue", issue.id),
        "title": issue.title,
        "description": issue.student_explanation,
        "expected_outcome": issue.student_expected_outcome,
        "status": {Issue.STATUS_OPEN: "Submitted", Issue.STATUS_CLOSED: "Closed"}.get(status, "Under review"),
        "resolution": issue.developer_requester_resolution if role == "teacher" else issue.student_facing_resolution,
        "awaiting_review": role == "teacher" and issue.status == Issue.STATUS_DEV_RESOLVED,
        "closed": status == Issue.STATUS_CLOSED,
    }


def build_proposal_history(issue):
    """Project developer proposals and return reasons for an adjudication or operator view."""
    history = []
    for entry in issue.status_history:
        if entry.developer_proposal:
            history.append({"proposal": entry.developer_proposal})
        elif entry.previous_status == Issue.STATUS_DEV_RESOLVED and entry.new_status == Issue.STATUS_ESCALATED_TO_DEV:
            history.append({"return_reason": entry.notes})
    return history


def build_teacher_support_report_views(ctx, issues):
    """The teacher's own tickets, with captured class context (never refreshed)."""
    return [{
        'report': {
            **requester_view(issue, 'teacher'),
            'submitted_at_display': format_timestamp(ctx, issue.submitted_at),
            'report_type': issue.issue_type,
        },
        'class_label': issue.class_label,
        'scope_class_id': issue.class_public_id,
        'issue_category': issue.category.name if issue.category else 'Unknown',
        'clean_description': issue.student_explanation or '',
    } for issue in issues]


def build_announcement_rows(ctx, announcements):
    """Attach display times and the expired flag to each announcement for the teacher's list.

    ``expires_on`` is the class-local last day the caller already resolved from
    the stored exclusive end (a date, so no timezone is left to apply).
    """
    for announcement in announcements:
        # Evaluated here, not in the template: it asks the resolver for the class's now.
        announcement.has_expired = announcement.is_expired()
        announcement.created_at_display = format_timestamp(ctx, announcement.created_at)
        expires_on = getattr(announcement, "expires_on", None)
        announcement.expires_on_display = (
            expires_on.strftime("%b %d, %Y") if announcement.expires_at and expires_on else None
        )
    return announcements


def build_issue_submitted_displays(ctx, issues) -> dict[int, str]:
    """Each issue's submission time as display text, keyed by issue id."""
    return {issue.id: format_timestamp(ctx, issue.submitted_at) for issue in issues}


def build_announcement_expiry_displays(class_id: str, announcements) -> dict[int, str]:
    """'Jan 05, 2030': the last class day each expiring announcement shows, keyed by id.

    ``expires_at`` is stored as that day's exclusive end.
    """
    return {
        a.id: obligations_service.last_class_day_before(class_id, a.expires_at).strftime("%b %d, %Y")
        for a in announcements
        if a.expires_at
    }


_ISSUE_TIME_FIELDS = ("submitted_at", "escalated_at", "sysadmin_reviewed_at", "sysadmin_resolved_at")


def build_issue_view(issue_view: dict, temporal_context=None) -> dict:
    """Add ``<field>_display`` for each ticket time, plus ``in_review_since_display``."""
    view = dict(issue_view)
    for field in _ISSUE_TIME_FIELDS:
        view[f"{field}_display"] = format_timestamp(temporal_context, issue_view.get(field))
    view["in_review_since_display"] = format_timestamp(
        temporal_context,
        issue_view.get("sysadmin_reviewed_at") or issue_view.get("escalated_at"),
    )
    return view


def build_teacher_report_rows(reports, temporal_context=None) -> list[SimpleNamespace]:
    """Teacher-ticket rows with ``submitted_at_display``."""
    return [
        SimpleNamespace(**vars(report), submitted_at_display=format_timestamp(temporal_context, report.submitted_at))
        for report in reports
    ]


def _with_timestamp_display(entries, temporal_context):
    # Correlation-pack entries freeze their timestamps as ISO strings (app/services/tlcp.py).
    return [
        {**entry, "timestamp_display": format_timestamp(temporal_context, entry.get("timestamp"))}
        for entry in entries or []
    ]


def build_correlation_pack_view(pack_view: dict | None, temporal_context=None) -> dict | None:
    """Correlation pack with ``timestamp_display`` on each request trace and error ref.

    The stored artifacts are not modified (INV-ARC-015 §X.1): new lists are built.
    """
    if not pack_view:
        return None
    return {
        **pack_view,
        "request_trace_json": _with_timestamp_display(pack_view.get("request_trace_json"), temporal_context),
        "error_refs_json": _with_timestamp_display(pack_view.get("error_refs_json"), temporal_context),
    }


def build_history_rows(history, temporal_context=None) -> list[dict]:
    """Status-history rows with ``changed_at_display``."""
    return [
        {**entry, "changed_at_display": format_timestamp(temporal_context, entry.get("changed_at"))}
        for entry in history
    ]
