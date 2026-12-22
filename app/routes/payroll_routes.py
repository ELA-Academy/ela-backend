from flask import Blueprint, request, jsonify, send_from_directory, current_app
from flask_jwt_extended import jwt_required, get_jwt_identity
from werkzeug.utils import secure_filename
from datetime import datetime, date, timedelta
import json
import os
import re
import uuid

from app.models import db
from app.models.staff_model import Staff
from app.models.department_model import Department
from app.models.super_admin_model import SuperAdmin
from app.models.activity_log_model import log_activity
from app.models.payroll_models import (
    TimeTrackingSettings,
    StaffTimeTrackingAssignment,
    TimeEntry,
    PayrollRun,
    PayrollPaymentItem,
    HRDocument,
    StaffDocumentAssignment,
    PayrollAdminAccess,
    PerformanceGoal,
    PerformanceReview,
)
from app.utils.ms_graph_email import send_email_via_graph_background

payroll_bp = Blueprint('payroll', __name__)

ALL_PAYROLL_FEATURES = [
    {'key': 'pay', 'label': 'Run Payroll & Pay History', 'category': 'Monetary (Accounting)'},
    {'key': 'money', 'label': 'Money & Bank Accounts', 'category': 'Monetary (Accounting)'},
    {'key': 'taxes', 'label': 'Taxes & Compliance', 'category': 'Monetary (Accounting)'},
    {'key': 'payment_enumeration', 'label': 'Payment Enumeration', 'category': 'Monetary (Accounting)'},
    {'key': 'people', 'label': 'People & Staff Info', 'category': 'HR & Operations'},
    {'key': 'time_attendance', 'label': 'Time & Attendance', 'category': 'HR & Operations'},
    {'key': 'documents', 'label': 'Documents & E-Signatures', 'category': 'HR & Operations'},
    {'key': 'performance', 'label': 'Performance Reviews', 'category': 'HR & Operations'},
    {'key': 'cumulative_pay', 'label': 'Cumulative Pay Tracking', 'category': 'HR & Reports'},
    {'key': 'reports', 'label': 'Payroll Reports', 'category': 'HR & Reports'},
]

ALL_FEATURE_KEYS = [f['key'] for f in ALL_PAYROLL_FEATURES]

DEFAULT_BLOCKED_BY_ROLE = {
    'accounting_admin': ['documents', 'performance'],
    'hr_admin': ['pay', 'money', 'taxes'],
    'custom': [],
}

LEGACY_MOCK_DOC_TITLES = {
    'Taxpayer Identification (Form W-9)',
    'Alternate Authorized Payment Form',
    '2026 Pay Schedule',
    '2026 Pay Schedule International',
    'ELA Academy Employee Handbook',
    'ELA Academy Student Handbook',
}


def _clear_legacy_mock_documents():
    """Remove previously seeded mock documents that have no uploaded PDF and no signed records."""
    try:
        mock_docs = HRDocument.query.filter(
            HRDocument.title.in_(LEGACY_MOCK_DOC_TITLES),
            HRDocument.file_path.is_(None),
        ).all()
        removed = 0
        for doc in mock_docs:
            has_signed = any(
                a.signed_at is not None or a.status in ('Signed', 'Submitted', 'Acknowledged')
                for a in (doc.assignments or [])
            )
            if not has_signed:
                db.session.delete(doc)
                removed += 1
        if removed:
            db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"[Payroll] Mock doc cleanup skipped: {e}")


def _get_super_admin_actor():
    email = get_jwt_identity()
    return SuperAdmin.query.filter_by(email=email).first()


def _get_payroll_access_info():
    email = get_jwt_identity()
    admin = SuperAdmin.query.filter_by(email=email).first()
    if admin:
        return admin, {
            'has_access': True,
            'is_superadmin': True,
            'access_role': 'superadmin',
            'blocked_features': [],
            'allowed_features': list(ALL_FEATURE_KEYS),
        }

    staff = Staff.query.filter_by(email=email).first()
    if staff and getattr(staff, 'is_active', True):
        access = PayrollAdminAccess.query.filter_by(staff_id=staff.id, is_active=True).first()
        if access:
            blocked = access.to_dict().get('blocked_features', [])
            return staff, {
                'has_access': True,
                'is_superadmin': False,
                'access_role': access.access_role,
                'blocked_features': blocked,
                'allowed_features': [k for k in ALL_FEATURE_KEYS if k not in blocked],
            }
    return None, {
        'has_access': False,
        'is_superadmin': False,
        'access_role': None,
        'blocked_features': list(ALL_FEATURE_KEYS),
        'allowed_features': [],
    }


def _get_admin_actor(feature=None):
    actor, info = _get_payroll_access_info()
    if not actor or not info.get('has_access'):
        return None
    if feature and not info.get('is_superadmin') and feature in info.get('blocked_features', []):
        return None
    return actor


def _get_staff_notification_emails(staff):
    if not staff:
        return []
    candidates = [staff.work_email, staff.personal_email, staff.email]
    seen = set()
    result = []
    for addr in candidates:
        clean = (addr or '').strip()
        if clean and '@' in clean and clean.lower() not in seen:
            seen.add(clean.lower())
            result.append(clean)
    return result


def _send_document_notification_email(staff, doc, assignment_id, is_reminder=False):
    recipients = _get_staff_notification_emails(staff)
    if not recipients:
        return False
    frontend_url = os.getenv('FRONTEND_URL', current_app.config.get('FRONTEND_URL', 'https://staging-app.elaaschool.org')).rstrip('/')
    doc_link = f"{frontend_url}/time-tracking/documents/{assignment_id}"
    subject = (
        f"Reminder: Please Review & Sign \"{doc.title}\""
        if is_reminder
        else f"Action Required: New Document \"{doc.title}\""
    )
    intro = (
        f"This is a friendly reminder from HR to review and sign <strong>{doc.title}</strong>."
        if is_reminder
        else f"A new document <strong>{doc.title}</strong> has been added to your ELA Academy account and requires your review and signature."
    )
    html = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:0;background:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#1e293b;">
  <table width="100%" cellpadding="0" cellspacing="0" style="padding:32px 16px;">
    <tr>
      <td align="center">
        <table width="100%" cellpadding="0" cellspacing="0" style="max-width:580px;background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;">
          <tr>
            <td style="background:#2563eb;padding:24px 32px;color:#ffffff;">
              <div style="font-size:12px;text-transform:uppercase;letter-spacing:0.08em;opacity:0.85;">ELA Academy HR &amp; Payroll</div>
              <h1 style="margin:6px 0 0 0;font-size:20px;font-weight:700;">{doc.title}</h1>
            </td>
          </tr>
          <tr>
            <td style="padding:28px 32px;">
              <p style="margin:0 0 14px 0;font-size:15px;">Hello {staff.name},</p>
              <p style="margin:0 0 22px 0;font-size:14px;line-height:1.6;color:#475569;">{intro}</p>
              <div style="margin:24px 0;">
                <a href="{doc_link}" style="display:inline-block;background:#2563eb;color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;padding:12px 24px;border-radius:8px;">
                  Review &amp; Sign Document
                </a>
              </div>
              <p style="margin:0;font-size:12px;color:#64748b;">
                Or open this link in your browser:<br/>
                <a href="{doc_link}" style="color:#2563eb;">{doc_link}</a>
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""
    try:
        send_email_via_graph_background(subject, recipients, html, sender_email='hr@ela-academy.org')
        return True
    except Exception as e:
        print(f"[Payroll Document Email Error] {e}")
        return False


def _get_current_user():
    email = get_jwt_identity()
    staff = Staff.query.filter_by(email=email).first()
    if staff:
        return staff, 'staff'
    admin = SuperAdmin.query.filter_by(email=email).first()
    if admin:
        # Auto-provision a Staff profile for SuperAdmin so they can log hours,
        # set timezone, sign documents, and use /time-tracking identically to staff.
        staff = Staff(
            name=getattr(admin, 'name', None) or email.split('@')[0],
            email=admin.email,
            work_email=admin.email,
            personal_email=admin.email,
            role='staff',
            job_title='Administrator',
            worker_type='Employee',
            worker_status='Active',
            is_active=True,
        )
        staff.set_password(uuid.uuid4().hex)
        db.session.add(staff)
        db.session.commit()
        return staff, 'staff'
    return None, None


def _get_or_create_settings():
    settings = TimeTrackingSettings.query.first()
    if not settings:
        settings = TimeTrackingSettings(
            workweek_start='Sunday',
            allowed_days=json.dumps(['Mon', 'Tue', 'Wed', 'Thu', 'Fri']),
            require_whole_hours=False,
            overtime_weekly_threshold=40.0,
            non_us_tracking_enabled=True,
            next_invoice_number=72,
            bank_account_label='Cooper Galvis Checking •••• 4821',
        )
        db.session.add(settings)
        db.session.commit()
    return settings


def _seed_default_documents_if_empty():
    # Mock documents removed per ELA HR requirements. Clear legacy unuploaded mock rows if present.
    _clear_legacy_mock_documents()


def _parse_hhmm_to_minutes(hhmm):
    parts = hhmm.strip().split(':')
    if len(parts) != 2:
        raise ValueError("Time must be in HH:MM format")
    h, m = int(parts[0]), int(parts[1])
    if h < 0 or h > 23 or m < 0 or m > 59:
        raise ValueError("Invalid time value")
    return h * 60 + m


def _compute_duration_minutes(start_time, end_time):
    s = _parse_hhmm_to_minutes(start_time)
    e = _parse_hhmm_to_minutes(end_time)
    if e <= s:
        raise ValueError("End time must be after start time")
    return e - s


def _parse_date(date_str):
    if not date_str:
        return None
    return datetime.strptime(date_str[:10], '%Y-%m-%d').date()


def _get_or_create_assignment(staff_id):
    assign = StaffTimeTrackingAssignment.query.filter_by(staff_id=staff_id).first()
    if not assign:
        assign = StaffTimeTrackingAssignment(staff_id=staff_id, is_assigned=True)
        db.session.add(assign)
        db.session.commit()
    return assign


def _create_staff_notification(staff_id, title, message):
    try:
        from app.models.notification_model import Notification
        notif = Notification(
            recipient_staff_id=staff_id,
            title=title,
            message=message,
            is_read=False,
        )
        db.session.add(notif)
    except Exception:
        pass


# ==============================================================================
# 1. EMPLOYEE / CONTRACTOR PORTAL (/api/payroll/my/*)
# ==============================================================================

@payroll_bp.route('/my/time-entries', methods=['GET'])
@jwt_required()
def get_my_time_entries():
    user, role = _get_current_user()
    if not user:
        return jsonify({'error': 'Unauthorized'}), 401

    settings = _get_or_create_settings()
    week_start_str = request.args.get('week_start')
    today = date.today()
    if week_start_str:
        week_start = _parse_date(week_start_str)
    else:
        # Sunday-start current week
        days_since_sunday = (today.weekday() + 1) % 7
        week_start = today - timedelta(days=days_since_sunday)
    week_end = week_start + timedelta(days=6)

    assign = _get_or_create_assignment(user.id)
    entries = TimeEntry.query.filter(
        TimeEntry.staff_id == user.id,
        TimeEntry.work_date >= week_start,
        TimeEntry.work_date <= week_end,
    ).order_by(TimeEntry.work_date.asc(), TimeEntry.start_time.asc()).all()

    is_locked = any(e.status in ('synced', 'paid') for e in entries)

    # Build last 12 weeks summary for the week selector dropdown
    days_since_sunday = (today.weekday() + 1) % 7
    current_sunday = today - timedelta(days=days_since_sunday)
    weeks_summary = []
    all_recent = TimeEntry.query.filter(
        TimeEntry.staff_id == user.id,
        TimeEntry.work_date >= current_sunday - timedelta(weeks=15),
    ).all()
    for i in range(12):
        ws = current_sunday - timedelta(weeks=i)
        we = ws + timedelta(days=6)
        w_entries = [e for e in all_recent if ws <= e.work_date <= we]
        total_mins = sum(e.duration_minutes for e in w_entries)
        locked = any(e.status in ('synced', 'paid') for e in w_entries)
        paid = any(e.status == 'paid' for e in w_entries)
        weeks_summary.append({
            'week_start': ws.isoformat(),
            'week_end': we.isoformat(),
            'is_current': i == 0,
            'total_minutes': total_mins,
            'is_locked': locked,
            'is_paid': paid,
        })

    return jsonify({
        'week_start': week_start.isoformat(),
        'week_end': week_end.isoformat(),
        'entries': [e.to_dict() for e in entries],
        'is_locked': is_locked,
        'timezone': assign.timezone,
        'is_assigned': assign.is_assigned,
        'settings': settings.to_dict(),
        'weeks_summary': weeks_summary,
    }), 200


