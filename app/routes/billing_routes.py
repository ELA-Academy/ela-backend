import os
from flask import Blueprint, jsonify, request, send_file, current_app
from flask_jwt_extended import jwt_required, get_jwt
from app.models import db
from app.models.staff_model import Staff
from app.models.super_admin_model import SuperAdmin
from app.models.student_model import Student
from app.models.financial_model import StudentFinancialAccount, Invoice, InvoiceItem, Payment, Credit, BillingPlan, Subscription, PresetChargeItem, PresetDiscount
from app.models.activity_log_model import log_activity
from app.models.subsidy_transaction_model import SubsidyTransaction
from sqlalchemy import func
from datetime import datetime, date
from dateutil.relativedelta import relativedelta

billing_bp = Blueprint('billing', __name__)

def get_actor():
    claims = get_jwt()
    email = claims.get('sub')
    if claims.get('role') == 'superadmin':
        return SuperAdmin.query.filter_by(email=email).first()
    return Staff.query.filter_by(email=email).first()

def get_actor_display_name(actor):
    if not actor:
        return "System"
    if hasattr(actor, 'first_name') and hasattr(actor, 'last_name') and actor.first_name:
        return f"{actor.first_name} {actor.last_name}"
    if hasattr(actor, 'name') and actor.name:
        return actor.name
    if hasattr(actor, 'email') and actor.email:
        return actor.email
    return str(actor)

# === Recurring Plan Endpoints ===

@billing_bp.route('/plans', methods=['GET'])
@jwt_required()
def get_billing_plans():
    plans = BillingPlan.query.filter_by(is_active=True).order_by(BillingPlan.name).all()
    return jsonify([p.to_dict() for p in plans]), 200

@billing_bp.route('/plans', methods=['POST'])
@jwt_required()
def create_billing_plan():
    actor = get_actor()
    data = request.get_json()
    name = data.get('name')
    items_json = data.get('items_json')

    if not name or not items_json:
        return jsonify({"error": "Plan name and items are required."}), 400
    
    plan = BillingPlan.query.filter_by(name=name).first()
    
    if plan:
        plan.items_json = items_json
        log_activity(actor, f"Updated billing plan template: '{plan.name}'", plan)
    else:
        plan = BillingPlan(name=name, items_json=items_json)
        db.session.add(plan)
        log_activity(actor, f"Created billing plan template: '{plan.name}'", plan)
        
    db.session.commit()
    return jsonify(plan.to_dict()), 201

# === Preset Items CRUD ===

@billing_bp.route('/preset-items', methods=['GET'])
@jwt_required()
def get_preset_items():
    items = PresetChargeItem.query.filter_by(is_active=True).order_by(PresetChargeItem.description).all()
    return jsonify([i.to_dict() for i in items]), 200

@billing_bp.route('/preset-items', methods=['POST'])
@jwt_required()
def create_preset_item():
    actor = get_actor()
    data = request.get_json()
    if not data.get('description') or 'amount' not in data:
        return jsonify({"error": "Description and amount are required."}), 400
    
    new_item = PresetChargeItem(
        description=data['description'],
        amount=float(data['amount'])
    )
    db.session.add(new_item)
    log_activity(actor, f"Created preset charge: '{new_item.description}'", new_item)
    db.session.commit()
    return jsonify(new_item.to_dict()), 201

@billing_bp.route('/preset-items/<int:item_id>', methods=['PUT'])
@jwt_required()
def update_preset_item(item_id):
    actor = get_actor()
    item = PresetChargeItem.query.get_or_404(item_id)
    data = request.get_json()
    
    item.description = data.get('description', item.description)
    item.amount = float(data.get('amount', item.amount))
    item.is_active = data.get('is_active', item.is_active)
    
    log_activity(actor, f"Updated preset charge: '{item.description}'", item)
    db.session.commit()
    return jsonify(item.to_dict()), 200

@billing_bp.route('/preset-items/<int:item_id>', methods=['DELETE'])
@jwt_required()
def delete_preset_item(item_id):
    actor = get_actor()
    item = PresetChargeItem.query.get_or_404(item_id)
    
    log_activity(actor, f"Deleted preset charge: '{item.description}'", item)
    db.session.delete(item)
    db.session.commit()
    return jsonify({"message": "Preset item deleted successfully."}), 200

# === Preset Discounts CRUD ===

@billing_bp.route('/discounts', methods=['GET'])
@jwt_required()
def get_preset_discounts():
    discounts = PresetDiscount.query.filter_by(is_active=True).order_by(PresetDiscount.description).all()
    return jsonify([d.to_dict() for d in discounts]), 200

@billing_bp.route('/discounts', methods=['POST'])
@jwt_required()
def create_preset_discount():
    actor = get_actor()
    data = request.get_json()
    if not data.get('description'):
        return jsonify({"error": "Description is required."}), 400
    
    new_discount = PresetDiscount(description=data['description'])
    db.session.add(new_discount)
    log_activity(actor, f"Created preset discount: '{new_discount.description}'", new_discount)
    db.session.commit()
    return jsonify(new_discount.to_dict()), 201

@billing_bp.route('/discounts/<int:discount_id>', methods=['PUT'])
@jwt_required()
def update_preset_discount(discount_id):
    actor = get_actor()
    discount = PresetDiscount.query.get_or_404(discount_id)
    data = request.get_json()
    
    discount.description = data.get('description', discount.description)
    discount.is_active = data.get('is_active', discount.is_active)
    
    log_activity(actor, f"Updated preset discount: '{discount.description}'", discount)
    db.session.commit()
    return jsonify(discount.to_dict()), 200

@billing_bp.route('/discounts/<int:discount_id>', methods=['DELETE'])
@jwt_required()
def delete_preset_discount(discount_id):
    actor = get_actor()
    discount = PresetDiscount.query.get_or_404(discount_id)
    
    log_activity(actor, f"Deleted preset discount: '{discount.description}'", discount)
    db.session.delete(discount)
    db.session.commit()
    return jsonify({"message": "Preset discount deleted successfully."}), 200

@billing_bp.route('/subscriptions', methods=['GET'])
@jwt_required()
def get_subscriptions():
    subs = Subscription.query.filter_by(status='Active').all()
    return jsonify([s.to_dict() for s in subs]), 200

@billing_bp.route('/subscriptions', methods=['POST'])
@jwt_required()
def create_subscriptions():
    actor = get_actor()
    data = request.get_json()
    student_ids = data.get('student_ids', [])
    plan_data = data.get('plan_data', {})
    if not all([student_ids, plan_data]):
        return jsonify({"error": "Student IDs and plan data are required."}), 400

    def parse_iso_date(dt_str):
        if not dt_str:
            return None
        dt_str = dt_str.replace('Z', '')
        for fmt in ('%Y-%m-%dT%H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d'):
            try:
                return datetime.strptime(dt_str, fmt).date()
            except ValueError:
                pass
        return date.today()

    start_date = parse_iso_date(plan_data.get('start_date')) or date.today()
    end_date = parse_iso_date(plan_data.get('end_date'))
    cycle = plan_data.get('cycle', 'Monthly')
    cycle_clean = cycle.lower().replace('-', '').replace(' ', '')
    
    for student_id in student_ids:
        student = Student.query.get(student_id)
        if not student or not student.financial_account: continue

        # Calculate the first invoice date based on cycle
        invoice_day = int(plan_data.get('invoice_generation_day', 1))
        if cycle_clean == 'weekly':
            next_invoice_date = start_date + relativedelta(weeks=1)
        elif cycle_clean == 'biweekly':
            next_invoice_date = start_date + relativedelta(weeks=2)
        elif cycle_clean == 'quarterly':
            try:
                next_invoice_date = start_date.replace(day=invoice_day)
            except ValueError:
                next_invoice_date = start_date
            if start_date.day > invoice_day:
                next_invoice_date += relativedelta(months=3)
        else: # Monthly
            try:
                next_invoice_date = start_date.replace(day=invoice_day)
            except ValueError:
                next_invoice_date = start_date
            if start_date.day > invoice_day:
                next_invoice_date += relativedelta(months=1)

        sub = Subscription(
            account_id=student.financial_account.id,
            plan_name=plan_data.get('plan_name', 'Tuition Plan'),
            cycle=cycle,
            start_date=start_date,
            end_date=end_date,
            invoice_generation_day=invoice_day,
            due_day=int(plan_data.get('due_day', 15)),
            next_invoice_date=next_invoice_date,
            items_json=plan_data.get('items_json', [])
        )
        db.session.add(sub)
    
    log_activity(actor, f"Created recurring plan '{plan_data.get('plan_name')}' ({cycle}) for {len(student_ids)} student(s)")
    db.session.commit()
    return jsonify({"message": "Recurring plans created successfully."}), 201


