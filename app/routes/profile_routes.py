from flask import Blueprint, request, jsonify, current_app
import os
import json as _json
from app.models import db
from app.models.staff_model import Staff
from app.models.super_admin_model import SuperAdmin
from app.models.activity_log_model import log_activity
from flask_jwt_extended import jwt_required, get_jwt_identity, get_jwt

profile_bp = Blueprint('profile', __name__)

@profile_bp.route('', methods=['GET'])
@jwt_required()
def get_my_profile():
    claims = get_jwt()
    current_user_email = get_jwt_identity()
    user_role = claims.get('role')

    if user_role == 'superadmin':
        staff_shadow = Staff.query.filter_by(email=current_user_email).first()
        if staff_shadow:
            payload = staff_shadow.to_dict()
            payload['role'] = 'Super Admin'
            return jsonify(payload), 200
        user = SuperAdmin.query.filter_by(email=current_user_email).first()
        if not user:
            return jsonify({"error": "Super Admin not found"}), 404
        return jsonify({
            "id": user.id,
            "name": user.name,
            "preferred_name": user.name,
            "legal_name": user.name,
            "email": user.email,
            "role": "Super Admin",
            "job_title": "Super Administrator",
            "departments": ["Administration"],
            "department_names": ["Administration"],
            "worker_type": "Administrator",
            "country": "United States of America",
            "hourly_rate": 0.0,
            "payment_method": "Direct deposit",
            "bank_name": "",
            "bank_account_last4": "",
            "bank_routing": "",
            "bank_account_type": "Checking",
            "direct_deposit_ready": False,
            "address": {},
            "emergency_contact": {}
        }), 200
    
    elif user_role in ('staff', 'teacher', 'admin'):
        user = Staff.query.filter_by(email=current_user_email).first()
        if not user:
            return jsonify({"error": "Staff not found"}), 404
        return jsonify(user.to_dict()), 200
        
    return jsonify({"error": "Invalid user role"}), 400

@profile_bp.route('/payment-method', methods=['PUT'])
@jwt_required()
def update_payment_method():
    claims = get_jwt()
    current_user_email = get_jwt_identity()
    user_role = claims.get('role')

    user = Staff.query.filter_by(email=current_user_email).first()
    if not user:
        if user_role not in ('staff', 'teacher', 'admin'):
            return jsonify({"message": "Payment method updated"}), 200
        return jsonify({"error": "Staff not found"}), 404

    data = request.get_json() or {}
    requested_method = (data.get('payment_method') or user.payment_method or 'Direct deposit').strip()
    if requested_method == 'Stripe Direct Deposit':
        requested_method = 'Direct deposit'

    # Persist any verification details supplied inline in the Direct Deposit drawer
    holder_name = (data.get('account_holder_name') or data.get('legal_name') or user.legal_name or user.name or '').strip()
    if holder_name:
        user.bank_account_holder_name = holder_name
        if not user.legal_name:
            user.legal_name = holder_name
    if data.get('birthday'):
        user.birthday = str(data['birthday']).strip()
    if data.get('ssn_last4'):
        raw_ssn = ''.join(ch for ch in str(data['ssn_last4']) if ch.isdigit())
        if len(raw_ssn) >= 4:
            user.ssn_last4 = raw_ssn[-4:]
    if data.get('phone'):
        user.phone = str(data['phone']).strip()
    if isinstance(data.get('address'), dict):
        existing_addr = {}
        try:
            existing_addr = _json.loads(user.address) if user.address else {}
        except Exception:
            existing_addr = {}
        in_addr = data['address']
        merged_addr = {
            'street': (in_addr.get('street') or existing_addr.get('street') or '').strip(),
            'city': (in_addr.get('city') or existing_addr.get('city') or '').strip(),
            'state': (in_addr.get('state') or existing_addr.get('state') or '').strip(),
            'zip': (in_addr.get('zip') or existing_addr.get('zip') or '').strip(),
            'country': (in_addr.get('country') or existing_addr.get('country') or user.country or 'United States of America').strip(),
        }
        user.address = _json.dumps(merged_addr)
    else:
        try:
            merged_addr = _json.loads(user.address) if user.address else {}
        except Exception:
            merged_addr = {}

    is_us = 'united states' in (user.country or 'United States of America').lower() or (user.country or '').upper() in ('US', 'USA')
    raw_account_number = ''.join(ch for ch in str(data.get('account_number') or '') if ch.isdigit())
    raw_routing = ''.join(ch for ch in str(data.get('bank_routing') or user.bank_routing or '') if ch.isdigit())

    if requested_method == 'Direct deposit' and is_us and raw_account_number:
        api_key = current_app.config.get('STRIPE_SECRET_KEY') or os.getenv('STRIPE_SECRET_KEY')
        if not api_key:
            return jsonify({"error": "Direct deposit processor is not configured on the server."}), 500

        client_ip = request.headers.get('X-Forwarded-For') or request.remote_addr or '127.0.0.1'
        from app.utils.stripe_connect import provision_direct_bank_recipient
        try:
            res = provision_direct_bank_recipient(
                api_key,
                staff_id=user.id,
                email=user.email,
                legal_name=holder_name or user.name,
                routing_number=raw_routing,
                account_number=raw_account_number,
                account_type=data.get('bank_account_type') or user.bank_account_type or 'Checking',
                bank_name=data.get('bank_name') or user.bank_name or '',
                dob_str=user.birthday or '',
                ssn_last4=user.ssn_last4 or '',
                phone=user.phone or '',
                address=merged_addr,
                client_ip=client_ip,
                existing_account_id=user.stripe_connect_account_id,
            )
            user.stripe_connect_account_id = res['account_id']
            user.stripe_external_bank_id = res['external_bank_id']
            user.stripe_connect_onboarded = bool(res['payouts_enabled'])
            user.bank_name = res['bank_name']
            user.bank_account_last4 = res['bank_last4']
            user.bank_routing = res['routing_number']
            user.bank_account_type = data.get('bank_account_type') or user.bank_account_type or 'Checking'
            user.payment_method = 'Direct deposit'
        except ValueError as val_err:
            return jsonify({"error": str(val_err)}), 400
        except Exception as err:
            current_app.logger.error(f"Direct bank setup failed for staff {user.id}: {err}")
            return jsonify({"error": f"Could not verify bank account: {str(err)}"}), 400
    else:
        if 'bank_name' in data:
            user.bank_name = data['bank_name']
        if 'bank_account_type' in data:
            user.bank_account_type = data['bank_account_type']
        if raw_routing:
            user.bank_routing = raw_routing
        if 'bank_account_last4' in data and data['bank_account_last4']:
            user.bank_account_last4 = str(data['bank_account_last4'])[-4:]
        elif raw_account_number:
            user.bank_account_last4 = raw_account_number[-4:]
        user.payment_method = requested_method

    db.session.commit()
    log_activity(user, f"Updated direct deposit bank details: {user.bank_name} ending in {user.bank_account_last4}")
    return jsonify(user.to_dict()), 200