@payroll_bp.route('/my/time-entries', methods=['POST'])
@jwt_required()
def create_my_time_entry():
    user, role = _get_current_user()
    if not user or role != 'staff':
        return jsonify({'error': 'Staff account required to log hours'}), 403

    settings = _get_or_create_settings()
    assign = _get_or_create_assignment(user.id)
    if not assign.is_assigned:
        return jsonify({'error': 'Time tracking is not enabled for your account. Contact HR/Admin.'}), 403

    data = request.get_json(silent=True) or {}
    try:
        work_date = _parse_date(data.get('work_date'))
        if not work_date:
            return jsonify({'error': 'work_date is required (YYYY-MM-DD)'}), 400
        start_time = data.get('start_time', '').strip()
        end_time = data.get('end_time', '').strip()
        duration_minutes = _compute_duration_minutes(start_time, end_time)
    except ValueError as err:
        return jsonify({'error': str(err)}), 400

    # Check allowed days (Mon-Fri enforcement from transcript)
    day_abbrev = work_date.strftime('%a')  # Mon, Tue, ..., Sun
    allowed_days = settings.to_dict()['allowed_days']
    if allowed_days and day_abbrev not in allowed_days:
        return jsonify({'error': f'Hours cannot be logged on {work_date.strftime("%A")}. Allowed workdays: {", ".join(allowed_days)}.'}), 400

    # Check if week is already synced/paid
    days_since_sunday = (work_date.weekday() + 1) % 7
    ws = work_date - timedelta(days=days_since_sunday)
    we = ws + timedelta(days=6)
    locked_exists = TimeEntry.query.filter(
        TimeEntry.staff_id == user.id,
        TimeEntry.work_date >= ws,
        TimeEntry.work_date <= we,
        TimeEntry.status.in_(['synced', 'paid']),
    ).first()
    if locked_exists:
        return jsonify({'error': 'This timesheet has already been synced/paid and cannot be edited.'}), 409

    # Check overlapping shifts on same day
    new_s = _parse_hhmm_to_minutes(start_time)
    new_e = _parse_hhmm_to_minutes(end_time)
    same_day = TimeEntry.query.filter_by(staff_id=user.id, work_date=work_date).all()
    for existing in same_day:
        ex_s = _parse_hhmm_to_minutes(existing.start_time)
        ex_e = _parse_hhmm_to_minutes(existing.end_time)
        if max(new_s, ex_s) < min(new_e, ex_e):
            return jsonify({'error': f'Shift overlaps with existing entry ({existing.start_time} - {existing.end_time}).'}), 409

    entry = TimeEntry(
        staff_id=user.id,
        work_date=work_date,
        start_time=start_time,
        end_time=end_time,
        duration_minutes=duration_minutes,
        note=(data.get('note') or '').strip(),
        timezone=data.get('timezone') or assign.timezone,
        status='draft',
    )
    db.session.add(entry)
    db.session.commit()
    return jsonify(entry.to_dict()), 201


@payroll_bp.route('/my/time-entries/<int:entry_id>', methods=['PUT'])
@jwt_required()
def update_my_time_entry(entry_id):
    user, role = _get_current_user()
    if not user or role != 'staff':
        return jsonify({'error': 'Unauthorized'}), 403

    entry = TimeEntry.query.filter_by(id=entry_id, staff_id=user.id).first_or_404()
    if entry.status in ('synced', 'paid'):
        return jsonify({'error': 'This timesheet has already been synced/paid and cannot be edited.'}), 409

    data = request.get_json(silent=True) or {}
    start_time = data.get('start_time', entry.start_time)
    end_time = data.get('end_time', entry.end_time)
    try:
        duration_minutes = _compute_duration_minutes(start_time, end_time)
    except ValueError as err:
        return jsonify({'error': str(err)}), 400

    entry.start_time = start_time
    entry.end_time = end_time
    entry.duration_minutes = duration_minutes
    if 'note' in data:
        entry.note = (data.get('note') or '').strip()
    db.session.commit()
    return jsonify(entry.to_dict()), 200


@payroll_bp.route('/my/time-entries/<int:entry_id>', methods=['DELETE'])
@jwt_required()
def delete_my_time_entry(entry_id):
    user, role = _get_current_user()
    if not user or role != 'staff':
        return jsonify({'error': 'Unauthorized'}), 403

    entry = TimeEntry.query.filter_by(id=entry_id, staff_id=user.id).first_or_404()
    if entry.status in ('synced', 'paid'):
        return jsonify({'error': 'This timesheet has already been synced/paid and cannot be deleted.'}), 409

    db.session.delete(entry)
    db.session.commit()
    return jsonify({'message': 'Deleted'}), 200


@payroll_bp.route('/my/timezone', methods=['PUT'])
@jwt_required()
def update_my_timezone():
    user, role = _get_current_user()
    if not user or role != 'staff':
        return jsonify({'error': 'Unauthorized'}), 403
    data = request.get_json(silent=True) or {}
    tz = data.get('timezone')
    if not tz:
        return jsonify({'error': 'timezone is required'}), 400
    assign = _get_or_create_assignment(user.id)
    assign.timezone = tz
    db.session.commit()
    return jsonify(assign.to_dict()), 200


@payroll_bp.route('/my/pay-history', methods=['GET'])
@jwt_required()
def get_my_pay_history():
    user, role = _get_current_user()
    if not user:
        return jsonify({'error': 'Unauthorized'}), 401
    if role != 'staff':
        return jsonify({'payments': []}), 200
    items = PayrollPaymentItem.query.filter_by(staff_id=user.id).order_by(PayrollPaymentItem.paid_at.desc()).all()
    return jsonify({'payments': [i.to_dict() for i in items]}), 200


@payroll_bp.route('/my-access', methods=['GET'])
@jwt_required()
def get_my_payroll_access():
    _, info = _get_payroll_access_info()
    return jsonify(info), 200


@payroll_bp.route('/my/documents', methods=['GET'])
@jwt_required()
def get_my_documents():
    user, role = _get_current_user()
    if not user:
        return jsonify({'error': 'Unauthorized'}), 401
    _clear_legacy_mock_documents()
    if role != 'staff':
        return jsonify({'documents': []}), 200
    assignments = StaffDocumentAssignment.query.filter_by(staff_id=user.id).order_by(StaffDocumentAssignment.assigned_at.desc()).all()
    return jsonify({'documents': [a.to_dict() for a in assignments]}), 200


@payroll_bp.route('/my/documents/<string:assignment_id>', methods=['GET'])
@jwt_required()
def get_my_document_detail(assignment_id):
    user, role = _get_current_user()
    if not user or role != 'staff':
        return jsonify({'error': 'Unauthorized'}), 403
    assignment = StaffDocumentAssignment.get_by_id_or_public_id(assignment_id)
    if not assignment or assignment.staff_id != user.id:
        return jsonify({'error': 'Document not found'}), 404
    if not assignment.viewed_at:
        assignment.viewed_at = datetime.utcnow()
        db.session.commit()
    return jsonify(assignment.to_dict()), 200


@payroll_bp.route('/my/documents/<string:assignment_id>/sign', methods=['POST'])
@jwt_required()
def sign_my_document(assignment_id):
    user, role = _get_current_user()
    if not user or role != 'staff':
        return jsonify({'error': 'Unauthorized'}), 403
    assignment = StaffDocumentAssignment.get_by_id_or_public_id(assignment_id)
    if not assignment or assignment.staff_id != user.id:
        return jsonify({'error': 'Document not found'}), 404
    # IMMUTABLE ONCE SIGNED: neither staff nor admin can edit a signed document
    if assignment.signed_at is not None or assignment.status in ('Signed', 'Submitted', 'Acknowledged'):
        return jsonify({'error': 'This document has already been signed and cannot be edited.'}), 403

    data = request.get_json(silent=True) or {}
    assignment.signature_name = (data.get('signature_name') or user.name).strip()
    if 'filled_data' in data:
        assignment.filled_data = json.dumps(data['filled_data'])
    assignment.signed_at = datetime.utcnow()
    assignment.status = 'Signed'
    db.session.commit()
    return jsonify(assignment.to_dict()), 200


@payroll_bp.route('/my/performance', methods=['GET'])
@jwt_required()
def get_my_performance():
    user, role = _get_current_user()
    if not user:
        return jsonify({'error': 'Unauthorized'}), 401
    if role != 'staff':
        return jsonify({'goals': [], 'reviews': []}), 200
    goals = PerformanceGoal.query.filter_by(staff_id=user.id).order_by(PerformanceGoal.created_at.desc()).all()
    reviews = PerformanceReview.query.filter_by(staff_id=user.id).order_by(PerformanceReview.created_at.desc()).all()
    return jsonify({
        'goals': [g.to_dict() for g in goals],
        'reviews': [r.to_dict() for r in reviews],
    }), 200


@payroll_bp.route('/my/performance/reviews/<int:review_id>/submit', methods=['POST'])
@jwt_required()
def submit_my_review(review_id):
    user, role = _get_current_user()
    if not user or role != 'staff':
        return jsonify({'error': 'Unauthorized'}), 403
    review = PerformanceReview.query.filter_by(id=review_id, staff_id=user.id).first_or_404()
    data = request.get_json(silent=True) or {}
    review.responses_json = json.dumps(data.get('responses', {}))
    if data.get('rating') is not None:
        review.rating = int(data['rating'])
    review.status = 'Completed'
    review.submitted_at = datetime.utcnow()
    db.session.commit()
    return jsonify(review.to_dict()), 200


# ==============================================================================
# 2. ADMIN TIME TRACKING & SETTINGS (/api/payroll/admin/settings, timesheets)
# ==============================================================================

@payroll_bp.route('/admin/settings', methods=['GET'])
@jwt_required()
def get_admin_settings():
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    settings = _get_or_create_settings()
    return jsonify(settings.to_dict()), 200


@payroll_bp.route('/admin/settings', methods=['PUT'])
@jwt_required()
def update_admin_settings():
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    settings = _get_or_create_settings()
    data = request.get_json(silent=True) or {}
    if 'workweek_start' in data:
        settings.workweek_start = data['workweek_start']
    if 'allowed_days' in data:
        settings.allowed_days = json.dumps(data['allowed_days'])
    if 'require_whole_hours' in data:
        settings.require_whole_hours = bool(data['require_whole_hours'])
    if 'overtime_weekly_threshold' in data:
        settings.overtime_weekly_threshold = float(data['overtime_weekly_threshold'])
    if 'overtime_daily_double' in data:
        settings.overtime_daily_double = float(data['overtime_daily_double']) if data['overtime_daily_double'] is not None else None
    if 'geolocation_enabled' in data:
        settings.geolocation_enabled = bool(data['geolocation_enabled'])
    if 'kiosk_enabled' in data:
        settings.kiosk_enabled = bool(data['kiosk_enabled'])
    if 'non_us_tracking_enabled' in data:
        settings.non_us_tracking_enabled = bool(data['non_us_tracking_enabled'])
    if 'next_invoice_number' in data:
        settings.next_invoice_number = int(data['next_invoice_number'])
    db.session.commit()
    return jsonify(settings.to_dict()), 200


@payroll_bp.route('/admin/time-assignments', methods=['GET'])
@jwt_required()
def get_time_assignments():
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    all_staff = Staff.query.order_by(Staff.name.asc()).all()
    assignments = {a.staff_id: a for a in StaffTimeTrackingAssignment.query.all()}
    result = []
    for s in all_staff:
        a = assignments.get(s.id)
        addr = {}
        try:
            addr = json.loads(s.address) if s.address else {}
        except Exception:
            addr = {}
        result.append({
            'staff_id': s.id,
            'name': s.name,
            'state': addr.get('state') or '-',
            'country': s.country or 'United States of America',
            'employment_type': s.worker_type or 'Contractor',
            'worker_status': s.worker_status or 'Active',
            'is_assigned': a.is_assigned if a else True,
            'overtime_policy': a.overtime_policy if a else 'Default',
            'break_policy': a.break_policy if a else '-',
            'timezone': a.timezone if a else 'Eastern Time (US & Canada) (EDT, GMT-4)',
        })
    return jsonify({'assignments': result}), 200


@payroll_bp.route('/admin/time-assignments', methods=['PUT'])
@jwt_required()
def update_time_assignment():
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    items = data.get('assignments')
    if items is None and 'staff_id' in data:
        items = [data]
    for item in (items or []):
        sid = item.get('staff_id')
        if not sid:
            continue
        assign = _get_or_create_assignment(sid)
        if 'is_assigned' in item:
            assign.is_assigned = bool(item['is_assigned'])
        if 'overtime_policy' in item:
            assign.overtime_policy = item['overtime_policy']
        if 'break_policy' in item:
            assign.break_policy = item['break_policy']
    db.session.commit()
    return jsonify({'message': 'Time tracking assignments updated'}), 200