def _parse_flex_date(val):
    if not val:
        return None
    if isinstance(val, (date, datetime)):
        return val if isinstance(val, date) else val.date()
    s = str(val).split('T')[0].strip()
    for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%d/%m/%Y', '%B %d, %Y', '%d %B, %Y'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


@billing_bp.route('/subscriptions/<int:sub_id>', methods=['PUT'])
@jwt_required()
def update_subscription(sub_id):
    actor = get_actor()
    sub = Subscription.query.get_or_404(sub_id)
    data = request.get_json() or {}

    if 'plan_name' in data and data['plan_name']:
        sub.plan_name = data['plan_name'].strip()
    if 'status' in data and data['status']:
        sub.status = data['status'].strip()
    if 'cycle' in data and data['cycle']:
        sub.cycle = data['cycle'].strip()
    if 'start_date' in data:
        sd = _parse_flex_date(data['start_date'])
        if sd:
            sub.start_date = sd
    if 'end_date' in data:
        sub.end_date = _parse_flex_date(data['end_date'])
    
    # Handle schedule preset
    schedule_preset = data.get('schedule_preset')
    if schedule_preset == '1st':
        sub.due_day = 1
        sub.invoice_generation_day = 26
    elif schedule_preset == '15th':
        sub.due_day = 15
        sub.invoice_generation_day = 10
    else:
        if 'due_day' in data and data['due_day'] is not None:
            sub.due_day = int(data['due_day'])
        if 'invoice_generation_day' in data and data['invoice_generation_day'] is not None:
            sub.invoice_generation_day = int(data['invoice_generation_day'])

    if 'next_invoice_date' in data:
        nid = _parse_flex_date(data['next_invoice_date'])
        if nid:
            sub.next_invoice_date = nid

    if 'items_json' in data and isinstance(data['items_json'], list):
        from sqlalchemy.orm.attributes import flag_modified
        cleaned_items = []
        for raw_item in data['items_json']:
            if not isinstance(raw_item, dict):
                continue
            desc = str(raw_item.get('description') or '').strip()
            raw_amt = raw_item.get('amount') if raw_item.get('amount') is not None else raw_item.get('value', 0)
            try:
                amt = round(float(raw_amt or 0), 2)
            except (TypeError, ValueError):
                amt = 0.0
            if not desc and amt == 0:
                continue
            item_obj = {
                'description': desc or 'Tuition Item',
                'amount': amt,
            }
            if raw_item.get('type'):
                item_obj['type'] = str(raw_item['type']).strip()
            if raw_item.get('subsidy_id'):
                item_obj['subsidy_id'] = raw_item['subsidy_id']
            cleaned_items.append(item_obj)
        sub.items_json = cleaned_items
        flag_modified(sub, 'items_json')

    db.session.commit()
    log_activity(actor, f"Updated recurring plan '{sub.plan_name}' (ID: {sub.id})")
    return jsonify({"message": "Recurring plan updated successfully.", "subscription": sub.to_dict()}), 200


@billing_bp.route('/subscriptions/bulk-update', methods=['POST'])
@jwt_required()
def bulk_update_subscriptions():
    actor = get_actor()
    data = request.get_json() or {}
    sub_ids = data.get('subscription_ids', [])
    if not sub_ids:
        return jsonify({"error": "No subscription IDs provided for bulk update."}), 400

    schedule_preset = data.get('schedule_preset')
    due_day = data.get('due_day')
    invoice_generation_day = data.get('invoice_generation_day')

    if schedule_preset == '1st':
        due_day = 1
        invoice_generation_day = 26
    elif schedule_preset == '15th':
        due_day = 15
        invoice_generation_day = 10

    next_invoice_date = _parse_flex_date(data.get('next_invoice_date'))
    start_date = _parse_flex_date(data.get('start_date'))
    update_end_date = data.get('update_end_date', False)
    end_date = _parse_flex_date(data.get('end_date'))
    status = data.get('status')
    plan_name = data.get('plan_name')
    cycle = data.get('cycle')

    subs = Subscription.query.filter(Subscription.id.in_(sub_ids)).all()
    updated_count = 0

    for sub in subs:
        if due_day is not None:
            sub.due_day = int(due_day)
        if invoice_generation_day is not None:
            sub.invoice_generation_day = int(invoice_generation_day)
        if next_invoice_date is not None:
            sub.next_invoice_date = next_invoice_date
        if start_date is not None:
            sub.start_date = start_date
        if update_end_date:
            sub.end_date = end_date
        if status:
            sub.status = status
        if plan_name:
            sub.plan_name = plan_name
        if cycle:
            sub.cycle = cycle
        updated_count += 1

    db.session.commit()
    log_activity(actor, f"Bulk updated dates/schedule for {updated_count} recurring plan(s)")
    return jsonify({
        "message": f"Successfully updated {updated_count} recurring plan(s).",
        "updated_count": updated_count
    }), 200


@billing_bp.route('/subscriptions/<int:sub_id>', methods=['DELETE'])
@jwt_required()
def delete_subscription(sub_id):
    actor = get_actor()
    sub = Subscription.query.get_or_404(sub_id)
    plan_name = sub.plan_name
    db.session.delete(sub)
    db.session.commit()
    log_activity(actor, f"Deleted recurring plan '{plan_name}' (ID: {sub_id})")
    return jsonify({"message": "Recurring plan deleted successfully."}), 200


@billing_bp.route('/subscriptions/bulk-delete', methods=['POST'])
@jwt_required()
def bulk_delete_subscriptions():
    actor = get_actor()
    data = request.get_json() or {}
    sub_ids = data.get('subscription_ids', [])
    if not sub_ids:
        return jsonify({"error": "No subscription IDs provided for bulk deletion."}), 400

    deleted_count = Subscription.query.filter(Subscription.id.in_(sub_ids)).delete(synchronize_session=False)
    db.session.commit()
    log_activity(actor, f"Bulk deleted {deleted_count} recurring plan(s)")
    return jsonify({
        "message": f"Successfully deleted {deleted_count} recurring plan(s).",
        "deleted_count": deleted_count
    }), 200


def log_financial_event(account_id, transaction_type, transaction_id, action, amount, status, actor_name, description):
    try:
        from app.models.financial_model import FinancialAuditLog
        log = FinancialAuditLog(
            account_id=account_id,
            transaction_type=transaction_type,
            transaction_id=str(transaction_id) if transaction_id else None,
            action=action,
            amount=float(amount),
            status=status,
            actor_name=actor_name,
            description=description
        )
        db.session.add(log)
    except Exception as e:
        print(f"[FinancialAuditLog] Error logging event: {e}")


@billing_bp.route('/accounts/<int:student_id>/parent-payment-methods', methods=['GET'])
@jwt_required()
def get_student_parent_payment_methods(student_id):
    student = Student.query.get_or_404(student_id)
    methods = []
    for parent in student.parents:
        for pm in parent.payment_methods:
            m_dict = pm.to_dict()
            m_dict['parent_name'] = f"{parent.first_name} {parent.last_name}"
            methods.append(m_dict)
    return jsonify(methods), 200