@profile_bp.route('/personal', methods=['PUT'])
@jwt_required()
def update_my_personal_details():
    """
    Allows staff/teachers to update their own personal details on Time Tracking.
    Strictly scoped to safe personal fields — compensation/hourly_rate/role are NEVER editable here.
    """
    import json as _json
    claims = get_jwt()
    current_user_email = get_jwt_identity()
    user_role = (claims.get('role') or '').strip().lower()

    if user_role not in ('staff', 'teacher', 'admin'):
        return jsonify({"error": "Only staff/teacher profiles can be updated here."}), 403

    user = Staff.query.filter_by(email=current_user_email).first()
    if not user:
        return jsonify({"error": "Staff profile not found"}), 404

    data = request.get_json() or {}
    if 'pronouns' in data:
        user.pronouns = (data.get('pronouns') or '').strip() or None
    if 'ssn_last4' in data:
        raw_ssn = ''.join(ch for ch in str(data.get('ssn_last4') or '') if ch.isdigit())
        user.ssn_last4 = raw_ssn[-4:] if raw_ssn else None
    if 'birthday' in data:
        user.birthday = (data.get('birthday') or '').strip() or None
    if 'phone' in data:
        user.phone = (data.get('phone') or '').strip() or None
    if 'personal_email' in data:
        user.personal_email = (data.get('personal_email') or '').strip() or None
    if 'address' in data and isinstance(data.get('address'), dict):
        addr = data['address']
        user.address = _json.dumps({
            'street': (addr.get('street') or '').strip(),
            'city': (addr.get('city') or '').strip(),
            'state': (addr.get('state') or '').strip(),
            'zip': (addr.get('zip') or '').strip(),
            'country': (addr.get('country') or 'United States of America').strip(),
        })
    if 'emergency_contact' in data and isinstance(data.get('emergency_contact'), dict):
        emg = data['emergency_contact']
        user.emergency_contact = _json.dumps({
            'name': (emg.get('name') or '').strip(),
            'relationship': (emg.get('relationship') or '').strip(),
            'phone': (emg.get('phone') or '').strip(),
            'email': (emg.get('email') or '').strip(),
        })

    db.session.commit()
    log_activity(user, "Updated their personal profile details")
    return jsonify(user.to_dict()), 200

@profile_bp.route('/change-password', methods=['PUT'])
@jwt_required()
def change_password():
    claims = get_jwt()
    current_user_email = get_jwt_identity()
    user_role = claims.get('role')
    data = request.get_json()

    current_password = data.get('current_password')
    new_password = data.get('new_password')

    if not all([current_password, new_password]):
        return jsonify({"error": "Current password and new password are required"}), 400

    user = None
    if user_role == 'superadmin':
        user = SuperAdmin.query.filter_by(email=current_user_email).first()
    elif user_role in ('staff', 'teacher', 'admin'):
        user = Staff.query.filter_by(email=current_user_email).first()

    if not user:
        return jsonify({"error": "User not found"}), 404

    if not user.check_password(current_password):
        return jsonify({"error": "Current password is incorrect"}), 401

    user.set_password(new_password)
    db.session.commit()
    log_activity(user, "Changed their password")
    
    return jsonify({"message": "Password updated successfully"}), 200

@profile_bp.route('/update', methods=['PUT'])
@jwt_required()
def update_profile():
    claims = get_jwt()
    current_user_email = get_jwt_identity()
    user_role = claims.get('role')
    data = request.get_json() or {}

    name = data.get('name')
    email = data.get('email')

    if not name or not email:
        return jsonify({"error": "Name and email are required"}), 400

    user = None
    if user_role == 'superadmin':
        user = SuperAdmin.query.filter_by(email=current_user_email).first()
    elif user_role in ('staff', 'teacher', 'admin'):
        user = Staff.query.filter_by(email=current_user_email).first()

    if not user:
        return jsonify({"error": "User not found"}), 404

    if email != user.email:
        if user_role == 'staff':
            existing = Staff.query.filter_by(email=email).first()
        else:
            existing = SuperAdmin.query.filter_by(email=email).first()
        if existing:
            return jsonify({"error": "Email is already in use by another user"}), 400
        user.email = email

    user.name = name
    db.session.commit()
    log_activity(user, "Updated their profile details")

    return jsonify({
        "message": "Profile updated successfully",
        "user": {
            "name": user.name,
            "email": user.email,
            "role": user_role
        }
    }), 200