@payroll_bp.route('/admin/timesheets', methods=['GET'])
@jwt_required()
def get_admin_timesheets():
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401

    settings = _get_or_create_settings()
    start_str = request.args.get('start_date')
    end_str = request.args.get('end_date')
    today = date.today()
    start_date = _parse_date(start_str) if start_str else (today - timedelta(days=13))
    end_date = _parse_date(end_str) if end_str else today

    all_staff = Staff.query.order_by(Staff.name.asc()).all()
    entries = TimeEntry.query.filter(
        TimeEntry.work_date >= start_date,
        TimeEntry.work_date <= end_date,
    ).order_by(TimeEntry.work_date.asc(), TimeEntry.start_time.asc()).all()

    entries_by_staff = {}
    for e in entries:
        entries_by_staff.setdefault(e.staff_id, []).append(e)

    assignments = {a.staff_id: a for a in StaffTimeTrackingAssignment.query.all()}
    timesheets = []
    active_count = 0
    for s in all_staff:
        a = assignments.get(s.id)
        is_assigned = a.is_assigned if a else True
        if is_assigned and (s.worker_status or 'Active') == 'Active':
            active_count += 1
        s_entries = entries_by_staff.get(s.id, [])
        total_mins = sum(e.duration_minutes for e in s_entries)
        synced_count = sum(1 for e in s_entries if e.status == 'synced')
        paid_count = sum(1 for e in s_entries if e.status == 'paid')
        draft_count = sum(1 for e in s_entries if e.status == 'draft')

        is_us = 'united states' in (s.country or 'United States of America').lower() or (s.country or '').upper() in ('US', 'USA')
        timesheets.append({
            'staff_id': s.id,
            'name': s.name,
            'email': s.email,
            'department': s.departments[0].name if s.departments else 'Teacher Department',
            'worker_type': s.worker_type or 'Contractor',
            'worker_status': s.worker_status or 'Active',
            'is_us': is_us,
            'country': s.country or 'United States of America',
            'hourly_rate': s.hourly_rate or 25.0,
            'timezone': a.timezone if a else 'Eastern Time (US & Canada) (EDT, GMT-4)',
            'total_minutes': total_mins,
            'total_hours': round(total_mins / 60.0, 2),
            'shift_count': len(s_entries),
            'draft_count': draft_count,
            'synced_count': synced_count,
            'paid_count': paid_count,
            # Full shift details visible to admin (fixing Gusto's privacy restriction!)
            'shifts': [e.to_dict() for e in s_entries],
        })

    return jsonify({
        'start_date': start_date.isoformat(),
        'end_date': end_date.isoformat(),
        'active_on_time_tracking': active_count,
        'last_synced_at': settings.last_synced_at.isoformat() if settings.last_synced_at else None,
        'last_synced_start': settings.last_synced_start.isoformat() if settings.last_synced_start else None,
        'last_synced_end': settings.last_synced_end.isoformat() if settings.last_synced_end else None,
        'timesheets': timesheets,
    }), 200


@payroll_bp.route('/admin/timesheets/<int:staff_id>', methods=['GET'])
@jwt_required()
def get_admin_staff_timesheet(staff_id):
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    staff = Staff.query.get_or_404(staff_id)
    start_str = request.args.get('start_date')
    end_str = request.args.get('end_date')
    today = date.today()
    start_date = _parse_date(start_str) if start_str else (today - timedelta(days=13))
    end_date = _parse_date(end_str) if end_str else today

    entries = TimeEntry.query.filter(
        TimeEntry.staff_id == staff.id,
        TimeEntry.work_date >= start_date,
        TimeEntry.work_date <= end_date,
    ).order_by(TimeEntry.work_date.asc(), TimeEntry.start_time.asc()).all()

    assign = _get_or_create_assignment(staff.id)
    return jsonify({
        'staff': staff.to_dict(),
        'timezone': assign.timezone,
        'start_date': start_date.isoformat(),
        'end_date': end_date.isoformat(),
        'total_minutes': sum(e.duration_minutes for e in entries),
        'shifts': [e.to_dict() for e in entries],
    }), 200


@payroll_bp.route('/admin/timesheets/<int:staff_id>/shifts', methods=['POST'])
@jwt_required()
def admin_add_shift(staff_id):
    actor = _get_admin_actor()
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 401
    staff = Staff.query.get_or_404(staff_id)
    data = request.get_json(silent=True) or {}
    try:
        work_date = _parse_date(data.get('work_date'))
        start_time = data.get('start_time', '').strip()
        end_time = data.get('end_time', '').strip()
        duration_minutes = _compute_duration_minutes(start_time, end_time)
    except ValueError as err:
        return jsonify({'error': str(err)}), 400

    assign = _get_or_create_assignment(staff.id)
    entry = TimeEntry(
        staff_id=staff.id,
        work_date=work_date,
        start_time=start_time,
        end_time=end_time,
        duration_minutes=duration_minutes,
        note=(data.get('note') or '').strip(),
        timezone=assign.timezone,
        status=data.get('status', 'draft'),
        admin_override_note=(data.get('admin_override_note') or f"Added by {actor.name}").strip(),
        updated_by_admin=True,
    )
    db.session.add(entry)
    db.session.commit()
    return jsonify(entry.to_dict()), 201


@payroll_bp.route('/admin/timesheets/shifts/<int:shift_id>', methods=['PUT'])
@jwt_required()
def admin_update_shift(shift_id):
    actor = _get_admin_actor()
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 401
    entry = TimeEntry.query.get_or_404(shift_id)
    data = request.get_json(silent=True) or {}
    start_time = data.get('start_time', entry.start_time)
    end_time = data.get('end_time', entry.end_time)
    try:
        duration_minutes = _compute_duration_minutes(start_time, end_time)
    except ValueError as err:
        return jsonify({'error': str(err)}), 400

    entry.start_time = start_time
    entry.end_time = end_time
    entry.duration_minutes = duration_minutes
    if 'note' in data:
        entry.note = data['note']
    if 'admin_override_note' in data:
        entry.admin_override_note = data['admin_override_note']
    else:
        entry.admin_override_note = f"Adjusted by {actor.name}"
    entry.updated_by_admin = True
    db.session.commit()
    return jsonify(entry.to_dict()), 200


@payroll_bp.route('/admin/timesheets/shifts/<int:shift_id>', methods=['DELETE'])
@jwt_required()
def admin_delete_shift(shift_id):
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    entry = TimeEntry.query.get_or_404(shift_id)
    db.session.delete(entry)
    db.session.commit()
    return jsonify({'message': 'Shift deleted'}), 200


@payroll_bp.route('/admin/timesheets/sync', methods=['POST'])
@jwt_required()
def admin_sync_timesheets():
    actor = _get_admin_actor()
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    start_date = _parse_date(data.get('start_date'))
    end_date = _parse_date(data.get('end_date'))
    if not start_date or not end_date:
        return jsonify({'error': 'start_date and end_date are required'}), 400

    query = TimeEntry.query.filter(
        TimeEntry.work_date >= start_date,
        TimeEntry.work_date <= end_date,
        TimeEntry.status == 'draft',
    )
    if data.get('staff_ids'):
        query = query.filter(TimeEntry.staff_id.in_(data['staff_ids']))

    entries = query.all()
    for e in entries:
        e.status = 'synced'
        e.pay_period_start = start_date
        e.pay_period_end = end_date

    settings = _get_or_create_settings()
    settings.last_synced_at = datetime.utcnow()
    settings.last_synced_start = start_date
    settings.last_synced_end = end_date
    db.session.commit()
    log_activity(actor, f"Synced {len(entries)} time entries for {start_date} to {end_date}")
    return jsonify({
        'synced_count': len(entries),
        'last_synced_at': settings.last_synced_at.isoformat(),
        'last_synced_start': settings.last_synced_start.isoformat(),
        'last_synced_end': settings.last_synced_end.isoformat(),
    }), 200


# ==============================================================================
# 3. ADMIN PAYROLL RUNS & HISTORY (/api/payroll/admin/pay/*)
# ==============================================================================

def _format_last_first(full_name):
    parts = [p for p in (full_name or '').strip().split() if p]
    if len(parts) <= 1:
        return full_name or ''
    return f"{parts[-1]}, {' '.join(parts[:-1])}"


def _payroll_invoices_dir():
    base = os.path.join(current_app.root_path, 'static', 'documents', 'payroll_invoices')
    os.makedirs(base, exist_ok=True)
    return base