@billing_bp.route('/accounts/<int:student_id>/invoices', methods=['POST'])
@jwt_required()
def create_invoice(student_id):
    try:
        actor = get_actor()
        student = Student.query.get_or_404(student_id)
        account = student.financial_account
        if not account:
            return jsonify({"error": "Financial account not found for this student."}), 404
            
        data = request.get_json() or {}
        items = data.get('items', [])
        if not items:
            return jsonify({"error": "Invoice must have at least one item."}), 400

        due_date_val = None
        if data.get('due_date'):
            try:
                due_date_val = datetime.strptime(data['due_date'], '%Y-%m-%d').date()
            except Exception:
                try:
                    due_date_val = datetime.fromisoformat(str(data['due_date']).replace('Z', '')).date()
                except Exception:
                    due_date_val = date.today()

        new_invoice = Invoice(
            account_id=account.id,
            status=data.get('status', 'Draft'),
            due_date=due_date_val
        )
        
        for item in items:
            desc = (item.get('description') or 'Invoice Item').strip()
            amt = float(item.get('amount') or 0.0)
            subsidy_id = item.get('subsidy_id')

            new_item = InvoiceItem(
                description=desc, 
                amount=amt,
                subsidy_id=subsidy_id
            )
            if subsidy_id:
                subsidy_invoice_transaction = SubsidyTransaction(
                    subsidy_id=subsidy_id,
                    transaction_type='Invoice',
                    amount=-amt,
                    transaction_date=new_invoice.due_date or date.today(),
                    notes=f"Applied to invoice for {student.first_name} {student.last_name}"
                )
                db.session.add(subsidy_invoice_transaction)

            new_invoice.items.append(new_item)
        
        db.session.add(new_invoice)
        db.session.flush() # Ensure new_invoice.id is assigned before logging

        # Auto-settlement check: If student account has unallocated excess payments / credits, settle this invoice
        total_invoiced_existing = db.session.query(func.sum(InvoiceItem.amount)).join(Invoice).filter(Invoice.account_id == account.id, Invoice.id != new_invoice.id, Invoice.status != 'Void').scalar() or 0.0
        total_paid_existing = db.session.query(func.sum(Payment.amount)).filter(Payment.account_id == account.id, Payment.status == 'Success').scalar() or 0.0
        total_credited_existing = db.session.query(func.sum(Credit.amount)).filter(Credit.account_id == account.id).scalar() or 0.0
        
        available_unallocated = (total_paid_existing + total_credited_existing) - total_invoiced_existing
        if available_unallocated >= new_invoice.total_amount:
            new_invoice.status = 'Paid'

        log_activity(actor, f"Created invoice for {student.first_name} {student.last_name}", new_invoice)
        actor_name = get_actor_display_name(actor)
        log_financial_event(
            account.id, 'Invoice', new_invoice.id, 'Create', new_invoice.total_amount, 
            new_invoice.status if new_invoice.status in ['Paid', 'Sent'] else 'Pending', actor_name, 
            f"Invoice created with status {new_invoice.status}"
        )
        db.session.commit()

        # Send email notification to parent if invoice status is 'Sent'
        if new_invoice.status == 'Sent' and student.parents:
            parent_emails = [p.email for p in student.parents if p.email]
            if parent_emails:
                try:
                    from app.utils.notifications import send_email_in_background
                    send_email_in_background(
                        subject=f"New Invoice Billed - Exceptional Learning and Arts Academy",
                        recipients=parent_emails,
                        template_data={
                            "message": f"Hello,\n\nA new invoice of ${new_invoice.total_amount:.2f} due on {new_invoice.due_date} has been posted for {student.first_name} {student.last_name}.\n\nYou can review and pay your invoice anytime on your Parent Dashboard."
                        }
                    )
                except Exception as ex:
                    print(f"Failed to send parent invoice email: {ex}")

        return jsonify(new_invoice.to_dict()), 201
    except Exception as e:
        db.session.rollback()
        print(f"[create_invoice ERROR] {e}")
        return jsonify({"error": f"Failed to save invoice: {str(e)}"}), 500

@billing_bp.route('/accounts/<int:student_id>/payments', methods=['POST'])
@jwt_required()
def receive_payment(student_id):
    actor = get_actor()
    student = Student.query.get_or_404(student_id)
    account = student.financial_account
    if not account: return jsonify({"error": "Financial account not found."}), 404
    data = request.get_json()
    amount = data.get('amount')
    if not amount or float(amount) <= 0: return jsonify({"error": "Invalid payment amount."}), 400

    new_payment = Payment(
        account_id=account.id, 
        invoice_id=data.get('invoice_id'), 
        amount=float(amount), 
        method=data.get('method', 'Cash'), 
        notes=data.get('notes'), 
        transaction_date=datetime.utcnow()
    )
    db.session.add(new_payment)
    db.session.flush()

    if data.get('invoice_id'):
        invoice = Invoice.query.get(data.get('invoice_id'))
        if invoice:
            total_paid_for_invoice = db.session.query(func.sum(Payment.amount)).filter(Payment.invoice_id == invoice.id, Payment.status == 'Success').scalar() or 0.0
            if total_paid_for_invoice >= invoice.total_amount:
                invoice.status = 'Paid'
    else:
        # Auto-apply payment to open unpaid invoices for this student
        open_invoices = Invoice.query.filter(
            Invoice.account_id == account.id,
            Invoice.status.in_(['Draft', 'Sent', 'Overdue', 'Action Required'])
        ).order_by(Invoice.created_at.asc()).all()

        unallocated = float(amount)
        for inv in open_invoices:
            if unallocated <= 0:
                break
            paid_so_far = db.session.query(func.sum(Payment.amount)).filter(Payment.invoice_id == inv.id, Payment.status == 'Success').scalar() or 0.0
            due_amount = max(0.0, inv.total_amount - paid_so_far)
            if due_amount > 0:
                if unallocated >= due_amount:
                    inv.status = 'Paid'
                    unallocated -= due_amount
                    if not new_payment.invoice_id:
                        new_payment.invoice_id = inv.id
                else:
                    unallocated = 0.0

    log_activity(actor, f"Recorded payment of ${amount} for {student.first_name} {student.last_name}", new_payment)
    actor_name = get_actor_display_name(actor)
    log_financial_event(
        account.id, 'Payment', new_payment.id, 'Receive', new_payment.amount, 
        new_payment.status, actor_name, f"Payment recorded via {new_payment.method}"
    )
    db.session.commit()
    return jsonify(new_payment.to_dict()), 201

