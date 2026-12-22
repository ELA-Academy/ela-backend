from sqlalchemy import inspect, text
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def ensure_runtime_schema_updates():
    def add_column_if_missing(table_name, column_name, sql_definition):
        try:
            inspector = inspect(db.engine)
            existing_columns = {column['name'] for column in inspector.get_columns(table_name)}
            if column_name in existing_columns:
                return
            db.session.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {sql_definition}"))
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f"[Schema] Could not add {table_name}.{column_name}: {e}")

    def alter_column_type_if_needed(table_name, column_name, target_type_keyword):
        """Alter a column's type if it doesn't match the target type (e.g. VARCHAR -> TEXT)."""
        try:
            inspector = inspect(db.engine)
            columns = {col['name']: col for col in inspector.get_columns(table_name)}
            if column_name not in columns:
                return
            current_type = str(columns[column_name]['type']).upper()
            if target_type_keyword.upper() not in current_type:
                db.session.execute(text(f"ALTER TABLE {table_name} ALTER COLUMN {column_name} TYPE {target_type_keyword}"))
                db.session.commit()
                print(f"[Schema] Altered {table_name}.{column_name} to {target_type_keyword}")
        except Exception as e:
            db.session.rollback()
            print(f"[Schema] Could not alter {table_name}.{column_name}: {e}")

    inspector = inspect(db.engine)
    if inspector.has_table('super_admins'):
        add_column_if_missing('super_admins', 'is_active', 'BOOLEAN NOT NULL DEFAULT TRUE')
        add_column_if_missing('super_admins', 'notification_preferences', 'TEXT NULL')

    if inspector.has_table('parents'):
        add_column_if_missing('parents', 'password_hash', 'VARCHAR(200) NULL')
        add_column_if_missing('parents', 'is_active', 'BOOLEAN NOT NULL DEFAULT TRUE')
        add_column_if_missing('parents', 'sign_in_pin', "VARCHAR(10) NULL DEFAULT '2963'")

    if inspector.has_table('departments'):
        add_column_if_missing('departments', 'email', 'VARCHAR(150) NULL')

    if inspector.has_table('staff'):
        add_column_if_missing('staff', 'notification_preferences', 'TEXT NULL')
        add_column_if_missing('staff', 'role', "VARCHAR(50) NULL DEFAULT 'staff'")
        add_column_if_missing('staff', 'job_title', "VARCHAR(100) NULL DEFAULT 'Contractor'")
        add_column_if_missing('staff', 'worker_type', "VARCHAR(50) NULL DEFAULT 'Contractor'")
        add_column_if_missing('staff', 'hourly_rate', "FLOAT NULL DEFAULT 0.0")
        add_column_if_missing('staff', 'manager_name', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'work_email', "VARCHAR(120) NULL")
        add_column_if_missing('staff', 'country', "VARCHAR(100) NULL DEFAULT 'United States of America'")
        add_column_if_missing('staff', 'start_date', "VARCHAR(50) NULL")
        add_column_if_missing('staff', 'preferred_name', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'legal_name', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'pronouns', "VARCHAR(50) NULL")
        add_column_if_missing('staff', 'ssn_last4', "VARCHAR(10) NULL")
        add_column_if_missing('staff', 'birthday', "VARCHAR(50) NULL")
        add_column_if_missing('staff', 'personal_email', "VARCHAR(120) NULL")
        add_column_if_missing('staff', 'phone', "VARCHAR(50) NULL")
        add_column_if_missing('staff', 'address', "TEXT NULL")
        add_column_if_missing('staff', 'emergency_contact', "TEXT NULL")
        add_column_if_missing('staff', 'compensation_history', "TEXT NULL")
        add_column_if_missing('staff', 'payment_method', "VARCHAR(50) NULL DEFAULT 'Direct deposit'")
        add_column_if_missing('staff', 'bank_name', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'bank_account_last4', "VARCHAR(10) NULL")
        add_column_if_missing('staff', 'bank_routing', "VARCHAR(50) NULL")
        add_column_if_missing('staff', 'bank_account_type', "VARCHAR(50) NULL DEFAULT 'Checking'")
        add_column_if_missing('staff', 'worker_status', "VARCHAR(50) NULL DEFAULT 'Active'")
        add_column_if_missing('staff', 'receives_tips', "BOOLEAN NULL DEFAULT FALSE")
        add_column_if_missing('staff', 'supervisor_name', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'dismissed_effective_date', "VARCHAR(50) NULL")
        add_column_if_missing('staff', 'dismissal_reason', "TEXT NULL")
        add_column_if_missing('staff', 'checkin_schedule', "VARCHAR(50) NULL")
        add_column_if_missing('staff', 'expected_hours', "VARCHAR(50) NULL")
        add_column_if_missing('staff', 'substituting_pay', "FLOAT NULL")
        add_column_if_missing('staff', 'tutoring_pay', "FLOAT NULL")
        add_column_if_missing('staff', 'training_pay', "FLOAT NULL")
        add_column_if_missing('staff', 'us_holiday_bonuses', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'winter_break_bonuses', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'spring_break_bonuses', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'stripe_connect_account_id', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'stripe_connect_onboarded', "BOOLEAN NULL DEFAULT FALSE")
        add_column_if_missing('staff', 'stripe_external_bank_id', "VARCHAR(100) NULL")
        add_column_if_missing('staff', 'bank_account_holder_name', "VARCHAR(120) NULL")

    if inspector.has_table('hr_documents'):
        add_column_if_missing('hr_documents', 'file_path', 'VARCHAR(500) NULL')
        add_column_if_missing('hr_documents', 'document_scope', "VARCHAR(30) NOT NULL DEFAULT 'team'")
        add_column_if_missing('hr_documents', 'target_hire_types', 'TEXT NULL')
        add_column_if_missing('hr_documents', 'admin_field_values', 'TEXT NULL')

    if inspector.has_table('staff_document_assignments'):
        add_column_if_missing('staff_document_assignments', 'public_id', 'VARCHAR(16) NULL')
        try:
            import secrets as _sec
            from app.models.payroll_models import StaffDocumentAssignment
            missing_pids = StaffDocumentAssignment.query.filter(
                (StaffDocumentAssignment.public_id == None) | (StaffDocumentAssignment.public_id == '')
            ).all()
            if missing_pids:
                for rec in missing_pids:
                    rec.public_id = _sec.token_hex(8)
                db.session.commit()
        except Exception:
            db.session.rollback()

    if inspector.has_table('time_tracking_settings'):
        add_column_if_missing('time_tracking_settings', 'last_synced_start', 'DATE NULL')
        add_column_if_missing('time_tracking_settings', 'last_synced_end', 'DATE NULL')

    if inspector.has_table('payroll_payment_items'):
        add_column_if_missing('payroll_payment_items', 'employee_taxes', 'FLOAT NOT NULL DEFAULT 0')
        add_column_if_missing('payroll_payment_items', 'company_taxes', 'FLOAT NOT NULL DEFAULT 0')
        add_column_if_missing('payroll_payment_items', 'stripe_transfer_id', 'VARCHAR(100) NULL')
        add_column_if_missing('payroll_payment_items', 'payout_status', "VARCHAR(40) NOT NULL DEFAULT 'recorded'")
        add_column_if_missing('payroll_payment_items', 'payout_error', 'TEXT NULL')
        add_column_if_missing('payroll_payment_items', 'flat_amount', 'FLOAT NOT NULL DEFAULT 0')
        add_column_if_missing('payroll_payment_items', 'tips', 'FLOAT NOT NULL DEFAULT 0')
        add_column_if_missing('payroll_payment_items', 'cash_tips', 'FLOAT NOT NULL DEFAULT 0')
        add_column_if_missing('payroll_payment_items', 'invoices_json', 'TEXT NULL')

    if inspector.has_table('conversations'):
        add_column_if_missing('conversations', 'conversation_type', "VARCHAR(50) NOT NULL DEFAULT 'direct'")
        add_column_if_missing('conversations', 'name', 'VARCHAR(150) NULL')
        add_column_if_missing('conversations', 'department_id', 'INTEGER NULL')

    if inspector.has_table('boards'):
        add_column_if_missing('boards', 'public_id', 'VARCHAR(50) NULL')
        add_column_if_missing('boards', 'is_private', 'BOOLEAN NOT NULL DEFAULT FALSE')
        add_column_if_missing('boards', 'custom_statuses', 'TEXT NULL')
        add_column_if_missing('boards', 'color', 'VARCHAR(50) NULL')
        add_column_if_missing('boards', 'icon', 'VARCHAR(50) NULL')
        add_column_if_missing('boards', 'is_template', 'BOOLEAN NOT NULL DEFAULT FALSE')
        add_column_if_missing('boards', 'is_archived', 'BOOLEAN NOT NULL DEFAULT FALSE')
        add_column_if_missing('boards', 'status', "VARCHAR(50) NOT NULL DEFAULT 'Not Started'")
        add_column_if_missing('boards', 'priority', "VARCHAR(50) NOT NULL DEFAULT 'Normal'")
        add_column_if_missing('boards', 'category', 'VARCHAR(100) NULL')
        add_column_if_missing('boards', 'budget_amount', 'FLOAT NULL')
        add_column_if_missing('boards', 'view_settings', 'TEXT NULL')
        add_column_if_missing('boards', 'is_personal', 'BOOLEAN NOT NULL DEFAULT FALSE')
        add_column_if_missing('boards', 'owner_staff_id', 'INTEGER NULL')
        add_column_if_missing('boards', 'owner_super_admin_id', 'INTEGER NULL')

    if inspector.has_table('board_custom_fields'):
        add_column_if_missing('board_custom_fields', 'position', 'INTEGER NOT NULL DEFAULT 0')

    if inspector.has_table('calendar_events'):
        add_column_if_missing('calendar_events', 'reminder_sent', 'BOOLEAN NOT NULL DEFAULT FALSE')

    if inspector.has_table('board_tasks'):
        add_column_if_missing('board_tasks', 'start_date', 'DATE NULL')
        add_column_if_missing('board_tasks', 'category', 'VARCHAR(100) NULL')
        add_column_if_missing('board_tasks', 'recurring_settings', 'VARCHAR(255) NULL')
        add_column_if_missing('board_tasks', 'dependency_task_id', 'INTEGER NULL')
        add_column_if_missing('board_tasks', 'parent_task_id', 'INTEGER NULL')
        add_column_if_missing('board_tasks', 'tags', 'TEXT NULL')
        add_column_if_missing('board_tasks', 'description_html', 'TEXT NULL')
        add_column_if_missing('board_tasks', 'time_estimate_minutes', 'INTEGER NULL')
        add_column_if_missing('board_tasks', 'due_date_reminder_sent', 'BOOLEAN NOT NULL DEFAULT FALSE')
        add_column_if_missing('board_tasks', 'submitter_email', 'VARCHAR(150) NULL')
        # Migrate notes from VARCHAR(500) to TEXT for long form submission content
        alter_column_type_if_needed('board_tasks', 'notes', 'TEXT')

    if inspector.has_table('task_update_replies'):
        add_column_if_missing('task_update_replies', 'reply_to_name', 'VARCHAR(100) NULL')

    if inspector.has_table('task_time_entries'):
        add_column_if_missing('task_time_entries', 'is_billable', 'BOOLEAN NOT NULL DEFAULT FALSE')

    if inspector.has_table('messages'):
        add_column_if_missing('messages', 'file_path', 'VARCHAR(500) NULL')
        add_column_if_missing('messages', 'filename', 'VARCHAR(255) NULL')
        add_column_if_missing('messages', 'reply_to_message_id', 'INTEGER NULL')
        add_column_if_missing('messages', 'is_edited', 'BOOLEAN NOT NULL DEFAULT FALSE')

    if inspector.has_table('workspace_docs'):
        add_column_if_missing('workspace_docs', 'is_public', 'BOOLEAN NOT NULL DEFAULT TRUE')
        add_column_if_missing('workspace_docs', 'shared_user_ids', 'TEXT NULL')
        add_column_if_missing('workspace_docs', 'shared_dept_ids', 'TEXT NULL')

    if inspector.has_table('conversation_participants'):
        add_column_if_missing('conversation_participants', 'is_following', 'BOOLEAN NOT NULL DEFAULT TRUE')

    if inspector.has_table('board_form_configs'):
        add_column_if_missing('board_form_configs', 'uuid', 'VARCHAR(64) NULL')
        add_column_if_missing('board_form_configs', 'header_image_url', 'VARCHAR(500) NULL')
        add_column_if_missing('board_form_configs', 'creator_staff_id', 'INTEGER NULL')
        add_column_if_missing('board_form_configs', 'creator_super_admin_id', 'INTEGER NULL')
        add_column_if_missing('board_form_configs', 'target_department_id', 'INTEGER NULL')
        try:
            from app.models.board_model_extensions import BoardFormConfig
            import uuid
            missing_uuids = BoardFormConfig.query.filter((BoardFormConfig.uuid == None) | (BoardFormConfig.uuid == '')).all()
            if missing_uuids:
                for item in missing_uuids:
                    item.uuid = str(uuid.uuid4())
                db.session.commit()
        except Exception:
            db.session.rollback()

    if inspector.has_table('board_task_assignees'):
        add_column_if_missing('board_task_assignees', 'department_id', 'INTEGER NULL')

    if inspector.has_table('payments'):
        add_column_if_missing('payments', 'stripe_payment_intent_id', 'VARCHAR(100) NULL')
        add_column_if_missing('payments', 'stripe_charge_id', 'VARCHAR(100) NULL')
        add_column_if_missing('payments', 'idempotency_key', 'VARCHAR(100) NULL')
        add_column_if_missing('payments', 'is_refunded', 'BOOLEAN NOT NULL DEFAULT FALSE')
        add_column_if_missing('payments', 'refund_amount', 'FLOAT NOT NULL DEFAULT 0.0')

    if inspector.has_table('parent_payment_methods'):
        add_column_if_missing('parent_payment_methods', 'stripe_payment_method_id', 'VARCHAR(100) NULL')

    if inspector.has_table('parents'):
        add_column_if_missing('parents', 'stripe_customer_id', 'VARCHAR(100) NULL')

    if inspector.has_table('students'):
        add_column_if_missing('students', 'notes', 'TEXT NULL')

    # Performance indexes for high-volume board lists (390+ tasks) & custom-field search
    perf_indexes = [
        ("idx_board_groups_board_id", "board_groups", "board_id"),
        ("idx_board_tasks_group_id", "board_tasks", "group_id"),
        ("idx_board_tasks_parent_task_id", "board_tasks", "parent_task_id"),
        ("idx_task_cf_values_task_id", "task_custom_field_values", "task_id"),
        ("idx_task_cf_values_field_id", "task_custom_field_values", "field_id"),
        ("idx_board_task_assignees_task_id", "board_task_assignees", "task_id"),
        ("idx_task_updates_task_id", "task_updates", "task_id"),
    ]
    for idx_name, tbl_name, col_name in perf_indexes:
        try:
            if inspector.has_table(tbl_name):
                db.session.execute(text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl_name} ({col_name})"))
                db.session.commit()
        except Exception:
            db.session.rollback()