@payroll_bp.route('/admin/pay/invoices/upload', methods=['POST'])
@jwt_required()
def upload_contractor_invoice_file():
    actor = _get_admin_actor('pay')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403
    if 'file' not in request.files:
        return jsonify({'error': 'No invoice file provided'}), 400
    f = request.files['file']
    if not f or not f.filename:
        return jsonify({'error': 'Empty filename'}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in ('.pdf', '.png', '.jpg', '.jpeg', '.webp'):
        return jsonify({'error': 'Supported invoice formats: PDF, PNG, JPG, WEBP'}), 400
    f.seek(0, os.SEEK_END)
    size = f.tell()
    f.seek(0)
    if size > 10 * 1024 * 1024:
        return jsonify({'error': 'Invoice file must be under 10MB'}), 400
    stored_name = f"{uuid.uuid4().hex}_{secure_filename(f.filename)}"
    f.save(os.path.join(_payroll_invoices_dir(), stored_name))
    return jsonify({
        'file_name': f.filename,
        'file_path': stored_name,
        'size_bytes': size,
    }), 201


@payroll_bp.route('/pay/invoices/<path:filename>', methods=['GET'])
def serve_contractor_invoice_file(filename):
    from flask_jwt_extended import verify_jwt_in_request, decode_token
    auth_ok = False
    try:
        verify_jwt_in_request(optional=True)
        if get_jwt_identity():
            auth_ok = True
    except Exception:
        pass
    if not auth_ok:
        tok = request.args.get('token')
        if tok:
            try:
                decode_token(tok)
                auth_ok = True
            except Exception:
                pass
    if not auth_ok:
        return jsonify({'error': 'Unauthorized'}), 401
    safe_name = os.path.basename(filename)
    return send_from_directory(_payroll_invoices_dir(), safe_name)


@payroll_bp.route('/admin/pay/stripe-balance', methods=['GET'])
@jwt_required()
def get_stripe_payroll_balance():
    if not _get_admin_actor('pay'):
        return jsonify({'error': 'Unauthorized'}), 403
    api_key = current_app.config.get('STRIPE_SECRET_KEY') or os.getenv('STRIPE_SECRET_KEY')
    if not api_key:
        return jsonify({'configured': False, 'is_test_mode': False, 'available_usd': 0.0, 'pending_usd': 0.0}), 200
    try:
        import stripe as _stripe
        _stripe.api_key = api_key
        bal = _stripe.Balance.retrieve()
        avail_cents = sum(int(x.get('amount', 0)) for x in (bal.get('available') or []) if x.get('currency') == 'usd')
        pend_cents = sum(int(x.get('amount', 0)) for x in (bal.get('pending') or []) if x.get('currency') == 'usd')
        return jsonify({
            'configured': True,
            'is_test_mode': str(api_key).startswith('sk_test_'),
            'available_usd': round(avail_cents / 100.0, 2),
            'pending_usd': round(pend_cents / 100.0, 2),
        }), 200
    except Exception as e:
        return jsonify({
            'configured': True,
            'is_test_mode': str(api_key).startswith('sk_test_'),
            'available_usd': 0.0,
            'pending_usd': 0.0,
            'error': str(e),
        }), 200


@payroll_bp.route('/admin/pay/test-topup', methods=['POST'])
@jwt_required()
def topup_test_payroll_balance():
    """Adds instant USD available balance in Stripe test mode (`sk_test_`) so direct payouts can be verified end-to-end."""
    actor = _get_admin_actor('pay')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403
    api_key = current_app.config.get('STRIPE_SECRET_KEY') or os.getenv('STRIPE_SECRET_KEY')
    if not api_key or not str(api_key).startswith('sk_test_'):
        return jsonify({'error': 'Sandbox balance top-up is only available in Stripe test mode.'}), 403
    data = request.get_json(silent=True) or {}
    amount_usd = max(50.0, min(float(data.get('amount', 5000.0)), 100000.0))
    try:
        import stripe as _stripe
        _stripe.api_key = api_key
        _stripe.Charge.create(
            amount=int(round(amount_usd * 100)),
            currency='usd',
            source='tok_bypassPending',
            description='ELA Academy Sandbox Payroll Balance Funding',
        )
        bal = _stripe.Balance.retrieve()
        avail_cents = sum(int(x.get('amount', 0)) for x in (bal.get('available') or []) if x.get('currency') == 'usd')
        log_activity(actor, f"Funded Stripe test payroll balance (+${amount_usd:.2f})")
        return jsonify({
            'available_usd': round(avail_cents / 100.0, 2),
            'added_usd': round(amount_usd, 2),
        }), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@payroll_bp.route('/admin/staff/<int:staff_id>/bank-account', methods=['PUT'])
@jwt_required()
def admin_update_staff_bank_account(staff_id):
    """Allows Payroll/Accounting Admin to register or update a contractor's direct deposit bank details."""
    actor = _get_admin_actor('pay') or _get_admin_actor('people')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403
    staff = Staff.query.get_or_404(staff_id)
    data = request.get_json(silent=True) or {}

    requested_method = (data.get('payment_method') or staff.payment_method or 'Direct deposit').strip()
    if requested_method == 'Stripe Direct Deposit':
        requested_method = 'Direct deposit'

    holder_name = (data.get('account_holder_name') or data.get('legal_name') or staff.legal_name or staff.name or '').strip()
    if holder_name:
        staff.bank_account_holder_name = holder_name
        if not staff.legal_name:
            staff.legal_name = holder_name
    if data.get('birthday'):
        staff.birthday = str(data['birthday']).strip()
    if data.get('ssn_last4'):
        raw_ssn = ''.join(ch for ch in str(data['ssn_last4']) if ch.isdigit())
        if len(raw_ssn) >= 4:
            staff.ssn_last4 = raw_ssn[-4:]
    if data.get('phone'):
        staff.phone = str(data['phone']).strip()

    try:
        existing_addr = json.loads(staff.address) if staff.address else {}
    except Exception:
        existing_addr = {}
    if isinstance(data.get('address'), dict):
        in_addr = data['address']
        merged_addr = {
            'street': (in_addr.get('street') or existing_addr.get('street') or '').strip(),
            'city': (in_addr.get('city') or existing_addr.get('city') or '').strip(),
            'state': (in_addr.get('state') or existing_addr.get('state') or '').strip(),
            'zip': (in_addr.get('zip') or existing_addr.get('zip') or '').strip(),
            'country': (in_addr.get('country') or existing_addr.get('country') or staff.country or 'United States of America').strip(),
        }
        staff.address = json.dumps(merged_addr)
    else:
        merged_addr = existing_addr

    is_us = 'united states' in (staff.country or 'United States of America').lower() or (staff.country or '').upper() in ('US', 'USA')
    raw_account_number = ''.join(ch for ch in str(data.get('account_number') or '') if ch.isdigit())
    raw_routing = ''.join(ch for ch in str(data.get('bank_routing') or staff.bank_routing or '') if ch.isdigit())

    if requested_method == 'Direct deposit' and is_us and raw_account_number:
        api_key = current_app.config.get('STRIPE_SECRET_KEY') or os.getenv('STRIPE_SECRET_KEY')
        if not api_key:
            return jsonify({'error': 'Direct deposit processor is not configured on the server.'}), 500
        client_ip = request.headers.get('X-Forwarded-For') or request.remote_addr or '127.0.0.1'
        from app.utils.stripe_connect import provision_direct_bank_recipient
        try:
            res = provision_direct_bank_recipient(
                api_key,
                staff_id=staff.id,
                email=staff.email,
                legal_name=holder_name or staff.name,
                routing_number=raw_routing,
                account_number=raw_account_number,
                account_type=data.get('bank_account_type') or staff.bank_account_type or 'Checking',
                bank_name=data.get('bank_name') or staff.bank_name or '',
                dob_str=staff.birthday or '',
                ssn_last4=staff.ssn_last4 or '',
                phone=staff.phone or '',
                address=merged_addr,
                client_ip=client_ip,
                existing_account_id=staff.stripe_connect_account_id,
            )
            staff.stripe_connect_account_id = res['account_id']
            staff.stripe_external_bank_id = res['external_bank_id']
            staff.stripe_connect_onboarded = bool(res['payouts_enabled'])
            staff.bank_name = res['bank_name']
            staff.bank_account_last4 = res['bank_last4']
            staff.bank_routing = res['routing_number']
            staff.bank_account_type = data.get('bank_account_type') or staff.bank_account_type or 'Checking'
            staff.payment_method = 'Direct deposit'
        except ValueError as val_err:
            return jsonify({'error': str(val_err)}), 400
        except Exception as err:
            return jsonify({'error': f"Could not verify bank account: {str(err)}"}), 400
    else:
        if 'bank_name' in data:
            staff.bank_name = data['bank_name']
        if 'bank_account_type' in data:
            staff.bank_account_type = data['bank_account_type']
        if raw_routing:
            staff.bank_routing = raw_routing
        if raw_account_number:
            staff.bank_account_last4 = raw_account_number[-4:]
        staff.payment_method = requested_method

    db.session.commit()
    log_activity(actor, f"Updated payout method for '{staff.name}' ({staff.payment_method})", staff)
    return jsonify(staff.to_dict()), 200


@payroll_bp.route('/admin/pay/preview', methods=['GET'])
@jwt_required()
def preview_payroll_run():
    if not _get_admin_actor('pay'):
        return jsonify({'error': 'Unauthorized'}), 403

    settings = _get_or_create_settings()
    worker_group = request.args.get('worker_group', 'all_contractors')  # 'all_contractors' | 'us_contractor' | 'non_us_contractor' | 'employee' | 'all'
    start_str = request.args.get('start_date')
    end_str = request.args.get('end_date')
    include_drafts = request.args.get('include_drafts', 'true').lower() == 'true'

    statuses = ['synced', 'draft'] if include_drafts else ['synced']
    query = TimeEntry.query.filter(TimeEntry.status.in_(statuses))
    if start_str:
        query = query.filter(TimeEntry.work_date >= _parse_date(start_str))
    if end_str:
        query = query.filter(TimeEntry.work_date <= _parse_date(end_str))

    entries = query.all()
    mins_by_staff = {}
    synced_mins_by_staff = {}
    for e in entries:
        mins_by_staff[e.staff_id] = mins_by_staff.get(e.staff_id, 0) + e.duration_minutes
        if e.status == 'synced':
            synced_mins_by_staff[e.staff_id] = synced_mins_by_staff.get(e.staff_id, 0) + e.duration_minutes

    # CRITICAL: Include ALL staff (even Dismissed if they have unpaid hours), US + Non-US together
    all_staff = Staff.query.all()
    rows = []
    for s in all_staff:
        unpaid_mins = mins_by_staff.get(s.id, 0)
        is_dismissed = (s.worker_status or 'Active').lower() == 'dismissed'
        if is_dismissed and unpaid_mins == 0:
            continue

        is_us = 'united states' in (s.country or 'United States of America').lower() or (s.country or '').upper() in ('US', 'USA')
        w_type = (s.worker_type or 'Contractor').lower()
        if worker_group == 'employee' and w_type != 'employee':
            continue
        elif worker_group in ('all_contractors', 'contractors') and w_type == 'employee':
            continue
        elif worker_group == 'us_contractor' and (w_type == 'employee' or not is_us):
            continue
        elif worker_group == 'non_us_contractor' and (w_type == 'employee' or is_us):
            continue

        hours = round(unpaid_mins / 60.0, 2)
        is_emp = w_type == 'employee'
        if is_emp and hours == 0:
            hours = 80.0
        rate = float(s.hourly_rate if s.hourly_rate is not None else 25.0)
        regular_pay = round(hours * rate, 2)
        emp_taxes = round(regular_pay * 0.13396, 2) if is_emp else 0.0
        comp_taxes = round(regular_pay * 0.0765, 2) if is_emp else 0.0

        raw_method = (s.payment_method or '').strip()
        if raw_method == 'Stripe Direct Deposit':
            raw_method = 'Direct deposit'
        if not raw_method:
            raw_method = 'Direct deposit' if is_us else 'Check'
        # Non-US contractors are paid externally via third-party (Check / Remitly)
        if not is_us and raw_method == 'Direct deposit' and not s.stripe_connect_account_id:
            raw_method = 'Check'

        direct_ready = bool(s.stripe_connect_account_id and (s.stripe_connect_onboarded or s.bank_account_last4))
        first_name = ((s.preferred_name or s.name or '').strip().split() or ['Contractor'])[0]

        rows.append({
            'staff_id': s.id,
            'staff_name': s.name,
            'display_name': _format_last_first(s.name),
            'first_name': first_name,
            'worker_type': s.worker_type or 'Contractor',
            'worker_status': s.worker_status or 'Active',
            'is_dismissed_with_unpaid_hours': is_dismissed and unpaid_mins > 0,
            'is_us': is_us,
            'country': s.country or 'United States of America',
            'payment_method': raw_method,
            'bank_name': s.bank_name or '',
            'bank_account_last4': s.bank_account_last4 or '',
            'stripe_connect_account_id': s.stripe_connect_account_id,
            'stripe_connect_onboarded': bool(s.stripe_connect_onboarded),
            'direct_deposit_ready': direct_ready,
            'receives_tips': bool(s.receives_tips),
            'hourly_rate': rate,
            'hours_worked': hours,
            'synced_hours': round(synced_mins_by_staff.get(s.id, 0) / 60.0, 2),
            'regular_pay': regular_pay,
            'flat_amount': 0.0,
            'employee_taxes': emp_taxes,
            'company_taxes': comp_taxes,
            'bonus': 0.0,
            'reimbursement': 0.0,
            'tips': 0.0,
            'cash_tips': 0.0,
            'memo': '',
            'invoice_number': '',
            'invoices': [],
            'selected': hours > 0 or is_emp,
        })

    rows.sort(key=lambda r: (r['display_name'] or r['staff_name'] or '').lower())

    return jsonify({
        'rows': rows,
        'next_invoice_number': settings.next_invoice_number,
        'paid_from': settings.bank_account_label,
        'last_synced_at': settings.last_synced_at.isoformat() if settings.last_synced_at else None,
        'last_synced_start': settings.last_synced_start.isoformat() if settings.last_synced_start else None,
        'last_synced_end': settings.last_synced_end.isoformat() if settings.last_synced_end else None,
    }), 200


@payroll_bp.route('/admin/pay/run', methods=['POST'])
@jwt_required()
def submit_payroll_run():
    actor = _get_admin_actor('pay')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403

    settings = _get_or_create_settings()
    data = request.get_json(silent=True) or {}
    items_data = data.get('items', [])
    if not items_data:
        return jsonify({'error': 'No payment items provided'}), 400

    pay_period_start = _parse_date(data.get('pay_period_start'))
    pay_period_end = _parse_date(data.get('pay_period_end'))
    pay_date = _parse_date(data.get('pay_date')) or date.today()
    run_type = data.get('run_type', 'all_contractors')
    # Automatically pay connected US Direct Deposit workers upon approval by default
    execute_stripe_payouts = bool(data.get('execute_stripe_payouts', True))

    stripe_mod = None
    if execute_stripe_payouts:
        try:
            import stripe as _stripe
            api_key = current_app.config.get('STRIPE_SECRET_KEY') or os.getenv('STRIPE_SECRET_KEY')
            if api_key:
                _stripe.api_key = api_key
                stripe_mod = _stripe
        except ImportError:
            stripe_mod = None

    # Guard against accidental duplicate payroll runs for the same period & type
    if pay_period_start and pay_period_end and not data.get('allow_duplicate'):
        existing_run = PayrollRun.query.filter_by(
            run_type=run_type,
            pay_period_start=pay_period_start,
            pay_period_end=pay_period_end,
        ).first()
        if existing_run:
            return jsonify({
                'error': f'A payroll run (#{existing_run.id}) already exists for {pay_period_start} to {pay_period_end}.',
                'existing_run_id': existing_run.id,
            }), 409

    run = PayrollRun(
        run_type=run_type,
        pay_period_start=pay_period_start,
        pay_period_end=pay_period_end,
        pay_date=pay_date,
        status='paid',
        total_amount=0.0,
        paid_from=data.get('paid_from') or settings.bank_account_label,
        created_by=getattr(actor, 'name', 'Admin'),
    )
    db.session.add(run)
    db.session.flush()

    total_amount = 0.0
    withdrawal_amount = 0.0
    max_inv = settings.next_invoice_number - 1
    paid_staff_ids = []
    stripe_summary = {
        'transfers_sent': 0,
        'transfers_failed': 0,
        'pending_bank_setup': 0,
        'third_party_recorded': 0,
    }

    for row in items_data:
        sid = row.get('staff_id')
        staff = Staff.query.get(sid)
        if not staff:
            continue
        hours = float(row.get('hours_worked') or 0)
        rate = float(row.get('hourly_rate') if row.get('hourly_rate') is not None else (staff.hourly_rate or 0))
        flat_amount = float(row.get('flat_amount') or 0)
        bonus = float(row.get('bonus') or 0)
        reimbursement = float(row.get('reimbursement') or 0)
        tips = float(row.get('tips') or 0)
        cash_tips = float(row.get('cash_tips') or 0)
        regular_pay = round(hours * rate, 2)
        gross_taxable = round(regular_pay + flat_amount + bonus + tips + cash_tips, 2)
        is_emp = (staff.worker_type or 'Contractor').lower() == 'employee'
        emp_taxes = round(gross_taxable * 0.13396, 2) if is_emp else 0.0
        comp_taxes = round(gross_taxable * 0.0765, 2) if is_emp else 0.0
        net_pay = round(gross_taxable - emp_taxes + reimbursement, 2)
        if gross_taxable + reimbursement <= 0:
            continue

        invoices_list = row.get('invoices') if isinstance(row.get('invoices'), list) else []
        raw_inv = str(row.get('invoice_number') or '').strip()
        if not raw_inv and invoices_list:
            raw_inv = ', '.join(str(inv.get('invoice_number') or '').strip() for inv in invoices_list if str(inv.get('invoice_number') or '').strip())
        inv_str = raw_inv or str(settings.next_invoice_number).zfill(3)
        try:
            first_digits = re.sub(r'\D', '', inv_str.split(',')[0])
            if first_digits:
                inv_int = int(first_digits)
                if inv_int > max_inv:
                    max_inv = inv_int
        except Exception:
            pass

        chosen_method = (row.get('payment_method') or staff.payment_method or 'Direct deposit').strip()
        if chosen_method == 'Stripe Direct Deposit':
            chosen_method = 'Direct deposit'
        is_us = 'united states' in (staff.country or 'United States of America').lower() or (staff.country or '').upper() in ('US', 'USA')
        is_direct_deposit = chosen_method.lower() != 'check'

        item_status = 'paid'
        payout_status = 'recorded'
        payout_error = None
        transfer_id = None

        if is_direct_deposit and net_pay > 0:
            withdrawal_amount += net_pay
            if execute_stripe_payouts and staff.stripe_connect_account_id:
                if not stripe_mod:
                    item_status = 'pending'
                    payout_status = 'failed'
                    payout_error = 'Stripe API key or SDK not configured on server.'
                    stripe_summary['transfers_failed'] += 1
                else:
                    try:
                        amount_cents = int(round(net_pay * 100))
                        transfer = stripe_mod.Transfer.create(
                            amount=amount_cents,
                            currency='usd',
                            destination=staff.stripe_connect_account_id,
                            transfer_group=f"payroll_run_{run.id}",
                            description=f"ELA Academy Payroll Run #{run.id} — {staff.name} (Inv #{inv_str})",
                            metadata={
                                'payroll_run_id': str(run.id),
                                'staff_id': str(staff.id),
                                'invoice_number': inv_str,
                            },
                            idempotency_key=f"payroll_transfer_run_{run.id}_staff_{staff.id}",
                        )
                        transfer_id = transfer.id
                        item_status = 'paid'
                        payout_status = 'paid'
                        stripe_summary['transfers_sent'] += 1
                    except Exception as stripe_err:
                        item_status = 'pending'
                        payout_status = 'failed'
                        payout_error = str(stripe_err)
                        stripe_summary['transfers_failed'] += 1
            elif execute_stripe_payouts and is_us and not staff.stripe_connect_account_id:
                item_status = 'pending'
                payout_status = 'pending_bank'
                payout_error = 'Direct deposit bank account not added yet. Click Retry Payout once bank details are saved.'
                stripe_summary['pending_bank_setup'] += 1
            else:
                stripe_summary['third_party_recorded'] += 1
        else:
            payout_status = 'third_party'
            stripe_summary['third_party_recorded'] += 1

        item = PayrollPaymentItem(
            payroll_run_id=run.id,
            staff_id=staff.id,
            staff_name=staff.name,
            invoice_number=inv_str,
            invoices_json=json.dumps(invoices_list) if invoices_list else None,
            payment_method='Direct deposit' if is_direct_deposit else 'Check',
            worker_type=staff.worker_type or 'Contractor',
            country=staff.country or 'United States of America',
            hourly_rate=rate,
            hours_worked=hours,
            regular_pay=regular_pay,
            flat_amount=flat_amount,
            bonus=bonus,
            reimbursement=reimbursement,
            tips=tips,
            cash_tips=cash_tips,
            employee_taxes=emp_taxes,
            company_taxes=comp_taxes,
            memo=(row.get('memo') or '').strip(),
            net_pay=net_pay,
            status=item_status,
            stripe_transfer_id=transfer_id,
            payout_status=payout_status,
            payout_error=payout_error,
        )
        db.session.add(item)
        total_amount += round(gross_taxable + reimbursement + comp_taxes, 2)
        paid_staff_ids.append(staff.id)

        # Notify worker in-app about their processed payment / stub
        period_lbl = f"{pay_period_start} – {pay_period_end}" if (pay_period_start and pay_period_end) else str(pay_date)
        if payout_status == 'paid':
            bank_tail = f" to {staff.bank_name or 'bank'} ••••{staff.bank_account_last4}" if staff.bank_account_last4 else ""
            _create_staff_notification(
                staff.id,
                f"Direct deposit sent: ${net_pay:,.2f}",
                f"Your payment of ${net_pay:,.2f} (Invoice #{inv_str}, {period_lbl}) has been sent{bank_tail}.",
            )
        else:
            _create_staff_notification(
                staff.id,
                f"Payroll processed: ${net_pay:,.2f}",
                f"Your payment stub for ${net_pay:,.2f} (Invoice #{inv_str}, {period_lbl}) is now available in Pay.",
            )

    run.total_amount = round(total_amount, 2)
    if max_inv >= settings.next_invoice_number:
        settings.next_invoice_number = max_inv + 1

    # Lock matching time entries as paid for everyone included in the approved run
    if paid_staff_ids:
        entry_query = TimeEntry.query.filter(
            TimeEntry.staff_id.in_(paid_staff_ids),
            TimeEntry.status.in_(['draft', 'synced']),
        )
        if pay_period_start:
            entry_query = entry_query.filter(TimeEntry.work_date >= pay_period_start)
        if pay_period_end:
            entry_query = entry_query.filter(TimeEntry.work_date <= pay_period_end)
        for e in entry_query.all():
            e.status = 'paid'
            e.payroll_run_id = run.id

    db.session.commit()
    log_activity(
        actor,
        f"Submitted payroll run #{run.id} totaling ${run.total_amount:.2f} "
        f"(Direct bank transfers: {stripe_summary['transfers_sent']}, 3rd-party/Check: {stripe_summary['third_party_recorded']}, "
        f"pending/failed: {stripe_summary['transfers_failed'] + stripe_summary['pending_bank_setup']})"
    )
    resp = run.to_dict(include_items=True)
    resp['withdrawal_amount'] = round(withdrawal_amount, 2)
    resp['stripe_summary'] = stripe_summary
    return jsonify(resp), 201


@payroll_bp.route('/admin/pay/items/<int:item_id>/retry-stripe-payout', methods=['POST'])
@jwt_required()
def retry_stripe_payout(item_id):
    """Retries a failed or recorded PayrollPaymentItem via Stripe Connect Transfer."""
    actor = _get_admin_actor('pay')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403

    item = PayrollPaymentItem.query.get_or_404(item_id)
    if item.stripe_transfer_id and item.payout_status == 'paid':
        return jsonify({'error': 'This payment item was already paid via Stripe.', 'item': item.to_dict()}), 409

    staff = Staff.query.get(item.staff_id)
    if not staff or not staff.stripe_connect_account_id:
        return jsonify({'error': 'This worker has not connected a Stripe payout account yet.'}), 400

    try:
        import stripe as _stripe
        api_key = current_app.config.get('STRIPE_SECRET_KEY') or os.getenv('STRIPE_SECRET_KEY')
        if not api_key:
            return jsonify({'error': 'STRIPE_SECRET_KEY is not configured.'}), 500
        _stripe.api_key = api_key

        amount_cents = int(round(float(item.net_pay or 0) * 100))
        if amount_cents <= 0:
            return jsonify({'error': 'Net pay must be greater than $0.00'}), 400

        transfer = _stripe.Transfer.create(
            amount=amount_cents,
            currency='usd',
            destination=staff.stripe_connect_account_id,
            transfer_group=f"payroll_run_{item.payroll_run_id}",
            description=f"ELA Academy Payroll Retry — Run #{item.payroll_run_id} ({staff.name})",
            metadata={'payroll_run_id': str(item.payroll_run_id), 'payroll_item_id': str(item.id), 'staff_id': str(staff.id)},
            idempotency_key=f"payroll_retry_item_{item.id}_{uuid.uuid4().hex[:8]}",
        )
        item.stripe_transfer_id = transfer.id
        item.payout_status = 'paid'
        item.status = 'paid'
        item.payout_error = None
        item.payment_method = 'Direct deposit'
        _create_staff_notification(
            staff.id,
            f"Direct deposit sent: ${float(item.net_pay or 0):,.2f}",
            f"Your direct deposit of ${float(item.net_pay or 0):,.2f} (Invoice #{item.invoice_number}) has been sent to your bank account.",
        )
        db.session.commit()
        log_activity(actor, f"Sent direct bank transfer {transfer.id} (${item.net_pay:.2f}) to {staff.name}")
        return jsonify(item.to_dict()), 200
    except Exception as e:
        item.payout_status = 'failed'
        item.payout_error = str(e)
        db.session.commit()
        return jsonify({'error': str(e), 'item': item.to_dict()}), 400


@payroll_bp.route('/admin/pay/history', methods=['GET'])
@jwt_required()
def get_payroll_history():
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    runs = PayrollRun.query.order_by(PayrollRun.created_at.desc()).all()
    items = PayrollPaymentItem.query.order_by(PayrollPaymentItem.paid_at.desc()).all()
    return jsonify({
        'runs': [r.to_dict(include_items=True) for r in runs],
        'items': [i.to_dict() for i in items],
    }), 200


@payroll_bp.route('/admin/pay/runs/<int:run_id>', methods=['GET'])
@jwt_required()
def get_payroll_run_detail(run_id):
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    run = PayrollRun.query.get_or_404(run_id)
    return jsonify(run.to_dict(include_items=True)), 200


@payroll_bp.route('/admin/pay/items/<int:item_id>', methods=['GET'])
@jwt_required()
def get_payment_item_detail(item_id):
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    item = PayrollPaymentItem.query.get_or_404(item_id)
    return jsonify(item.to_dict()), 200


# ==============================================================================
# 4. ADMIN PEOPLE: ONBOARDING, DISMISSAL (NEVER DELETE), REACTIVATION
# ==============================================================================

@payroll_bp.route('/admin/people/onboard', methods=['POST'])
@jwt_required()
def onboard_staff_member():
    actor = _get_admin_actor()
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 401
    _seed_default_documents_if_empty()

    data = request.get_json(silent=True) or {}
    staff_id = data.get('staff_id')
    first_name = (data.get('first_name') or '').strip()
    middle_initial = (data.get('middle_initial') or '').strip()
    last_name = (data.get('last_name') or '').strip()
    full_name = data.get('name') or ' '.join(p for p in [first_name, middle_initial, last_name] if p)
    email = (data.get('personal_email') or data.get('email') or '').strip()

    country = data.get('country') or 'United States of America'
    is_us = 'united states' in country.lower() or country.upper() in ('US', 'USA')
    payment_method = data.get('payment_method') or ('Direct deposit' if is_us else 'Check')

    existing_staff = None
    if staff_id:
        existing_staff = Staff.query.get(staff_id)
    elif email and data.get('update_existing'):
        existing_staff = Staff.query.filter_by(email=email).first()

    if existing_staff:
        target_staff = existing_staff
        if full_name:
            target_staff.name = full_name
            target_staff.legal_name = full_name
        if data.get('preferred_name'):
            target_staff.preferred_name = data['preferred_name'].strip()
        if email:
            target_staff.personal_email = email
        if data.get('work_email'):
            target_staff.work_email = data['work_email'].strip()
        if data.get('job_title'):
            target_staff.job_title = data['job_title'].strip()
            if 'teacher' in target_staff.job_title.lower() and target_staff.role != 'admin':
                target_staff.role = 'teacher'
        if data.get('worker_type'):
            target_staff.worker_type = data['worker_type']
        if data.get('hourly_rate') not in (None, ''):
            target_staff.hourly_rate = float(data['hourly_rate'])
        if 'receives_tips' in data:
            target_staff.receives_tips = bool(data['receives_tips'])
        if data.get('manager_name'):
            target_staff.manager_name = data['manager_name']
        if data.get('supervisor_name'):
            target_staff.supervisor_name = data['supervisor_name']
        if data.get('start_date'):
            target_staff.start_date = data['start_date']
        if data.get('checkin_schedule'):
            target_staff.checkin_schedule = data['checkin_schedule']
        target_staff.country = country
        target_staff.payment_method = payment_method
        target_staff.worker_status = 'Onboarding' if data.get('send_invite') else 'Active'
        target_staff.is_active = True
        is_new_record = False
    else:
        if not full_name or not email:
            return jsonify({'error': 'Name and email are required'}), 400
        if Staff.query.filter_by(email=email).first():
            return jsonify({'error': 'A team member with this email already exists'}), 409

        target_staff = Staff(
            name=full_name,
            preferred_name=(data.get('preferred_name') or first_name or full_name).strip(),
            legal_name=full_name,
            email=email,
            personal_email=email,
            work_email=(data.get('work_email') or email).strip(),
            role='teacher' if 'teacher' in (data.get('job_title') or '').lower() else 'staff',
            job_title=data.get('job_title') or 'Teacher',
            worker_type=data.get('worker_type') or 'Contractor',
            worker_status='Onboarding' if data.get('send_invite', True) else 'Active',
            hourly_rate=float(data.get('hourly_rate') or 25.0),
            receives_tips=bool(data.get('receives_tips', False)),
            manager_name=data.get('manager_name') or 'Marcus Cooper',
            supervisor_name=data.get('supervisor_name') or 'Marcus Cooper',
            country=country,
            start_date=data.get('start_date') or date.today().strftime('%b %d, %Y'),
            payment_method=payment_method,
            checkin_schedule=data.get('checkin_schedule') or '30,60,90',
            is_active=True,
        )
        target_staff.set_password(data.get('password') or uuid.uuid4().hex)
        db.session.add(target_staff)
        db.session.flush()
        is_new_record = True

    # Department assignment (select or create new)
    dept_id = data.get('department_id')
    new_dept_name = (data.get('new_department_name') or '').strip()
    if new_dept_name:
        dept = Department.query.filter(db.func.lower(Department.name) == new_dept_name.lower()).first()
        if not dept:
            dept = Department(name=new_dept_name)
            db.session.add(dept)
            db.session.flush()
        if dept not in target_staff.departments:
            target_staff.departments.append(dept)
    elif dept_id:
        dept = Department.query.get(dept_id)
        if dept and dept not in target_staff.departments:
            target_staff.departments.append(dept)

    # Auto-assign time tracking (everyone tracks time!)
    existing_assign = StaffTimeTrackingAssignment.query.filter_by(staff_id=target_staff.id).first()
    if existing_assign:
        existing_assign.is_assigned = bool(data.get('assign_time_tracking', True))
    else:
        db.session.add(StaffTimeTrackingAssignment(
            staff_id=target_staff.id,
            is_assigned=bool(data.get('assign_time_tracking', True)),
        ))

    # Assign selected documents and dispatch email + in-app notifications
    explicit_doc_ids = data.get('document_ids')
    doc_ids = {int(x) for x in (explicit_doc_ids or []) if str(x).isdigit()}
    use_auto_rules = (explicit_doc_ids is None) or bool(data.get('apply_auto_doc_rules', False))
    active_docs = HRDocument.query.filter_by(status='active').all()
    for doc in active_docs:
        auto_match = (
            doc.id in doc_ids
            or (use_auto_rules and (
                doc.future_hires_rule == 'all'
                or (doc.future_hires_rule == 'us' and is_us)
                or (doc.future_hires_rule == 'non_us' and not is_us)
            ))
        )
        if auto_match:
            _assign_document_to_staff(doc, [target_staff.id], send_emails=True)

    db.session.commit()
    action_verb = "Onboarded" if is_new_record else "Updated payroll profile for"
    log_activity(actor, f"{action_verb} '{target_staff.name}' ({target_staff.worker_type})", target_staff)
    return jsonify(target_staff.to_dict()), 201 if is_new_record else 200


@payroll_bp.route('/admin/people/<int:staff_id>/dismiss', methods=['POST'])
@jwt_required()
def dismiss_staff_member(staff_id):
    actor = _get_admin_actor()
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 401
    staff = Staff.query.get_or_404(staff_id)
    data = request.get_json(silent=True) or {}
    staff.worker_status = 'Dismissed'
    staff.dismissed_effective_date = data.get('effective_date') or date.today().isoformat()
    staff.dismissal_reason = (data.get('reason') or '').strip()
    staff.is_active = False
    db.session.commit()
    log_activity(actor, f"Dismissed '{staff.name}' effective {staff.dismissed_effective_date}", staff)
    return jsonify(staff.to_dict()), 200


@payroll_bp.route('/admin/people/<int:staff_id>/reactivate', methods=['POST'])
@jwt_required()
def reactivate_staff_member(staff_id):
    actor = _get_admin_actor()
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 401
    staff = Staff.query.get_or_404(staff_id)
    staff.worker_status = 'Active'
    staff.is_active = True
    staff.dismissed_effective_date = None
    staff.dismissal_reason = None
    db.session.commit()
    log_activity(actor, f"Reactivated '{staff.name}'", staff)
    return jsonify(staff.to_dict()), 200


# ==============================================================================
# 5. ADMIN DOCUMENTS (/api/payroll/admin/documents/*) & PDF FILE SERVING
# ==============================================================================

def _payroll_docs_dir():
    base = os.path.join(current_app.root_path, 'static', 'documents', 'payroll')
    os.makedirs(base, exist_ok=True)
    return base


def _assign_document_to_staff(doc, staff_ids, send_emails=True):
    existing_sids = {a.staff_id for a in StaffDocumentAssignment.query.filter_by(document_id=doc.id).all()}
    added = 0
    newly_created = []
    for sid in staff_ids:
        if sid in existing_sids:
            continue
        st = Staff.query.get(sid)
        if not st or (st.worker_status or 'Active').lower() == 'dismissed':
            continue
        assignment = StaffDocumentAssignment(document_id=doc.id, staff_id=st.id)
        db.session.add(assignment)
        newly_created.append((st, assignment))
        _create_staff_notification(
            st.id,
            f"New document assigned: {doc.title}",
            f"Please review and sign '{doc.title}'.",
        )
        added += 1
    db.session.flush()
    if send_emails:
        for st, assignment in newly_created:
            _send_document_notification_email(st, doc, assignment.id, is_reminder=False)
    return added


@payroll_bp.route('/documents/<int:doc_id>/file', methods=['GET'])
def serve_payroll_document_file(doc_id):
    # Support standard Authorization header or ?token= for PDF.js / iframe preview
    from flask_jwt_extended import verify_jwt_in_request, decode_token
    auth_ok = False
    try:
        verify_jwt_in_request(optional=True)
        if get_jwt_identity():
            auth_ok = True
    except Exception:
        pass
    if not auth_ok:
        tok = request.args.get('token')
        if tok:
            try:
                decode_token(tok)
                auth_ok = True
            except Exception:
                pass
    if not auth_ok:
        return jsonify({'error': 'Unauthorized'}), 401

    doc = HRDocument.query.get_or_404(doc_id)
    if not doc.file_path:
        return jsonify({'error': 'No PDF file attached to this document'}), 404
    directory = _payroll_docs_dir()
    filename = os.path.basename(doc.file_path)
    return send_from_directory(directory, filename, mimetype='application/pdf')


@payroll_bp.route('/admin/documents/upload', methods=['POST'])
@jwt_required()
def upload_payroll_document_pdf():
    actor = _get_admin_actor('documents')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    f = request.files['file']
    if not f or not f.filename:
        return jsonify({'error': 'Empty filename'}), 400
    if not f.filename.lower().endswith('.pdf'):
        return jsonify({'error': 'Only .pdf files are supported'}), 400

    # Enforce 10MB limit
    f.seek(0, os.SEEK_END)
    size = f.tell()
    f.seek(0)
    if size > 10 * 1024 * 1024:
        return jsonify({'error': 'File must be less than 10MB'}), 400

    original_name = secure_filename(f.filename)
    stored_name = f"{uuid.uuid4().hex}_{original_name}"
    dest = os.path.join(_payroll_docs_dir(), stored_name)
    f.save(dest)
    return jsonify({
        'file_name': f.filename,
        'file_path': stored_name,
        'size_bytes': size,
    }), 201


@payroll_bp.route('/admin/documents', methods=['GET'])
@jwt_required()
def get_admin_documents():
    if not _get_admin_actor('documents'):
        return jsonify({'error': 'Unauthorized'}), 403
    _clear_legacy_mock_documents()
    docs = HRDocument.query.order_by(HRDocument.created_at.desc()).all()
    artifacts = StaffDocumentAssignment.query.order_by(StaffDocumentAssignment.assigned_at.desc()).all()
    return jsonify({
        'documents': [d.to_dict() for d in docs],
        'artifacts': [a.to_dict() for a in artifacts],
    }), 200


@payroll_bp.route('/admin/documents/<int:doc_id>', methods=['GET'])
@jwt_required()
def get_admin_document_detail(doc_id):
    if not _get_admin_actor('documents'):
        return jsonify({'error': 'Unauthorized'}), 403
    doc = HRDocument.query.get_or_404(doc_id)
    data = doc.to_dict()
    data['assignments'] = [a.to_dict() for a in (doc.assignments or [])]
    return jsonify(data), 200


@payroll_bp.route('/admin/documents/assignments/<string:assignment_id>', methods=['GET'])
@jwt_required()
def get_admin_assignment_detail(assignment_id):
    if not _get_admin_actor('documents'):
        return jsonify({'error': 'Unauthorized'}), 403
    assignment = StaffDocumentAssignment.get_by_id_or_public_id(assignment_id)
    if not assignment:
        return jsonify({'error': 'Document assignment not found'}), 404
    return jsonify(assignment.to_dict()), 200


@payroll_bp.route('/admin/documents/staff/<int:staff_id>', methods=['GET'])
@jwt_required()
def get_staff_documents_for_admin(staff_id):
    if not _get_admin_actor('people'):
        return jsonify({'error': 'Unauthorized'}), 403
    _clear_legacy_mock_documents()
    assignments = StaffDocumentAssignment.query.filter_by(staff_id=staff_id).order_by(StaffDocumentAssignment.assigned_at.desc()).all()
    return jsonify({'documents': [a.to_dict() for a in assignments]}), 200


@payroll_bp.route('/admin/documents/staff/<int:staff_id>/remind-all', methods=['POST'])
@jwt_required()
def remind_all_staff_documents(staff_id):
    actor = _get_admin_actor('documents')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403
    staff = Staff.query.get_or_404(staff_id)
    pending = StaffDocumentAssignment.query.filter(
        StaffDocumentAssignment.staff_id == staff.id,
        StaffDocumentAssignment.signed_at.is_(None),
        ~StaffDocumentAssignment.status.in_(['Signed', 'Submitted', 'Acknowledged']),
    ).all()
    count = 0
    for assignment in pending:
        assignment.last_reminded_at = datetime.utcnow()
        if assignment.document:
            _create_staff_notification(
                staff.id,
                f"Reminder: Please sign '{assignment.document.title}'",
                f"HR sent a reminder to review and sign '{assignment.document.title}'.",
            )
            _send_document_notification_email(staff, assignment.document, assignment.id, is_reminder=True)
            count += 1
    db.session.commit()
    return jsonify({'reminded_count': count}), 200


@payroll_bp.route('/admin/documents', methods=['POST'])
@jwt_required()
def create_admin_document():
    actor = _get_admin_actor('documents')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403
    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip()
    if not title:
        return jsonify({'error': 'Document title is required'}), 400

    fields = data.get('fillable_fields') or []
    doc = HRDocument(
        title=title,
        category=data.get('category') or 'Company Policies',
        description=(data.get('description') or '').strip(),
        doc_type=data.get('doc_type') or 'shared',
        status=data.get('status') or 'draft',
        file_name=data.get('file_name'),
        file_path=data.get('file_path'),
        content_body=data.get('content_body') or '',
        requires_signature=bool(data.get('requires_signature', True)),
        is_fillable=bool(data.get('is_fillable', len(fields) > 0)),
        fillable_fields=json.dumps(fields),
        admin_field_values=json.dumps(data.get('admin_field_values') or {}),
        document_scope=data.get('document_scope') or 'team',
        future_hires_rule=data.get('future_hires_rule') or 'none',
        target_hire_types=json.dumps(data.get('target_hire_types') or []),
        target_department_ids=json.dumps(data.get('target_department_ids') or []),
        uploaded_by=getattr(actor, 'name', 'Cooper Galvis Enterprises LLC'),
    )
    db.session.add(doc)
    db.session.flush()

    assigned_count = 0
    if doc.status == 'active':
        target_sids = set(data.get('staff_ids') or [])
        assign_mode = data.get('assign_mode') or ('all_current' if data.get('assign_to_existing') else 'none')
        if assign_mode == 'all_current':
            for st in Staff.query.filter(Staff.worker_status != 'Dismissed').all():
                target_sids.add(st.id)
        elif assign_mode == 'specific_current':
            dept_ids = data.get('current_department_ids') or []
            if dept_ids:
                for d in Department.query.filter(Department.id.in_(dept_ids)).all():
                    for st in d.staff_members:
                        target_sids.add(st.id)
        elif assign_mode == 'individual' and data.get('individual_staff_id'):
            target_sids.add(int(data['individual_staff_id']))
        if target_sids:
            assigned_count = _assign_document_to_staff(doc, target_sids, send_emails=True)

    db.session.commit()
    res_dict = doc.to_dict()
    res_dict['assigned_count'] = assigned_count
    return jsonify(res_dict), 201


@payroll_bp.route('/admin/documents/<int:doc_id>', methods=['PUT'])
@jwt_required()
def update_admin_document(doc_id):
    if not _get_admin_actor('documents'):
        return jsonify({'error': 'Unauthorized'}), 403
    doc = HRDocument.query.get_or_404(doc_id)
    data = request.get_json(silent=True) or {}

    # Main HRDocument template remains editable by admins even after staff sign their own copies;
    # individual signed StaffDocumentAssignment copies remain permanently locked.
    for field in ('title', 'category', 'description', 'status', 'content_body', 'file_name', 'file_path', 'document_scope', 'future_hires_rule'):
        if field in data:
            setattr(doc, field, data[field])
    if 'requires_signature' in data:
        doc.requires_signature = bool(data['requires_signature'])
    if 'fillable_fields' in data:
        doc.fillable_fields = json.dumps(data['fillable_fields'] or [])
        doc.is_fillable = len(data['fillable_fields'] or []) > 0
    if 'admin_field_values' in data:
        doc.admin_field_values = json.dumps(data['admin_field_values'] or {})
    if 'target_hire_types' in data:
        doc.target_hire_types = json.dumps(data['target_hire_types'] or [])
    if 'target_department_ids' in data:
        doc.target_department_ids = json.dumps(data['target_department_ids'] or [])

    assigned_count = 0
    if doc.status == 'active' and data.get('send_now'):
        target_sids = set(data.get('staff_ids') or [])
        assign_mode = data.get('assign_mode') or 'none'
        if assign_mode == 'all_current':
            for st in Staff.query.filter(Staff.worker_status != 'Dismissed').all():
                target_sids.add(st.id)
        elif assign_mode == 'specific_current':
            dept_ids = data.get('current_department_ids') or []
            if dept_ids:
                for d in Department.query.filter(Department.id.in_(dept_ids)).all():
                    for st in d.staff_members:
                        target_sids.add(st.id)
        elif assign_mode == 'individual' and data.get('individual_staff_id'):
            target_sids.add(int(data['individual_staff_id']))
        if target_sids:
            assigned_count = _assign_document_to_staff(doc, target_sids, send_emails=True)

    db.session.commit()
    res_dict = doc.to_dict()
    res_dict['assigned_count'] = assigned_count
    return jsonify(res_dict), 200


@payroll_bp.route('/admin/documents/<int:doc_id>/recipients', methods=['POST'])
@jwt_required()
def update_document_recipients(doc_id):
    actor = _get_admin_actor('documents')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403
    doc = HRDocument.query.get_or_404(doc_id)
    data = request.get_json(silent=True) or {}

    if 'future_hires_rule' in data:
        doc.future_hires_rule = data['future_hires_rule']
    if 'target_hire_types' in data:
        doc.target_hire_types = json.dumps(data['target_hire_types'] or [])
    dept_ids = data.get('department_ids') or []
    staff_ids = set(data.get('staff_ids') or [])

    if dept_ids:
        doc.target_department_ids = json.dumps(dept_ids)
        depts = Department.query.filter(Department.id.in_(dept_ids)).all()
        for d in depts:
            for s in d.staff_members:
                staff_ids.add(s.id)

    added = _assign_document_to_staff(doc, staff_ids, send_emails=True)
    db.session.commit()
    return jsonify({'document': doc.to_dict(), 'added_recipients': added}), 200


@payroll_bp.route('/admin/documents/assignments/<string:assignment_id>/remind', methods=['POST'])
@jwt_required()
def remind_document_assignment(assignment_id):
    actor = _get_admin_actor('documents')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403
    assignment = StaffDocumentAssignment.get_by_id_or_public_id(assignment_id)
    if not assignment:
        return jsonify({'error': 'Document assignment not found'}), 404
    if assignment.signed_at is not None or assignment.status in ('Signed', 'Submitted', 'Acknowledged'):
        return jsonify({'error': 'Document is already signed.'}), 400
    assignment.last_reminded_at = datetime.utcnow()
    title = assignment.document.title if assignment.document else 'Document'
    _create_staff_notification(
        assignment.staff_id,
        f"Reminder: Please sign '{title}'",
        f"HR sent a reminder to review and sign '{title}'.",
    )
    if assignment.staff and assignment.document:
        _send_document_notification_email(assignment.staff, assignment.document, assignment.public_id or assignment.id, is_reminder=True)
    db.session.commit()
    return jsonify(assignment.to_dict()), 200


# ==============================================================================
# 6. ADMIN REPORTS (/api/payroll/admin/reports/*)
# ==============================================================================

@payroll_bp.route('/admin/reports/contractor-payments', methods=['GET'])
@jwt_required()
def report_contractor_payments():
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    start_str = request.args.get('start_date')
    end_str = request.args.get('end_date')
    staff_id = request.args.get('staff_id')

    query = PayrollPaymentItem.query.join(PayrollRun)
    if start_str:
        query = query.filter(PayrollRun.pay_date >= _parse_date(start_str))
    if end_str:
        query = query.filter(PayrollRun.pay_date <= _parse_date(end_str))
    if staff_id and staff_id != 'all':
        query = query.filter(PayrollPaymentItem.staff_id == int(staff_id))

    items = query.order_by(PayrollRun.pay_date.desc()).all()
    return jsonify({'rows': [i.to_dict() for i in items]}), 200


@payroll_bp.route('/admin/reports/cumulative-pay', methods=['GET'])
@jwt_required()
def report_cumulative_pay():
    if not _get_admin_actor('cumulative_pay'):
        return jsonify({'error': 'Unauthorized'}), 403

    preset = request.args.get('preset', '6_months')
    start_str = request.args.get('start_date')
    end_str = request.args.get('end_date')
    staff_id = request.args.get('staff_id')
    department_id = request.args.get('department_id')

    today = date.today()
    if start_str and end_str:
        start_date = _parse_date(start_str)
        end_date = _parse_date(end_str)
    elif preset == '4_weeks':
        end_date = today
        start_date = today - timedelta(weeks=4)
    elif preset == '3_months':
        end_date = today
        start_date = today - timedelta(days=90)
    elif preset == '6_months':
        end_date = today
        start_date = today - timedelta(days=182)
    elif preset == '12_months':
        end_date = today
        start_date = today - timedelta(days=365)
    elif preset == 'ytd':
        end_date = today
        start_date = date(today.year, 1, 1)
    else:
        end_date = today
        start_date = today - timedelta(days=182)

    query = PayrollPaymentItem.query.join(PayrollRun).filter(
        PayrollRun.pay_date >= start_date,
        PayrollRun.pay_date <= end_date,
    )
    if staff_id and staff_id != 'all':
        query = query.filter(PayrollPaymentItem.staff_id == int(staff_id))

    items = query.order_by(PayrollRun.pay_date.desc()).all()
    staff_map = {s.id: s for s in Staff.query.all()}

    dept_filter_id = int(department_id) if (department_id and department_id != 'all') else None

    grouped = {}
    for item in items:
        st = staff_map.get(item.staff_id)
        if dept_filter_id:
            if not st or dept_filter_id not in [d.id for d in st.departments]:
                continue
        row = grouped.setdefault(item.staff_id, {
            'staff_id': item.staff_id,
            'staff_name': item.staff_name,
            'department': st.departments[0].name if (st and st.departments) else '-',
            'worker_type': item.worker_type,
            'pay_runs_count': 0,
            'total_hours': 0.0,
            'total_regular_pay': 0.0,
            'total_bonus': 0.0,
            'total_reimbursement': 0.0,
            'total_net_pay': 0.0,
            'last_pay_date': None,
        })
        row['pay_runs_count'] += 1
        row['total_hours'] = round(row['total_hours'] + float(item.hours_worked or 0), 2)
        row['total_regular_pay'] = round(row['total_regular_pay'] + float(item.regular_pay or 0), 2)
        row['total_bonus'] = round(row['total_bonus'] + float(item.bonus or 0), 2)
        row['total_reimbursement'] = round(row['total_reimbursement'] + float(item.reimbursement or 0), 2)
        row['total_net_pay'] = round(row['total_net_pay'] + float(item.net_pay or 0), 2)
        pd_iso = item.payroll_run.pay_date.isoformat() if (item.payroll_run and item.payroll_run.pay_date) else None
        if pd_iso and (not row['last_pay_date'] or pd_iso > row['last_pay_date']):
            row['last_pay_date'] = pd_iso

    rows = sorted(grouped.values(), key=lambda r: r['total_net_pay'], reverse=True)
    for r in rows:
        r['avg_per_run'] = round(r['total_net_pay'] / r['pay_runs_count'], 2) if r['pay_runs_count'] else 0.0

    return jsonify({
        'start_date': start_date.isoformat(),
        'end_date': end_date.isoformat(),
        'preset': preset,
        'rows': rows,
        'grand_total_net_pay': round(sum(r['total_net_pay'] for r in rows), 2),
        'grand_total_hours': round(sum(r['total_hours'] for r in rows), 2),
        'staff_paid_count': len(rows),
    }), 200


# ==============================================================================
# 7. ADMIN PERFORMANCE (/api/payroll/admin/performance/*)
# ==============================================================================

@payroll_bp.route('/admin/performance', methods=['GET'])
@jwt_required()
def get_admin_performance():
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 401
    goals = PerformanceGoal.query.order_by(PerformanceGoal.created_at.desc()).all()
    reviews = PerformanceReview.query.order_by(PerformanceReview.created_at.desc()).all()
    return jsonify({
        'goals': [g.to_dict() for g in goals],
        'reviews': [r.to_dict() for r in reviews],
    }), 200


@payroll_bp.route('/admin/performance/goals', methods=['POST'])
@jwt_required()
def create_performance_goal():
    actor = _get_admin_actor()
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    goal = PerformanceGoal(
        staff_id=int(data['staff_id']),
        title=data['title'],
        description=data.get('description', ''),
        due_date=data.get('due_date'),
        progress=int(data.get('progress', 0)),
        status=data.get('status', 'In Progress'),
        created_by=getattr(actor, 'name', 'Supervisor'),
    )
    db.session.add(goal)
    db.session.commit()
    return jsonify(goal.to_dict()), 201


@payroll_bp.route('/admin/performance/reviews', methods=['POST'])
@jwt_required()
def create_performance_review():
    actor = _get_admin_actor()
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    default_qs = [
        'What were your key accomplishments this period?',
        'Which classes or responsibilities went best, and where do you need support?',
        'Rate your overall performance and alignment with school goals.',
    ]
    review = PerformanceReview(
        staff_id=int(data['staff_id']),
        review_type=data.get('review_type', 'self'),
        title=data.get('title') or 'Performance Appraisal',
        period=data.get('period') or 'Q4 2026',
        questions_json=json.dumps(data.get('questions') or default_qs),
        responses_json=json.dumps(data.get('responses') or {}),
        rating=data.get('rating'),
        status=data.get('status', 'Pending'),
        reviewer_name=getattr(actor, 'name', 'Marcus Cooper'),
    )
    db.session.add(review)
    db.session.commit()
    return jsonify(review.to_dict()), 201


# ==============================================================================
# 8. SUPER ADMIN CO-ADMIN ACCESS & FEATURE BLOCKING (/api/payroll/admin/access*)
# ==============================================================================

@payroll_bp.route('/admin/access', methods=['GET'])
@jwt_required()
def get_payroll_access_list():
    super_admin = _get_super_admin_actor()
    if not super_admin:
        return jsonify({'error': 'Only Super Admin can manage payroll co-admin access.'}), 403

    co_admins = PayrollAdminAccess.query.order_by(PayrollAdminAccess.created_at.desc()).all()
    all_staff = Staff.query.filter(Staff.is_active == True).order_by(Staff.name.asc()).all()
    return jsonify({
        'co_admins': [a.to_dict() for a in co_admins],
        'staff': [
            {
                'id': s.id,
                'name': s.name,
                'email': s.email,
                'job_title': s.job_title or '',
                'department_names': [d.name for d in s.departments],
            }
            for s in all_staff
        ],
        'all_features': ALL_PAYROLL_FEATURES,
        'default_blocked_by_role': DEFAULT_BLOCKED_BY_ROLE,
    }), 200


@payroll_bp.route('/admin/access', methods=['POST'])
@jwt_required()
def grant_payroll_access():
    super_admin = _get_super_admin_actor()
    if not super_admin:
        return jsonify({'error': 'Only Super Admin can grant payroll co-admin access.'}), 403

    data = request.get_json(silent=True) or {}
    staff_id = data.get('staff_id')
    if not staff_id:
        return jsonify({'error': 'staff_id is required'}), 400
    staff = Staff.query.get_or_404(int(staff_id))

    access_role = data.get('access_role') or 'hr_admin'
    if 'blocked_features' in data:
        blocked = data['blocked_features'] or []
    else:
        blocked = DEFAULT_BLOCKED_BY_ROLE.get(access_role, [])

    existing = PayrollAdminAccess.query.filter_by(staff_id=staff.id).first()
    if existing:
        existing.access_role = access_role
        existing.blocked_features = json.dumps(blocked)
        existing.is_active = True
        existing.granted_by = super_admin.name
        record = existing
    else:
        record = PayrollAdminAccess(
            staff_id=staff.id,
            access_role=access_role,
            is_active=True,
            blocked_features=json.dumps(blocked),
            granted_by=super_admin.name,
        )
        db.session.add(record)

    db.session.commit()
    log_activity(super_admin, f"Granted payroll co-admin access ({access_role}) to '{staff.name}'", staff)
    return jsonify(record.to_dict()), 201


@payroll_bp.route('/admin/access/<int:access_id>', methods=['PUT'])
@jwt_required()
def update_payroll_access(access_id):
    super_admin = _get_super_admin_actor()
    if not super_admin:
        return jsonify({'error': 'Only Super Admin can update payroll co-admin access.'}), 403

    record = PayrollAdminAccess.query.get_or_404(access_id)
    data = request.get_json(silent=True) or {}
    if 'access_role' in data:
        record.access_role = data['access_role']
    if 'is_active' in data:
        record.is_active = bool(data['is_active'])
    if 'blocked_features' in data:
        record.blocked_features = json.dumps(data['blocked_features'] or [])
    db.session.commit()
    log_activity(super_admin, f"Updated payroll co-admin permissions for '{record.staff.name if record.staff else record.staff_id}'")
    return jsonify(record.to_dict()), 200


@payroll_bp.route('/admin/access/<int:access_id>', methods=['DELETE'])
@jwt_required()
def revoke_payroll_access(access_id):
    super_admin = _get_super_admin_actor()
    if not super_admin:
        return jsonify({'error': 'Only Super Admin can revoke payroll co-admin access.'}), 403

    record = PayrollAdminAccess.query.get_or_404(access_id)
    staff_name = record.staff.name if record.staff else str(record.staff_id)
    db.session.delete(record)
    db.session.commit()
    log_activity(super_admin, f"Revoked payroll co-admin access for '{staff_name}'")
    return jsonify({'message': 'Access revoked'}), 200


# ==============================================================================
# 9. PAYMENT ENUMERATION SPREADSHEET (/api/payroll/admin/enumeration*)
# ==============================================================================

@payroll_bp.route('/admin/enumeration', methods=['GET'])
@jwt_required()
def get_payment_enumeration():
    if not _get_admin_actor('payment_enumeration'):
        return jsonify({'error': 'Unauthorized'}), 403

    staff_list = Staff.query.order_by(Staff.name.asc()).all()
    rows = []
    for s in staff_list:
        rows.append({
            'staff_id': s.id,
            'staff_name': s.name,
            'department': s.departments[0].name if s.departments else '',
            'worker_type': s.worker_type or 'Contractor',
            'worker_status': s.worker_status or 'Active',
            'expected_hours': s.expected_hours or '',
            'hourly_rate': s.hourly_rate if s.hourly_rate is not None else 0.0,
            'substituting_pay': s.substituting_pay,
            'tutoring_pay': s.tutoring_pay,
            'training_pay': s.training_pay,
            'us_holiday_bonuses': s.us_holiday_bonuses or '',
            'winter_break_bonuses': s.winter_break_bonuses or '',
            'spring_break_bonuses': s.spring_break_bonuses or '',
        })
    return jsonify({'rows': rows}), 200


@payroll_bp.route('/admin/enumeration/<int:staff_id>', methods=['PUT'])
@jwt_required()
def update_payment_enumeration(staff_id):
    actor = _get_admin_actor('payment_enumeration')
    if not actor:
        return jsonify({'error': 'Unauthorized'}), 403

    staff = Staff.query.get_or_404(staff_id)
    data = request.get_json(silent=True) or {}

    if 'expected_hours' in data:
        staff.expected_hours = (data['expected_hours'] or '').strip()
    if 'hourly_rate' in data and data['hourly_rate'] not in (None, ''):
        try:
            staff.hourly_rate = float(data['hourly_rate'])
        except (ValueError, TypeError):
            pass
    for pay_field in ('substituting_pay', 'tutoring_pay', 'training_pay'):
        if pay_field in data:
            val = data[pay_field]
            if val in (None, ''):
                setattr(staff, pay_field, None)
            else:
                try:
                    setattr(staff, pay_field, float(val))
                except (ValueError, TypeError):
                    pass
    for bonus_field in ('us_holiday_bonuses', 'winter_break_bonuses', 'spring_break_bonuses'):
        if bonus_field in data:
            setattr(staff, bonus_field, (data[bonus_field] or '').strip())

    db.session.commit()
    log_activity(actor, f"Updated payment enumeration for '{staff.name}'", staff)
    return jsonify({
        'staff_id': staff.id,
        'staff_name': staff.name,
        'expected_hours': staff.expected_hours or '',
        'hourly_rate': staff.hourly_rate if staff.hourly_rate is not None else 0.0,
        'substituting_pay': staff.substituting_pay,
        'tutoring_pay': staff.tutoring_pay,
        'training_pay': staff.training_pay,
        'us_holiday_bonuses': staff.us_holiday_bonuses or '',
        'winter_break_bonuses': staff.winter_break_bonuses or '',
        'spring_break_bonuses': staff.spring_break_bonuses or '',
    }), 200


@payroll_bp.route('/admin/staff/<int:staff_id>/payments', methods=['GET'])
@jwt_required()
def get_admin_staff_payments(staff_id):
    """Returns real PayrollPaymentItem history for a specific staff member."""
    if not _get_admin_actor('people'):
        return jsonify({'error': 'Unauthorized'}), 403
    items = (
        PayrollPaymentItem.query
        .filter_by(staff_id=staff_id)
        .order_by(PayrollPaymentItem.paid_at.desc(), PayrollPaymentItem.id.desc())
        .all()
    )
    return jsonify({'payments': [i.to_dict() for i in items]}), 200


@payroll_bp.route('/admin/home-summary', methods=['GET'])
@jwt_required()
def get_payroll_home_summary():
    """Returns 100% real dashboard metrics for PayrollHomePage (zero mock data)."""
    if not _get_admin_actor():
        return jsonify({'error': 'Unauthorized'}), 403

    all_staff = Staff.query.filter_by(is_active=True).order_by(Staff.created_at.desc()).all()
    onboarding_staff = [
        {'id': s.id, 'name': s.name, 'worker_type': s.worker_type or 'Contractor'}
        for s in all_staff
        if (s.worker_status or '').lower() == 'onboarding'
    ]
    unpaid_entries = TimeEntry.query.filter(TimeEntry.status.in_(['draft', 'synced'])).all()
    unpaid_hours = round(sum(e.duration_minutes for e in unpaid_entries) / 60.0, 2)
    unpaid_staff_count = len({e.staff_id for e in unpaid_entries})

    pending_docs_count = StaffDocumentAssignment.query.filter(
        StaffDocumentAssignment.signed_at.is_(None)
    ).count()

    recent_runs = PayrollRun.query.order_by(PayrollRun.created_at.desc()).limit(5).all()

    return jsonify({
        'active_staff_count': len(all_staff),
        'onboarding_staff': onboarding_staff,
        'unpaid_hours': unpaid_hours,
        'unpaid_staff_count': unpaid_staff_count,
        'pending_documents_count': pending_docs_count,
        'recent_runs': [r.to_dict(include_items=False) for r in recent_runs],
    }), 200


def _resolve_frontend_url():
    """Returns a non-localhost FRONTEND_URL when configured, else Origin header, else localhost fallback."""
    candidates = [
        os.getenv('FRONTEND_URL'),
        current_app.config.get('FRONTEND_URL'),
    ]
    for candidate in candidates:
        cleaned = (candidate or '').strip().strip("'").strip('"').rstrip('/')
        if cleaned and 'localhost' not in cleaned.lower() and '127.0.0.1' not in cleaned:
            return cleaned

    origin = (request.headers.get('Origin') or '').strip().rstrip('/')
    if origin.startswith('http://') or origin.startswith('https://'):
        return origin

    for candidate in candidates:
        cleaned = (candidate or '').strip().strip("'").strip('"').rstrip('/')
        if cleaned:
            return cleaned
    return 'http://localhost:5173'


@payroll_bp.route('/my/stripe-connect/onboard', methods=['POST'])
@jwt_required()
def start_my_stripe_connect_onboarding():
    """
    Creates or resumes a Stripe Connect Express (Accounts v2 recipient) payout account
    for the logged-in staff/teacher so they can securely connect their bank account via
    Stripe for receiving real payroll/contractor payouts.
    """
    user, role = _get_current_user()
    if not user or role != 'staff':
        return jsonify({'error': 'Unauthorized'}), 403

    api_key = current_app.config.get('STRIPE_SECRET_KEY') or os.getenv('STRIPE_SECRET_KEY')
    if not api_key:
        return jsonify({'error': 'Stripe is not configured on this server.'}), 500

    frontend_url = _resolve_frontend_url()
    return_url = f"{frontend_url}/time-tracking/profile?tab=pay&stripe_connect=return"
    refresh_url = f"{frontend_url}/time-tracking/profile?tab=pay&stripe_connect=refresh"

    from app.utils.stripe_connect import (
        StripeAccountNotFoundError,
        create_connect_account,
        create_onboarding_link,
    )

    try:
        if not user.stripe_connect_account_id:
            acct_id = create_connect_account(
                api_key,
                email=user.email,
                display_name=user.name,
                staff_id=user.id,
            )
            user.stripe_connect_account_id = acct_id
            user.payment_method = 'Stripe Direct Deposit'
            db.session.commit()

        try:
            onboarding_url = create_onboarding_link(
                api_key,
                account_id=user.stripe_connect_account_id,
                refresh_url=refresh_url,
                return_url=return_url,
            )
        except StripeAccountNotFoundError:
            acct_id = create_connect_account(
                api_key,
                email=user.email,
                display_name=user.name,
                staff_id=user.id,
            )
            user.stripe_connect_account_id = acct_id
            user.stripe_connect_onboarded = False
            user.payment_method = 'Stripe Direct Deposit'
            db.session.commit()
            onboarding_url = create_onboarding_link(
                api_key,
                account_id=acct_id,
                refresh_url=refresh_url,
                return_url=return_url,
            )

        return jsonify({
            'url': onboarding_url,
            'stripe_connect_account_id': user.stripe_connect_account_id,
        }), 200
    except Exception as e:
        current_app.logger.warning(f"Stripe Connect onboarding error for staff {user.id}: {e}")
        return jsonify({
            'error': f"Stripe Connect is not enabled or could not initialize: {str(e)}",
            'connect_unavailable': True,
        }), 400


@payroll_bp.route('/my/stripe-connect/status', methods=['GET'])
@jwt_required()
def get_my_stripe_connect_status():
    """Checks whether the logged-in staff member's Stripe Connect payout account is active."""
    user, role = _get_current_user()
    if not user or role != 'staff':
        return jsonify({'error': 'Unauthorized'}), 403

    if not user.stripe_connect_account_id:
        return jsonify({'connected': False, 'payouts_enabled': False, 'account_id': None}), 200

    try:
        api_key = current_app.config.get('STRIPE_SECRET_KEY') or os.getenv('STRIPE_SECRET_KEY')
        if not api_key:
            return jsonify({'connected': True, 'payouts_enabled': bool(user.stripe_connect_onboarded), 'account_id': user.stripe_connect_account_id}), 200

        from app.utils.stripe_connect import get_connect_account_status
        status = get_connect_account_status(api_key, user.stripe_connect_account_id)
        payouts_enabled = bool(status.get('payouts_enabled'))
        if payouts_enabled != bool(user.stripe_connect_onboarded):
            user.stripe_connect_onboarded = payouts_enabled
            db.session.commit()
        return jsonify({
            'connected': True,
            'payouts_enabled': payouts_enabled,
            'details_submitted': bool(status.get('details_submitted')),
            'transfers_status': status.get('transfers_status'),
            'account_id': user.stripe_connect_account_id,
        }), 200
    except Exception as e:
        current_app.logger.warning(f"Stripe Connect status check error for staff {user.id}: {e}")
        return jsonify({
            'connected': True,
            'payouts_enabled': bool(user.stripe_connect_onboarded),
            'account_id': user.stripe_connect_account_id,
        }), 200