@billing_bp.route('/accounts/<int:student_id>/charge-saved-card', methods=['POST'])
@jwt_required()
def charge_saved_card(student_id):
    """
    Charges a student's parent's saved Stripe payment method off-session.
    Explicitly handles 3DS authentication_required without silent failure.
    """
    import uuid
    from app.services import stripe_service
    from app.models.student_model import ParentPaymentMethod
    from app.models.notification_model import Notification

    actor = get_actor()
    student = Student.query.get_or_404(student_id)
    account = student.financial_account
    if not account:
        return jsonify({"error": "Financial account not found."}), 404

    data = request.get_json() or {}
    invoice_id = data.get('invoice_id')
    payment_method_id = data.get('payment_method_id')
    idempotency_key = request.headers.get('Idempotency-Key') or data.get('idempotency_key') or f"admin_charge_{student.id}_{uuid.uuid4()}"

    # Verify Invoice
    inv = None
    if invoice_id:
        inv = Invoice.query.filter_by(id=invoice_id, account_id=account.id).first()
        if not inv:
            return jsonify({"error": "Invoice not found."}), 404
        total_paid_inv = db.session.query(func.sum(Payment.amount)).filter_by(invoice_id=inv.id, status='Success').scalar() or 0.0
        remaining_due = max(0.0, inv.total_amount - total_paid_inv)
        if remaining_due <= 0:
            return jsonify({"error": "Invoice is already paid in full."}), 400
        charge_amount = remaining_due
    else:
        charge_amount = float(data.get('amount', 0))
        if charge_amount <= 0:
            return jsonify({"error": "Invalid charge amount."}), 400

    # Resolve parent & payment method
    parent = None
    pm_record = None
    if payment_method_id:
        pm_record = ParentPaymentMethod.query.get(payment_method_id)
        if pm_record:
            parent = pm_record.parent
    elif student.parents:
        parent = student.parents[0]
        pm_record = parent.payment_methods.filter_by(is_default=True).first() or parent.payment_methods.first()

    if not parent or not pm_record or not pm_record.stripe_payment_method_id:
        return jsonify({"error": "No saved Stripe payment method found on file for this student."}), 400

    amount_cents = int(round(charge_amount * 100))
    customer_id = stripe_service.get_or_create_stripe_customer(parent)

    metadata = {
        "student_id": str(student.id),
        "invoice_id": str(invoice_id) if invoice_id else "",
        "parent_id": str(parent.id),
        "initiated_by_staff": str(actor.id if actor else "admin")
    }

    try:
        intent = stripe_service.create_payment_intent(
            amount_in_cents=amount_cents,
            customer_id=customer_id,
            payment_method_id=pm_record.stripe_payment_method_id,
            description=f"Tuition charge for {student.first_name} {student.last_name}",
            metadata=metadata,
            idempotency_key=idempotency_key,
            off_session=True,
            confirm=True
        )

        # Handle CardError / authentication_required
        if isinstance(intent, dict) and intent.get("error"):
            if intent.get("code") == "authentication_required" or intent.get("decline_code") == "authentication_required":
                if inv:
                    inv.status = 'Action Required'
                # Notify parent to complete 3DS
                try:
                    notif = Notification(
                        recipient_role="parent",
                        recipient_id=parent.id,
                        title="Payment Action Required",
                        message=f"A charge of ${charge_amount:.2f} for {student.first_name} requires your card confirmation. Please log into the Parent Portal to complete.",
                        notification_type="payment_action_required"
                    )
                    db.session.add(notif)
                except Exception as ne:
                    print(f"Failed to create notification: {ne}")

                db.session.commit()
                return jsonify({
                    "status": "requires_action",
                    "error": "Card requires 3D Secure / customer authentication. Parent has been notified to complete payment in portal."
                }), 402

            return jsonify({"error": intent.get("message", "Charge declined by bank.")}), 400

        if intent.status == 'succeeded':
            new_payment = Payment(
                account_id=account.id,
                invoice_id=invoice_id,
                amount=charge_amount,
                method=f"Stripe Card (*{pm_record.last4})",
                notes=f"Admin off-session charge (PaymentIntent {intent.id})",
                status='Success',
                stripe_payment_intent_id=intent.id,
                idempotency_key=idempotency_key,
                transaction_date=datetime.utcnow()
            )
            db.session.add(new_payment)

            if inv and (total_paid_inv + charge_amount) >= inv.total_amount:
                inv.status = 'Paid'

            actor_name = get_actor_display_name(actor)
            log_financial_event(
                account.id, 'Payment', new_payment.id, 'Receive', charge_amount,
                'Success', actor_name, f"Charged saved card (*{pm_record.last4}) via Stripe"
            )
            log_activity(actor, f"Charged parent card of ${charge_amount:.2f} for {student.first_name} {student.last_name}", new_payment)
            db.session.commit()

            return jsonify({
                "message": "Payment charged successfully!",
                "payment": new_payment.to_dict()
            }), 201

        return jsonify({"status": intent.status, "message": "Payment in progress."}), 200

    except Exception as e:
        current_app.logger.error(f"Error charging saved card: {e}", exc_info=True)
        return jsonify({"error": "Failed to process charge with Stripe."}), 500

@billing_bp.route('/payments/<int:payment_id>/refund', methods=['POST'])
@jwt_required()
def refund_payment_direct(payment_id):
    """
    Issues a refund on a Payment record via Stripe with idempotency.
    Guards against double-refunds.
    """
    import uuid
    from app.services import stripe_service

    actor = get_actor()
    payment = Payment.query.get_or_404(payment_id)

    if payment.is_refunded or payment.status == 'Refunded':
        return jsonify({"error": "This payment has already been refunded."}), 400

    data = request.get_json() or {}
    refund_amount = float(data.get('amount') or payment.amount)
    reason = data.get('reason', 'requested_by_customer')
    idempotency_key = request.headers.get('Idempotency-Key') or data.get('idempotency_key') or f"refund_{payment.id}_{uuid.uuid4()}"

    if refund_amount <= 0 or refund_amount > payment.amount:
        return jsonify({"error": f"Invalid refund amount. Maximum refundable is ${payment.amount:.2f}"}), 400

    # If Stripe payment, execute refund with Stripe
    if payment.stripe_payment_intent_id:
        amount_cents = int(round(refund_amount * 100))
        try:
            stripe_service.create_refund(
                charge_id_or_payment_intent_id=payment.stripe_payment_intent_id,
                amount_in_cents=amount_cents,
                reason=reason,
                idempotency_key=idempotency_key
            )
        except Exception as e:
            current_app.logger.error(f"Stripe Refund API error: {e}")
            return jsonify({"error": "Stripe refund processing failed."}), 500

    payment.is_refunded = True
    payment.refund_amount = (payment.refund_amount or 0.0) + refund_amount
    if payment.refund_amount >= payment.amount:
        payment.status = 'Refunded'

    actor_name = get_actor_display_name(actor)
    log_financial_event(
        payment.account_id, 'Refund', payment.id, 'Refund', refund_amount,
        'Success', actor_name, f"Refund of ${refund_amount:.2f} issued. Reason: {reason}"
    )
    log_activity(actor, f"Issued refund of ${refund_amount:.2f} for Payment #{payment.id}", payment)
    db.session.commit()

    return jsonify({
        "message": f"Refund of ${refund_amount:.2f} processed successfully.",
        "payment": payment.to_dict()
    }), 200

@billing_bp.route('/accounts/<int:student_id>/credits', methods=['POST'])
@jwt_required()
def add_credit(student_id):
    actor = get_actor()
    student = Student.query.get_or_404(student_id)
    account = student.financial_account
    if not account: return jsonify({"error": "Financial account not found."}), 404
    data = request.get_json()
    amount = data.get('amount')
    reason = data.get('reason')
    if not amount or float(amount) <= 0 or not reason: return jsonify({"error": "Amount and reason are required."}), 400

    new_credit = Credit(account_id=account.id, amount=float(amount), reason=reason)
    db.session.add(new_credit)
    log_activity(actor, f"Added credit of ${amount} for {student.first_name} {student.last_name}", new_credit)
    actor_name = get_actor_display_name(actor)
    log_financial_event(
        account.id, 'Credit', new_credit.id, 'Create', new_credit.amount, 
        'Success', actor_name, f"Credit added: {new_credit.reason}"
    )
    db.session.commit()
    return jsonify(new_credit.to_dict()), 201

@billing_bp.route('/accounts', methods=['GET'])
@jwt_required()
def get_all_accounts():
    students = Student.query.filter_by(status='Active').order_by(Student.last_name, Student.first_name).all()
    results = []
    for student in students:
        if not student.financial_account:
            account = StudentFinancialAccount(student=student)
            db.session.add(account)
            db.session.commit()
        else:
            account = student.financial_account

        total_invoiced = db.session.query(func.sum(InvoiceItem.amount)).join(Invoice).filter(Invoice.account_id == account.id).scalar() or 0
        total_paid = db.session.query(func.sum(Payment.amount)).filter(Payment.account_id == account.id, Payment.status == 'Success').scalar() or 0
        total_credited = db.session.query(func.sum(Credit.amount)).filter(Credit.account_id == account.id).scalar() or 0
        balance = total_invoiced - (total_paid + total_credited)
        last_invoice = Invoice.query.filter_by(account_id=account.id).order_by(Invoice.created_at.desc()).first()
        last_payment = Payment.query.filter_by(account_id=account.id, status='Success').order_by(Payment.transaction_date.desc()).first()
        
        results.append({
            'student_id': student.id, 'student_name': f"{student.first_name} {student.last_name}",
            'grade_level': student.grade_level,
            'open_balance': balance, 'last_invoice_date': last_invoice.created_at.isoformat() if last_invoice else None,
            'last_invoice_amount': last_invoice.total_amount if last_invoice else None,
            'last_payment_date': last_payment.transaction_date.isoformat() if last_payment else None,
            'last_payment_amount': last_payment.amount if last_payment else None
        })
    return jsonify(results), 200