def init_db(app):
    """Initialize the SQLAlchemy database with the Flask app."""
    db.init_app(app)

    # Import models here to ensure they're registered before creating tables
    with app.app_context():
        from app.models.super_admin_model import SuperAdmin
        from app.models.login_otp_model import LoginOTP, RememberedDevice
        from app.models.used_token_model import UsedToken
        from app.models.department_model import Department
        from app.models.staff_model import Staff
        from app.models.lead_model import Lead, LeadStudent, LeadParent
        from app.models.task_model import Task
        from app.models.student_model import Student, Parent, ParentPaymentMethod
        from app.models.activity_log_model import ActivityLog
        from app.models.notification_model import Notification, PendingEmailNotification
        from app.models.conversation_model import Conversation, Message, ConversationParticipant, MessageReaction
        from app.models.push_subscription_model import PushSubscription
        from app.models.enrollment_form_model import EnrollmentForm
        from app.models.enrollment_submission_model import EnrollmentSubmission
        from app.models.financial_model import (
            StudentFinancialAccount, PresetChargeItem, Invoice, 
            InvoiceItem, Payment, Credit, BillingPlan, Subscription,
            PresetDiscount, FinancialAuditLog, ProcessedStripeEvent
        )
        from app.models.subsidy_model import Subsidy
        from app.models.message_log_model import MessageLog
        from app.models.subsidy_transaction_model import SubsidyTransaction, SubsidyPaymentDistribution
        
        # Workspace Collaboration Models
        from app.models.board_model import Board, BoardAccessMember, BoardGroup, BoardTask, CalendarEvent, TaskTimeEntry, WorkspaceDoc, WorkspaceDocComment, WorkspaceDocTemplate, BoardMilestone
        from app.models.task_update_model import TaskUpdate, TaskUpdateReply, TaskUpdateLike, CommentReaction
        from app.models.announcement_model import Announcement
        from app.models.board_model_extensions import (
            BoardCustomField, TaskCustomFieldValue,
            BoardFormConfig, BoardFormResponse,
            WorkspaceDocumentFolder, WorkspaceDocumentFile, WorkspaceDocumentFileVersion
        )
        from app.models.notification_request_model import NotificationRequest, UserNotificationPreference
        from app.models.overview_card_model import OverviewCard, SpaceBookmark
        from app.models.generated_report_model import GeneratedReport
        from app.models.student_document_model import StudentDocument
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
        
        try:
            db.create_all()
        except Exception as e:
            print(f"[InitDB] create_all warning: {e}")

        try:
            ensure_runtime_schema_updates()
        except Exception as e:
            print(f"[InitDB] ensure_runtime_schema_updates warning: {e}")