@billing_bp.route('/accounts/<int:student_id>', methods=['GET'])
@jwt_required()
def get_student_ledger(student_id):
    student = Student.query.get_or_404(student_id)
    account = student.financial_account
    if not account: return jsonify({"transactions": [], "summary": {}}), 200

    invoices = Invoice.query.filter_by(account_id=account.id).all()
    payments = Payment.query.filter_by(account_id=account.id).all()
    credits = Credit.query.filter_by(account_id=account.id).all()

    transactions = []
    balance = 0
    all_tx = []
    for inv in invoices: all_tx.append({'type': 'Invoice', 'date': inv.created_at, 'obj': inv})
    for p in payments: all_tx.append({'type': 'Payment', 'date': p.transaction_date, 'obj': p})
    for c in credits: all_tx.append({'type': 'Credit', 'date': c.created_at, 'obj': c})
    all_tx.sort(key=lambda x: x['date'], reverse=True)
    
    for tx_item in reversed(all_tx):
        if tx_item['type'] == 'Invoice': balance += tx_item['obj'].total_amount
        else: balance -= tx_item['obj'].amount
        tx_item['balance'] = balance

    for tx_item in all_tx:
        obj = tx_item['obj']
        if tx_item['type'] == 'Invoice': 
            transactions.append({
                'id': obj.id,
                'type': 'Invoice', 
                'date': obj.created_at.isoformat() + 'Z', 
                'due_date': obj.due_date.isoformat() if obj.due_date else None,
                'description': ", ".join([i.description for i in obj.items]) if obj.items else "Invoice", 
                'amount': obj.total_amount, 
                'total_amount': obj.total_amount,
                'status': obj.status, 
                'balance': tx_item['balance'],
                'items': [i.to_dict() for i in obj.items]
            })
        elif tx_item['type'] == 'Payment': 
            transactions.append({
                'id': obj.id,
                'type': 'Payment', 
                'date': obj.transaction_date.isoformat() + 'Z', 
                'description': f"Payment via {obj.method}" + (f" - {obj.notes}" if obj.notes else ""), 
                'amount': -obj.amount, 
                'status': obj.status, 
                'method': obj.method,
                'notes': obj.notes,
                'invoice_id': obj.invoice_id,
                'stripe_payment_intent_id': obj.stripe_payment_intent_id,
                'is_refunded': obj.is_refunded,
                'balance': tx_item['balance']
            })
        elif tx_item['type'] == 'Credit': 
            transactions.append({
                'id': obj.id,
                'type': 'Credit', 
                'date': obj.created_at.isoformat() + 'Z', 
                'description': obj.reason, 
                'amount': -obj.amount, 
                'status': 'Applied', 
                'balance': tx_item['balance']
            })

    total_invoiced = sum(inv.total_amount for inv in invoices)
    total_paid = sum(p.amount for p in payments)
    total_credited = sum(c.amount for c in credits)
    final_balance = total_invoiced - (total_paid + total_credited)

    summary = {"paid": total_paid, "credited": total_credited, "unpaid": final_balance}
    return jsonify({
        "transactions": transactions,
        "summary": summary,
        "student_name": f"{student.first_name} {student.last_name}",
        "parent_names": [f"{p.first_name} {p.last_name}" for p in student.parents],
        "parents": [p.to_dict() for p in student.parents],
        "grade_level": student.grade_level,
        "home_room": student.home_room if hasattr(student, 'home_room') else f"Home Room {student.grade_level}"
    }), 200

@billing_bp.route('/accounts/<int:student_id>/statement', methods=['GET'])
@jwt_required()
def get_student_statement(student_id):
    student = Student.query.get_or_404(student_id)
    account = student.financial_account
    if not account:
        return jsonify({"error": "No financial account found."}), 404
        
    start_str = request.args.get('start_date')
    end_str = request.args.get('end_date')
    
    if not start_str or not end_str:
        return jsonify({"error": "start_date and end_date are required parameters."}), 400
        
    try:
        start_date = datetime.strptime(start_str, '%Y-%m-%d')
        end_date = datetime.strptime(end_str, '%Y-%m-%d')
    except ValueError:
        return jsonify({"error": "Invalid date format. Use YYYY-MM-DD."}), 400
        
    invoices = Invoice.query.filter_by(account_id=account.id).all()
    payments = Payment.query.filter_by(account_id=account.id).all()
    credits = Credit.query.filter_by(account_id=account.id).all()
    
    all_tx = []
    for inv in invoices:
        all_tx.append({'type': 'Invoice', 'date': inv.created_at, 'amount': inv.total_amount, 'description': ", ".join([i.description for i in inv.items])})
    for p in payments:
        all_tx.append({'type': 'Payment', 'date': p.transaction_date, 'amount': -p.amount, 'description': f"Payment via {p.method}" + (f" - {p.notes}" if p.notes else "")})
    for c in credits:
        all_tx.append({'type': 'Credit', 'date': c.created_at, 'amount': -c.amount, 'description': c.reason})
        
    all_tx.sort(key=lambda x: x['date'])
    
    starting_balance = 0.0
    filtered_tx = []
    summary = {"invoiced": 0.0, "paid": 0.0, "credited": 0.0}
    
    for tx in all_tx:
        tx_date = tx['date']
        if tx_date.date() < start_date.date():
            starting_balance += tx['amount']
        elif start_date.date() <= tx_date.date() <= end_date.date():
            filtered_tx.append({
                'type': tx['type'],
                'date': tx_date.isoformat() + 'Z',
                'description': tx['description'],
                'amount': tx['amount']
            })
            if tx['type'] == 'Invoice':
                summary['invoiced'] += tx['amount']
            elif tx['type'] == 'Payment':
                summary['paid'] += abs(tx['amount'])
            elif tx['type'] == 'Credit':
                summary['credited'] += abs(tx['amount'])
                
    filtered_tx.sort(key=lambda x: x['date'], reverse=True)
    
    from app.utils.statement_generator import generate_statement_pdf
    pdf_buffer = generate_statement_pdf(student, filtered_tx, start_date, end_date, starting_balance, summary)
    
    filename = f"statement_{student.last_name}_{student.first_name}.pdf"
    return send_file(
        pdf_buffer,
        as_attachment=True,
        download_name=filename,
        mimetype='application/pdf'
    )

@billing_bp.route('/accounts/<int:student_id>/payments/<int:payment_id>/receipt', methods=['GET'])
@jwt_required()
def get_payment_receipt(student_id, payment_id):
    student = Student.query.get_or_404(student_id)
    account = student.financial_account
    if not account:
        return jsonify({"error": "No financial account found."}), 404
        
    payment = Payment.query.filter_by(id=payment_id, account_id=account.id).first_or_404()
    
    from app.utils.statement_generator import generate_receipt_pdf
    pdf_buffer = generate_receipt_pdf(student, payment)
    
    filename = f"receipt_{payment_id}.pdf"
    return send_file(
        pdf_buffer,
        as_attachment=True,
        download_name=filename,
        mimetype='application/pdf'
    )

@billing_bp.route('/accounts/<int:student_id>/payments/<int:payment_id>/refund', methods=['POST'])
@jwt_required()
def refund_payment(student_id, payment_id):
    actor = get_actor()
    student = Student.query.get_or_404(student_id)
    account = student.financial_account
    if not account:
        return jsonify({"error": "Financial account not found."}), 404
        
    payment = Payment.query.filter_by(id=payment_id, account_id=account.id).first_or_404()
    
    data = request.get_json()
    amount = data.get('amount')
    description = data.get('description', '')
    staff_note = data.get('staff_note', '')
    
    if not amount or float(amount) <= 0:
        return jsonify({"error": "Invalid refund amount."}), 400
        
    refund_amount = float(amount)
    
    # Calculate previously refunded amount
    refunds = Payment.query.filter_by(account_id=account.id, invoice_id=payment.invoice_id, method='Refund').all()
    total_refunded = sum(abs(r.amount) for r in refunds if r.notes and f"Refund for Payment #{payment.id}" in r.notes)
    
    max_refund = payment.amount - total_refunded
    if refund_amount > max_refund:
        return jsonify({"error": f"Refund amount exceeds the maximum refundable amount of ${max_refund:.2f}."}), 400

    # If the original payment was processed through Stripe, issue actual refund to customer via Stripe API
    stripe_refund_id = None
    charge_or_pi_id = payment.stripe_payment_intent_id or payment.stripe_charge_id
    if charge_or_pi_id:
        import uuid
        from app.services import stripe_service
        idempotency_key = request.headers.get('Idempotency-Key') or f"refund_{payment.id}_{uuid.uuid4()}"
        amount_cents = int(round(refund_amount * 100))
        try:
            stripe_res = stripe_service.create_refund(
                charge_id_or_payment_intent_id=charge_or_pi_id,
                amount_in_cents=amount_cents,
                reason="requested_by_customer",
                metadata={"payment_id": str(payment.id), "student_id": str(student_id)},
                idempotency_key=idempotency_key
            )
            stripe_refund_id = stripe_res.get('id') if isinstance(stripe_res, dict) else getattr(stripe_res, 'id', None)
        except Exception as e:
            current_app.logger.error(f"Stripe Refund API error: {e}")
            return jsonify({"error": f"Stripe refund processing failed: {str(e)}"}), 500

    # Mark original payment state
    payment.is_refunded = True
    payment.refund_amount = (payment.refund_amount or 0.0) + refund_amount
    if (total_refunded + refund_amount) >= payment.amount:
        payment.status = 'Refunded'

    refund_payment = Payment(
        account_id=account.id,
        invoice_id=payment.invoice_id,
        amount=-refund_amount, # Negative amount adds to balance
        method='Refund',
        notes=f"Refund for Payment #{payment.id}. Note: {description}" + (f" | Staff Note: {staff_note}" if staff_note else ""),
        status='Success',
        stripe_charge_id=stripe_refund_id,
        stripe_payment_intent_id=payment.stripe_payment_intent_id,
        transaction_date=datetime.utcnow()
    )

    if payment.invoice_id:
        invoice = Invoice.query.get(payment.invoice_id)
        if invoice and invoice.status == 'Paid':
            invoice.status = 'Sent'

    db.session.add(refund_payment)
    log_activity(actor, f"Issued refund of ${refund_amount} for payment #{payment.id} for {student.first_name} {student.last_name}", refund_payment)
    actor_name = get_actor_display_name(actor)
    log_financial_event(
        account.id, 'Refund', refund_payment.id, 'Refund', refund_payment.amount, 
        'Success', actor_name, f"Refund issued for payment #{payment.id}. Note: {description}"
    )
    db.session.commit()
    return jsonify(refund_payment.to_dict()), 201

@billing_bp.route('/invoices/<int:invoice_id>', methods=['PUT'])
@jwt_required()
def edit_invoice(invoice_id):
    actor = get_actor()
    invoice = Invoice.query.get_or_404(invoice_id)
    account = invoice.account
    if not account:
        return jsonify({"error": "Invoice financial account not found."}), 404
        
    student = account.student
    data = request.get_json()
    
    # Update due date
    due_date_str = data.get('due_date')
    if due_date_str:
        invoice.due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
        
    # Update items list
    items_data = data.get('items', [])
    if items_data:
        # Delete old items
        for item in invoice.items:
            db.session.delete(item)
        invoice.items = []
        
        # Delete old subsidy transactions for this student invoice to prevent duplicates
        old_subsidy_txs = SubsidyTransaction.query.filter(
            SubsidyTransaction.transaction_type == 'Invoice',
            SubsidyTransaction.notes.like(f"%Applied to invoice for {student.first_name} {student.last_name}%")
        ).all()
        for s_tx in old_subsidy_txs:
            db.session.delete(s_tx)
            
        # Add new items
        for item in items_data:
            new_item = InvoiceItem(
                description=item['description'],
                amount=item['amount'],
                subsidy_id=item.get('subsidy_id')
            )
            if item.get('subsidy_id'):
                subsidy_invoice_transaction = SubsidyTransaction(
                    subsidy_id=item.get('subsidy_id'),
                    transaction_type='Invoice',
                    amount=-item.get('amount'),
                    transaction_date=invoice.due_date or date.today(),
                    notes=f"Applied to invoice for {student.first_name} {student.last_name}"
                )
                db.session.add(subsidy_invoice_transaction)
            invoice.items.append(new_item)
            
    actor_name = get_actor_display_name(actor)
    log_financial_event(
        account.id, 'Invoice', invoice.id, 'Update', invoice.total_amount, 
        'Success' if invoice.status == 'Sent' else 'Pending', actor_name, 
        f"Invoice updated. New Total: ${invoice.total_amount:.2f}"
    )
    db.session.commit()
    return jsonify(invoice.to_dict()), 200

@billing_bp.route('/invoices/<int:invoice_id>/cancel', methods=['POST'])
@jwt_required()
def cancel_invoice(invoice_id):
    actor = get_actor()
    invoice = Invoice.query.get_or_404(invoice_id)
    account = invoice.account
    if not account:
        return jsonify({"error": "Invoice financial account not found."}), 404
        
    invoice.status = 'Void'
    
    actor_name = get_actor_display_name(actor)
    log_financial_event(
        account.id, 'Invoice', invoice.id, 'Void', invoice.total_amount, 
        'Voided', actor_name, "Invoice canceled/voided."
    )
    db.session.commit()
    return jsonify(invoice.to_dict()), 200

@billing_bp.route('/invoices/<int:invoice_id>/send', methods=['POST'])
@jwt_required()
def send_invoice(invoice_id):
    actor = get_actor()
    invoice = Invoice.query.get_or_404(invoice_id)
    account = invoice.account
    if not account:
        return jsonify({"error": "Invoice financial account not found."}), 404
        
    if invoice.status == 'Draft':
        invoice.status = 'Sent'
        
    student = account.student
    if student and student.parents:
        parent_emails = [p.email for p in student.parents if p.email]
        if parent_emails:
            try:
                from app.utils.notifications import send_email_in_background
                send_email_in_background(
                    subject=f"New Invoice Billed - Exceptional Learning and Arts Academy",
                    recipients=parent_emails,
                    template_data={
                        "message": f"Hello,\n\nA new invoice of ${invoice.total_amount:.2f} due on {invoice.due_date} has been posted for {student.first_name} {student.last_name}.\n\nYou can review and pay your invoice anytime on your Parent Dashboard."
                    }
                )
            except Exception as ex:
                print(f"Failed to send parent invoice email: {ex}")
        
    actor_name = get_actor_display_name(actor)
    log_financial_event(
        account.id, 'Invoice', invoice.id, 'Send', invoice.total_amount, 
        'Success', actor_name, "Invoice sent to parent."
    )
    db.session.commit()
    return jsonify(invoice.to_dict()), 200

@billing_bp.route('/accounts/<int:student_id>/audit-logs', methods=['GET'])
@jwt_required()
def get_financial_audit_logs(student_id):
    student = Student.query.get_or_404(student_id)
    account = student.financial_account
    if not account:
        return jsonify([]), 200
        
    logs = account.audit_logs.order_by(FinancialAuditLog.created_at.desc()).all()
    return jsonify([l.to_dict() for l in logs]), 200


@billing_bp.route('/transactions', methods=['GET'])
@jwt_required()
def get_all_transactions():
    try:
        search = request.args.get('search', '').strip().lower()
        enrollment_status = request.args.get('enrollment_status', '').strip().lower()
        transaction_type = request.args.get('transaction_type', '').strip().lower()
        payment_mode = request.args.get('payment_mode', '').strip().lower()
        payment_status = request.args.get('payment_status', '').strip().lower()
        page = int(request.args.get('page', 1))
        limit = int(request.args.get('limit', 30))
        
        # Calculate summary metrics (always calculated across the whole database)
        total_paid_metric = db.session.query(func.sum(Payment.amount)).filter(Payment.status == 'Success').scalar() or 0
        total_in_process_metric = db.session.query(func.sum(Payment.amount)).filter(Payment.status == 'In Process').scalar() or 0
        
        # Calculate total unpaid (open balance of all students)
        total_unpaid_metric = 0
        all_accounts = StudentFinancialAccount.query.all()
        for acc in all_accounts:
            total_invoiced = db.session.query(func.sum(InvoiceItem.amount)).join(Invoice).filter(Invoice.account_id == acc.id).scalar() or 0
            total_p = db.session.query(func.sum(Payment.amount)).filter(Payment.account_id == acc.id).scalar() or 0
            total_c = db.session.query(func.sum(Credit.amount)).filter(Credit.account_id == acc.id).scalar() or 0
            bal = total_invoiced - (total_p + total_c)
            if bal > 0:
                total_unpaid_metric += bal

        # Fetch and unify transactions
        invoices = Invoice.query.all()
        payments = Payment.query.all()
        credits = Credit.query.all()
        
        all_tx = []
        
        for inv in invoices:
            student = inv.account.student if inv.account else None
            if not student: continue
            
            student_name = f"{student.first_name} {student.last_name}"
            grade = student.grade_level
            
            if search and search not in student_name.lower():
                continue
                
            if enrollment_status and enrollment_status != 'all' and enrollment_status != 'all status':
                mapped_status = student.status.lower()
                if enrollment_status == 'graduate' and mapped_status == 'graduated':
                    pass
                elif enrollment_status == 'in active' and mapped_status == 'inactive':
                    pass
                else:
                    if mapped_status != enrollment_status:
                        continue
            
            if transaction_type and transaction_type != 'all transaction types' and transaction_type != 'invoice':
                continue
                
            if payment_mode and payment_mode != 'all payment modes':
                continue
                
            if payment_status:
                mapped_invoice_status = 'in process'
                if inv.status.lower() == 'paid':
                    mapped_invoice_status = 'successful'
                elif inv.status.lower() == 'overdue' or inv.status.lower() == 'void':
                    mapped_invoice_status = 'failed'
                if payment_status != mapped_invoice_status:
                    continue
            
            all_tx.append({
                'id': f"invoice_{inv.id}",
                'type': 'Invoice',
                'raw_type': 'invoice',
                'date': inv.created_at.isoformat() + 'Z',
                'student_id': student.id,
                'student_name': student_name,
                'student_status': student.status,
                'grade': grade,
                'description': f"Invoice - Due {inv.due_date.isoformat() if inv.due_date else 'N/A'}" if len(inv.items) == 0 else f"{', '.join([i.description for i in inv.items])}",
                'status': inv.status,
                'amount': inv.total_amount,
                'method': None,
                'payment_status': None
            })
            
        for p in payments:
            student = p.account.student if p.account else None
            if not student: continue
            
            student_name = f"{student.first_name} {student.last_name}"
            grade = student.grade_level
            
            if search and search not in student_name.lower():
                continue
                
            if enrollment_status and enrollment_status != 'all' and enrollment_status != 'all status':
                mapped_status = student.status.lower()
                if enrollment_status == 'graduate' and mapped_status == 'graduated':
                    pass
                elif enrollment_status == 'in active' and mapped_status == 'inactive':
                    pass
                else:
                    if mapped_status != enrollment_status:
                        continue
            
            if transaction_type and transaction_type != 'all transaction types' and transaction_type != 'payment':
                continue
                
            if payment_mode and payment_mode != 'all payment modes':
                method_lower = p.method.lower()
                is_card = 'card' in method_lower or 'debit' in method_lower or 'credit' in method_lower
                is_bank = 'ach' in method_lower or 'bank' in method_lower or 'transfer' in method_lower
                if payment_mode == 'cards' and not is_card:
                    continue
                elif payment_mode == 'bank / ach transfer' and not is_bank:
                    continue
                elif payment_mode == 'oother' and (is_card or is_bank):
                    continue
            
            if payment_status:
                mapped_status = p.status.lower()
                if payment_status == 'successful' and mapped_status == 'success':
                    pass
                elif payment_status == 'in process' and mapped_status == 'in process':
                    pass
                elif payment_status == 'failed' and mapped_status == 'failed':
                    pass
                else:
                    continue
                    
            all_tx.append({
                'id': f"payment_{p.id}",
                'type': 'Payment',
                'raw_type': 'payment',
                'date': p.transaction_date.isoformat() + 'Z',
                'student_id': student.id,
                'student_name': student_name,
                'student_status': student.status,
                'grade': grade,
                'description': f"Payment via {p.method}" if not p.notes else f"Payment via {p.method} - {p.notes}",
                'status': 'Success' if p.status == 'Success' else ('Failed' if p.status == 'Failed' else 'In Process'),
                'amount': -p.amount,
                'method': p.method,
                'payment_status': p.status
            })
            
        for c in credits:
            student = c.account.student if c.account else None
            if not student: continue
            
            student_name = f"{student.first_name} {student.last_name}"
            grade = student.grade_level
            
            if search and search not in student_name.lower():
                continue
                
            if enrollment_status and enrollment_status != 'all' and enrollment_status != 'all status':
                mapped_status = student.status.lower()
                if enrollment_status == 'graduate' and mapped_status == 'graduated':
                    pass
                elif enrollment_status == 'in active' and mapped_status == 'inactive':
                    pass
                else:
                    if mapped_status != enrollment_status:
                        continue
            
            if transaction_type and transaction_type != 'all transaction types' and transaction_type != 'credit':
                continue
                
            if payment_mode and payment_mode != 'all payment modes':
                if payment_mode != 'oother':
                    continue
                    
            if payment_status:
                if payment_status != 'successful':
                    continue
                    
            all_tx.append({
                'id': f"credit_{c.id}",
                'type': 'Credit',
                'raw_type': 'credit',
                'date': c.created_at.isoformat() + 'Z',
                'student_id': student.id,
                'student_name': student_name,
                'student_status': student.status,
                'grade': grade,
                'description': c.reason,
                'status': 'Applied',
                'amount': -c.amount,
                'method': 'Credit',
                'payment_status': 'Success'
            })
            
        all_tx.sort(key=lambda x: x['date'], reverse=True)
        
        total_results = len(all_tx)
        start_idx = (page - 1) * limit
        end_idx = start_idx + limit
        paginated_tx = all_tx[start_idx:end_idx]
        
        return jsonify({
            'transactions': paginated_tx,
            'total_results': total_results,
            'page': page,
            'limit': limit,
            'metrics': {
                'total_paid': total_paid_metric,
                'total_in_process': total_in_process_metric,
                'total_unpaid': total_unpaid_metric
            }
        }), 200
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# === Procare Import Endpoints ===

DEFAULT_PROCARE_EXCEL = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'BillingTuitionPlanDetailed_AllRooms.xlsx'))
if not os.path.exists(DEFAULT_PROCARE_EXCEL):
    DEFAULT_PROCARE_EXCEL = os.path.abspath('BillingTuitionPlanDetailed_AllRooms.xlsx')

@billing_bp.route('/preview-procare-plans', methods=['POST'])
@jwt_required()
def preview_procare_plans():
    from app.utils.procare_importer import load_and_parse_file, parse_procare_excel_file
    
    parsed_data = None
    file_source_name = "Uploaded File"
    
    if 'file' in request.files and request.files['file'].filename:
        f = request.files['file']
        file_source_name = f.filename
        parsed_data = load_and_parse_file(f, f.filename)
    else:
        # Check if client requested default workspace file or if no file supplied
        data = request.get_json(silent=True) or {}
        if data.get('use_default_file') or os.path.exists(DEFAULT_PROCARE_EXCEL):
            if os.path.exists(DEFAULT_PROCARE_EXCEL):
                file_source_name = os.path.basename(DEFAULT_PROCARE_EXCEL)
                parsed_data = parse_procare_excel_file(DEFAULT_PROCARE_EXCEL)
            else:
                return jsonify({"error": "No file uploaded and default workspace file not found."}), 400
        else:
            return jsonify({"error": "Please select a Procare file (.xlsx or .csv) to preview."}), 400

    # Match existing students in DB
    all_db_students = Student.query.all()
    db_student_keys = {(s.first_name.strip().lower(), s.last_name.strip().lower()) for s in all_db_students}

    students = parsed_data.get('students', [])
    templates = parsed_data.get('templates', [])
    preset_charges = parsed_data.get('preset_charges', [])
    preset_discounts = parsed_data.get('preset_discounts', [])

    matched_students = 0
    new_students = 0
    for s in students:
        k = (s['first_name'].strip().lower(), s['last_name'].strip().lower())
        if k in db_student_keys:
            s['is_matched'] = True
            matched_students += 1
        else:
            s['is_matched'] = False
            new_students += 1

    students_with_plans = [s for s in students if s.get('has_plan')]
    students_without_plans = [s for s in students if not s.get('has_plan')]

    return jsonify({
        "file_name": file_source_name,
        "has_default_file": os.path.exists(DEFAULT_PROCARE_EXCEL),
        "total_students": len(students),
        "students_with_plans": len(students_with_plans),
        "students_without_plans": len(students_without_plans),
        "matched_existing_students": matched_students,
        "new_students_to_create": new_students,
        "templates": templates,
        "preset_charges": preset_charges,
        "preset_discounts": preset_discounts,
        "preview_students": students_with_plans[:60] if students_with_plans else students[:60]
    }), 200


@billing_bp.route('/import-procare-plans', methods=['POST'])
@jwt_required()
def import_procare_plans():
    actor = get_actor()
    from app.utils.procare_importer import load_and_parse_file, parse_procare_excel_file, execute_procare_import

    options = {
        'import_templates': True,
        'import_presets': True,
        'create_missing_students': True,
        'import_subscriptions': True,
        'all_students': False,
        'schedule_preset': '1st',
        'due_day': 1,
        'invoice_generation_day': 26,
        'next_invoice_date': None
    }

    parsed_data = None

    def _apply_schedule_options(source_dict):
        if 'schedule_preset' in source_dict and source_dict['schedule_preset']:
            options['schedule_preset'] = str(source_dict['schedule_preset']).strip()
        if 'due_day' in source_dict and source_dict['due_day'] not in (None, ''):
            try:
                options['due_day'] = int(source_dict['due_day'])
            except (ValueError, TypeError):
                pass
        elif options['schedule_preset'] == '15th':
            options['due_day'] = 15
            options['invoice_generation_day'] = 10
        if 'invoice_generation_day' in source_dict and source_dict['invoice_generation_day'] not in (None, ''):
            try:
                options['invoice_generation_day'] = int(source_dict['invoice_generation_day'])
            except (ValueError, TypeError):
                pass
        if 'next_invoice_date' in source_dict and source_dict['next_invoice_date']:
            options['next_invoice_date'] = str(source_dict['next_invoice_date']).strip()

    if 'file' in request.files and request.files['file'].filename:
        f = request.files['file']
        parsed_data = load_and_parse_file(f, f.filename)
        # Check form fields for options
        for opt_key in ('import_templates', 'import_presets', 'create_missing_students', 'import_subscriptions', 'all_students'):
            if opt_key in request.form:
                val = request.form[opt_key].lower() in ['true', '1', 'yes']
                options[opt_key] = val
        _apply_schedule_options(request.form)
    elif request.is_json:
        data = request.get_json() or {}
        # Client can pass custom options
        for opt_key in ('import_templates', 'import_presets', 'create_missing_students', 'import_subscriptions', 'all_students'):
            if opt_key in data:
                options[opt_key] = bool(data[opt_key])
        _apply_schedule_options(data)

        # If client passes pre-parsed data:
        if 'parsed_data' in data:
            parsed_data = data['parsed_data']
        elif 'plans' in data:
            # Legacy backward-compatibility format
            legacy_plans = data['plans']
            parsed_data = {
                'students': [],
                'templates': [],
                'preset_charges': [],
                'preset_discounts': []
            }
            for p in legacy_plans:
                p_name = p.get('plan_name') or 'Procare Tuition Plan'
                amt = float(p.get('amount') or 0.0)
                desc = p.get('description') or 'Tuition Fee'
                cycle = p.get('cycle') or 'Monthly'
                parsed_data['templates'].append({
                    'name': p_name,
                    'items_json': [{'description': desc, 'amount': amt, 'type': 'New Item', 'value': amt, 'unit': '$'}]
                })
                for s_id in p.get('student_ids', []):
                    st = Student.query.get(s_id)
                    if st:
                        parsed_data['students'].append({
                            'first_name': st.first_name,
                            'last_name': st.last_name,
                            'has_plan': True,
                            'plan_name': p_name,
                            'plan_status': 'Active',
                            'cycle': cycle,
                            'items': [{'description': desc, 'amount': amt, 'type': 'New Item'}]
                        })
        elif data.get('use_default_file') or os.path.exists(DEFAULT_PROCARE_EXCEL):
            if os.path.exists(DEFAULT_PROCARE_EXCEL):
                parsed_data = parse_procare_excel_file(DEFAULT_PROCARE_EXCEL)
            else:
                return jsonify({"error": "Default workspace file not found."}), 400
        else:
            return jsonify({"error": "No tuition plan data or file provided for import."}), 400
    else:
        # Form submission without file
        if os.path.exists(DEFAULT_PROCARE_EXCEL):
            parsed_data = parse_procare_excel_file(DEFAULT_PROCARE_EXCEL)
        else:
            return jsonify({"error": "No file provided and default file not found."}), 400

    if not parsed_data or not (parsed_data.get('students') or parsed_data.get('templates')):
        return jsonify({"error": "Failed to parse any valid tuition plan data from the provided source."}), 400

    try:
        results = execute_procare_import(parsed_data, options=options, actor=actor)
        return jsonify({
            "message": "Successfully processed Procare tuition plans import!",
            "results": results
        }), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": f"Error importing Procare data: {str(e)}"}), 500


@billing_bp.route('/export-procare-plans', methods=['GET'])
@jwt_required()
def export_procare_plans():
    """Exports all active recurring tuition plans in a Procare-compatible Excel (.xlsx) format."""
    import io
    import openpyxl
    from flask import send_file

    subs = Subscription.query.filter_by(status='Active').all()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Tuition Plans"

    headers = [
        "Student Name", "Room", "Plan Name", "Plan Status",
        "Plan Cycle", "Plan Start", "Plan End", "Item", "Amount", "Total Amount"
    ]
    ws.append(headers)

    for sub in subs:
        student = sub.account.student if sub.account else None
        if not student:
            continue
        student_name = f"{student.last_name}, {student.first_name}"
        room = student.grade_level or ""
        start_str = sub.start_date.strftime("%Y-%m-%d") if sub.start_date else ""
        end_str = sub.end_date.strftime("%Y-%m-%d") if sub.end_date else ""

        items = sub.items_json or []
        total_amt = 0.0
        for it in items:
            amt = float(it.get('amount') or it.get('value') or 0.0)
            if it.get('type') == 'Discount' and amt > 0:
                amt = -amt
            total_amt += amt

        if not items:
            ws.append([
                student_name, room, sub.plan_name, sub.status,
                sub.cycle, start_str, end_str, "Tuition", 0.0, 0.0
            ])
        else:
            for idx, it in enumerate(items):
                amt = float(it.get('amount') or it.get('value') or 0.0)
                if it.get('type') == 'Discount' and amt > 0:
                    amt = -amt
                ws.append([
                    student_name,
                    room,
                    sub.plan_name,
                    sub.status,
                    sub.cycle,
                    start_str,
                    end_str,
                    it.get('description') or 'Tuition Item',
                    round(amt, 2),
                    round(total_amt, 2) if idx == 0 else ""
                ])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name="ELA_Tuition_Plans_Procare_Export.xlsx"
    )
