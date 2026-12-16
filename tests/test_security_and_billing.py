"""
Automated security, RBAC, teacher-login, and billing/Stripe correctness tests.
Works with both Python's built-in unittest and pytest:
    cd backend
    ./venv/Scripts/python.exe -m unittest -v tests/test_security_and_billing.py
"""

import os
import sys
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

# Configure isolated in-memory SQLite test environment BEFORE importing app
os.environ['EVENTLET_NO_PATCH'] = '1'
os.environ['DISABLE_BACKGROUND_THREADS'] = '1'
os.environ['DATABASE_URL'] = 'sqlite:///:memory:'
os.environ['SECRET_KEY'] = 'test-secret-key-for-unittest-32bytes!'
os.environ['JWT_SECRET_KEY'] = 'test-jwt-secret-key-for-unittest-32bytes!'
os.environ['STRIPE_WEBHOOK_SECRET'] = 'whsec_test_secret'

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from flask_jwt_extended import create_access_token
from app import create_app, socketio
from app.scheduled_tasks import register_commands
from app.models import db
from app.models.super_admin_model import SuperAdmin
from app.models.staff_model import Staff
from app.models.department_model import Department
from app.models.student_model import Student, Parent
from app.models.financial_model import (
    StudentFinancialAccount, Invoice, InvoiceItem, Payment, ProcessedStripeEvent, Subscription
)
from app.models.login_otp_model import LoginOTP


def _auth(token):
    return {'Authorization': f'Bearer {token}'}


class TestSecurityAndBilling(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        register_commands(cls.app)

    def setUp(self):
        self.client = self.app.test_client()
        with self.app.app_context():
            db.drop_all()
            db.create_all()

            dept_accounting = Department(name='Accounting', dashboard_route='/admin/accounting')
            dept_admissions = Department(name='Admissions', dashboard_route='/admin/admissions')
            dept_programs = Department(name='Programs')
            db.session.add_all([dept_accounting, dept_admissions, dept_programs])
            db.session.flush()

            sa = SuperAdmin(name='Founder Admin', email='founder@ela.org', is_active=True)
            sa.set_password('Password123!')

            acct_staff = Staff(name='Alice Accountant', email='alice@ela.org', role='staff', is_active=True)
            acct_staff.set_password('Password123!')
            acct_staff.departments.append(dept_accounting)

            prog_staff = Staff(name='Bob Programs', email='bob@ela.org', role='staff', is_active=True)
            prog_staff.set_password('Password123!')
            prog_staff.departments.append(dept_programs)

            teacher = Staff(name='Clara Teacher', email='clara@ela.org', role='teacher', is_active=True)
            teacher.set_password('Password123!')

            parent = Parent(first_name='Pat', last_name='Parent', email='parent@example.com', phone='555-0100', is_active=True)
            parent.set_password('Password123!')

            student = Student(first_name='Sam', last_name='Student', date_of_birth=date(2019, 5, 1), grade_level='Pre-K')
            student.parents.append(parent)
            db.session.add_all([sa, acct_staff, prog_staff, teacher, parent, student])
            db.session.flush()

            account = StudentFinancialAccount(student_id=student.id)
            db.session.add(account)
            db.session.commit()

            self.student_id = student.id
            self.account_id = account.id
            self.parent_id = parent.id
            self.teacher_id = teacher.id
            self.tokens = {
                'superadmin': create_access_token(identity=sa.email, additional_claims={'id': sa.id, 'role': 'superadmin', 'name': sa.name}),
                'accounting': create_access_token(identity=acct_staff.email, additional_claims={'id': acct_staff.id, 'role': 'staff', 'name': acct_staff.name}),
                'programs': create_access_token(identity=prog_staff.email, additional_claims={'id': prog_staff.id, 'role': 'staff', 'name': prog_staff.name}),
                'teacher': create_access_token(identity=teacher.email, additional_claims={'id': teacher.id, 'role': 'teacher', 'name': teacher.name}),
                'parent': create_access_token(identity=parent.email, additional_claims={'id': parent.id, 'role': 'parent', 'name': parent.name}),
                'student': create_access_token(identity='sam@student.ela.org', additional_claims={'id': student.id, 'role': 'student', 'name': 'Sam Student'}),
            }

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    # 1. Teacher Login / Token Validation Bug Fix
    def test_01_teacher_token_works_without_immediate_logout(self):
        t_token = self.tokens['teacher']
        res_profile = self.client.get('/api/profile', headers=_auth(t_token))
        self.assertEqual(res_profile.status_code, 200)
        self.assertEqual(res_profile.get_json()['role'], 'teacher')

        res_notifs = self.client.get('/api/notifications', headers=_auth(t_token))
        self.assertEqual(res_notifs.status_code, 200)

        res_time = self.client.get('/api/payroll/my/time-entries', headers=_auth(t_token))
        self.assertEqual(res_time.status_code, 200)

    # 2. RBAC Allow-List Enforcement
    def test_02_parent_blocked_from_all_admin_and_billing_routes(self):
        p_token = self.tokens['parent']
        for path in [
            '/api/billing/plans',
            '/api/subsidies',
            '/api/admissions/leads',
            '/api/enrollment/forms',
            '/api/students',
            '/api/staff',
            '/api/departments',
            '/api/payroll/admin/pay/preview',
        ]:
            res = self.client.get(path, headers=_auth(p_token))
            self.assertEqual(res.status_code, 403, f"Parent should get 403 on {path}, got {res.status_code}")

    def test_03_teacher_blocked_from_billing_admissions_but_reads_students(self):
        t_token = self.tokens['teacher']
        self.assertEqual(self.client.get('/api/billing/plans', headers=_auth(t_token)).status_code, 403)
        self.assertEqual(self.client.get('/api/admissions/leads', headers=_auth(t_token)).status_code, 403)
        self.assertEqual(self.client.get('/api/enrollment/forms', headers=_auth(t_token)).status_code, 403)
        self.assertEqual(self.client.get('/api/students', headers=_auth(t_token)).status_code, 200)

    def test_04_department_scoping_on_billing(self):
        self.assertEqual(self.client.get('/api/billing/plans', headers=_auth(self.tokens['programs'])).status_code, 403)
        self.assertEqual(self.client.get('/api/billing/plans', headers=_auth(self.tokens['accounting'])).status_code, 200)
        self.assertEqual(self.client.get('/api/billing/plans', headers=_auth(self.tokens['superadmin'])).status_code, 200)

    def test_05_future_student_role_blocked_by_default(self):
        s_token = self.tokens['student']
        for path in ['/api/billing/plans', '/api/students', '/api/staff', '/api/boards']:
            res = self.client.get(path, headers=_auth(s_token))
            self.assertIn(res.status_code, (401, 403))

    # 3. Private Static Files & Student Document Download Auth
    def test_06_sensitive_static_paths_require_auth(self):
        self.assertEqual(self.client.get('/api/static/documents/secret_immunization.pdf').status_code, 401)
        self.assertEqual(self.client.get('/api/static/reports/financials.pdf').status_code, 401)
        self.assertEqual(self.client.get('/api/static/uploads/messaging/private.jpg').status_code, 401)
        self.assertEqual(self.client.get('/api/students/documents/download/secret.pdf').status_code, 401)

    # 4. Socket.IO Authentication
    def test_07_socketio_rejects_unauthenticated_and_accepts_jwt(self):
        unauth_client = socketio.test_client(self.app)
        self.assertFalse(unauth_client.is_connected())

        auth_client = socketio.test_client(self.app, auth={'token': self.tokens['teacher']})
        self.assertTrue(auth_client.is_connected())
        auth_client.disconnect()

    # 5. OTP Brute-Force Lockout
    def test_08_otp_brute_force_invalidates_after_5_attempts(self):
        with self.app.app_context():
            otp_rec = LoginOTP(
                email='clara@ela.org',
                otp='123456',
                role='teacher',
                claims={'id': self.teacher_id, 'role': 'teacher', 'name': 'Clara Teacher'},
                expiry=datetime.utcnow() + timedelta(minutes=10),
            )
            db.session.add(otp_rec)
            db.session.commit()

        for _ in range(4):
            res = self.client.post('/api/auth/verify-login-otp', json={'email': 'clara@ela.org', 'otp': '000000'})
            self.assertEqual(res.status_code, 400)

        res_5th = self.client.post('/api/auth/verify-login-otp', json={'email': 'clara@ela.org', 'otp': '000000'})
        self.assertEqual(res_5th.status_code, 429)

        res_real = self.client.post('/api/auth/verify-login-otp', json={'email': 'clara@ela.org', 'otp': '123456'})
        self.assertEqual(res_real.status_code, 400)

    # 6. Stripe Webhook Atomicity & Retry on Failure
    def test_09_stripe_webhook_rolls_back_and_returns_500_on_error(self):
        fake_event = {
            'id': 'evt_test_atomic_1',
            'type': 'payment_intent.succeeded',
            'data': {'object': {'id': 'pi_test_1', 'amount_received': 10000, 'metadata': {'student_id': str(self.student_id)}}}
        }

        class FakeStripe:
            class error:
                class SignatureVerificationError(Exception):
                    pass
            class Webhook:
                @staticmethod
                def construct_event(payload, sig, secret):
                    return fake_event

        with patch('app.routes.stripe_webhook_routes.stripe', FakeStripe):
            with patch('app.routes.stripe_webhook_routes._handle_payment_intent_succeeded', side_effect=RuntimeError('DB blip')):
                res = self.client.post('/api/stripe/webhook', data=b'{}', headers={'Stripe-Signature': 't=1,v1=sig'})
                self.assertEqual(res.status_code, 500)

        with self.app.app_context():
            self.assertIsNone(ProcessedStripeEvent.query.filter_by(event_id='evt_test_atomic_1').first())

        with patch('app.routes.stripe_webhook_routes.stripe', FakeStripe):
            res_ok = self.client.post('/api/stripe/webhook', data=b'{}', headers={'Stripe-Signature': 't=1,v1=sig'})
            self.assertEqual(res_ok.status_code, 200)

        with self.app.app_context():
            self.assertIsNotNone(ProcessedStripeEvent.query.filter_by(event_id='evt_test_atomic_1').first())
            self.assertIsNotNone(Payment.query.filter_by(stripe_payment_intent_id='pi_test_1').first())

    # 7. Parent Balance Excludes Void & Draft Invoices
    def test_10_parent_balance_excludes_draft_and_void_invoices(self):
        with self.app.app_context():
            inv_sent = Invoice(account_id=self.account_id, status='Sent')
            inv_sent.items.append(InvoiceItem(description='Tuition', amount=500.0))
            inv_void = Invoice(account_id=self.account_id, status='Void')
            inv_void.items.append(InvoiceItem(description='Voided Fee', amount=300.0))
            inv_draft = Invoice(account_id=self.account_id, status='Draft')
            inv_draft.items.append(InvoiceItem(description='Draft Fee', amount=200.0))
            db.session.add_all([inv_sent, inv_void, inv_draft])
            db.session.commit()

        captured = {}

        def fake_create_pi(**kwargs):
            captured['amount_in_cents'] = kwargs['amount_in_cents']
            class FakeIntent:
                id = 'pi_balance_check'
                status = 'requires_payment_method'
                client_secret = 'pi_secret_123'
            return FakeIntent()

        with patch('app.services.stripe_service.get_or_create_stripe_customer', return_value='cus_test'), \
             patch('app.services.stripe_service.create_payment_intent', side_effect=fake_create_pi):
            res = self.client.post(
                '/api/parent/create-payment-intent',
                json={'student_id': self.student_id},
                headers=_auth(self.tokens['parent']),
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(captured['amount_in_cents'], 50000)

    # 8. Payroll Duplicate Run Protection & No Fake Defaults
    def test_11_payroll_duplicate_run_blocked_and_no_fake_defaults(self):
        with self.app.app_context():
            new_staff = Staff(name='New Hire', email='newhire@ela.org')
            new_staff.set_password('Password123!')
            db.session.add(new_staff)
            db.session.commit()
            d = new_staff.to_dict()
            self.assertEqual(d['ssn_last4'], '')
            self.assertEqual(d['bank_routing'], '')
            self.assertEqual(d['bank_name'], '')
            self.assertEqual(d['manager_name'], '')

        payload = {
            'run_type': 'us_contractor',
            'pay_period_start': '2026-11-01',
            'pay_period_end': '2026-11-15',
            'items': [{'staff_id': self.teacher_id, 'hours_worked': 10, 'hourly_rate': 25}],
        }
        res1 = self.client.post('/api/payroll/admin/pay/run', json=payload, headers=_auth(self.tokens['superadmin']))
        self.assertEqual(res1.status_code, 201)
        res2 = self.client.post('/api/payroll/admin/pay/run', json=payload, headers=_auth(self.tokens['superadmin']))
        self.assertEqual(res2.status_code, 409)

    # 9. Board Detail Fast Serializer (N+1 elimination + custom fields + subtasks)
    def test_12_board_detail_serializer_loads_tasks_and_custom_fields(self):
        from app.models.board_model import Board, BoardGroup, BoardTask
        from app.models.board_model_extensions import BoardCustomField, TaskCustomFieldValue

        with self.app.app_context():
            b = Board(name='Tuition Details by Family')
            db.session.add(b)
            db.session.flush()
            g = BoardGroup(board_id=b.id, name='Active')
            cf = BoardCustomField(board_id=b.id, name='Grade Level', type='text')
            db.session.add_all([g, cf])
            db.session.flush()
            t = BoardTask(group_id=g.id, title='Smith Family')
            db.session.add(t)
            db.session.flush()
            db.session.add(TaskCustomFieldValue(task_id=t.id, field_id=cf.id, value_json='"3rd Grade"'))
            db.session.commit()
            pub_id = b.public_id

        res = self.client.get(f'/api/boards/{pub_id}', headers=_auth(self.tokens['superadmin']))
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(len(body['groups'][0]['tasks']), 1)
        self.assertIn('3rd Grade', body['groups'][0]['tasks'][0]['custom_field_values'].values())

    # 10. Stripe Connect Payroll Transfer Execution & Idempotency
    def test_13_stripe_connect_payroll_transfer_and_idempotency(self):
        with self.app.app_context():
            t = db.session.get(Staff, self.teacher_id)
            t.stripe_connect_account_id = 'acct_test_teacher_123'
            t.stripe_connect_onboarded = True
            db.session.commit()

        captured = {}

        class FakeTransfer:
            id = 'tr_test_payroll_999'

        def fake_transfer_create(**kwargs):
            captured.update(kwargs)
            return FakeTransfer()

        os.environ['STRIPE_SECRET_KEY'] = 'sk_test_mock_key'
        with patch('stripe.Transfer.create', side_effect=fake_transfer_create):
            res = self.client.post(
                '/api/payroll/admin/pay/run',
                json={
                    'run_type': 'us_contractor',
                    'pay_period_start': '2026-11-16',
                    'pay_period_end': '2026-11-30',
                    'execute_stripe_payouts': True,
                    'items': [{'staff_id': self.teacher_id, 'hours_worked': 10, 'hourly_rate': 30}],
                },
                headers=_auth(self.tokens['superadmin']),
            )
            self.assertEqual(res.status_code, 201)
            data = res.get_json()
            self.assertEqual(data['stripe_summary']['transfers_sent'], 1)
            self.assertEqual(data['items'][0]['stripe_transfer_id'], 'tr_test_payroll_999')
            self.assertEqual(data['items'][0]['payout_status'], 'paid')
            self.assertEqual(captured['amount'], 30000)
            self.assertEqual(captured['destination'], 'acct_test_teacher_123')
            self.assertTrue(captured['idempotency_key'].startswith('payroll_transfer_run_'))

    # 11. IT Department Can Add, Edit & Remove Staff (Cannot Self-Delete) + Serializer Sync
    def test_14_it_department_can_manage_staff_and_not_self_delete(self):
        with self.app.app_context():
            dept_it = Department(name='IT Department', dashboard_route='/admin/administration')
            dept_adm = Department(name='Admissions Department', dashboard_route='/admin/admissions')
            db.session.add_all([dept_it, dept_adm])
            db.session.flush()

            it_staff = Staff(name='Ivan IT', email='ivan@ela.org', role='staff', is_active=True)
            it_staff.set_password('Password123!')
            it_staff.departments.append(dept_it)

            adm_staff = Staff(name='Amy Admissions', email='amy@ela.org', role='staff', is_active=True)
            adm_staff.set_password('Password123!')
            adm_staff.departments.append(dept_adm)

            db.session.add_all([it_staff, adm_staff])
            db.session.commit()

            it_id = it_staff.id
            it_dict = it_staff.to_dict()
            self.assertEqual(it_dict['department_names'], ['IT Department'])
            self.assertEqual(it_dict['departments'], ['IT Department'])
            self.assertEqual(it_dict['dashboard_routes'], ['/admin/administration'])

            it_token = create_access_token(
                identity=it_staff.email,
                additional_claims={'id': it_staff.id, 'role': 'staff', 'name': it_staff.name},
            )
            adm_token = create_access_token(
                identity=adm_staff.email,
                additional_claims={'id': adm_staff.id, 'role': 'staff', 'name': adm_staff.name},
            )
            prog_dept_id = Department.query.filter_by(name='Programs').first().id

        # Unrelated department cannot create or delete staff
        res_denied = self.client.post(
            '/api/staff',
            json={'name': 'No Access', 'email': 'noaccess@ela.org', 'password': 'Password123!'},
            headers=_auth(adm_token),
        )
        self.assertEqual(res_denied.status_code, 403)

        # IT Department creates staff with clean defaults (no mock Marcus Cooper / 25.0)
        res_create = self.client.post(
            '/api/staff',
            json={
                'name': 'New Teacher',
                'email': 'newteacher@ela.org',
                'password': 'Password123!',
                'role': 'teacher',
                'department_ids': [prog_dept_id],
            },
            headers=_auth(it_token),
        )
        self.assertEqual(res_create.status_code, 201)
        created = res_create.get_json()
        self.assertEqual(created['manager_name'], '')
        self.assertEqual(created['hourly_rate'], 0.0)
        created_id = created['id']

        # IT Department updates staff
        res_update = self.client.put(
            f'/api/staff/{created_id}',
            json={'name': 'Updated Teacher', 'department_ids': [prog_dept_id]},
            headers=_auth(it_token),
        )
        self.assertEqual(res_update.status_code, 200)
        self.assertEqual(res_update.get_json()['name'], 'Updated Teacher')

        # IT Department cannot delete own account
        res_self_del = self.client.delete(f'/api/staff/{it_id}', headers=_auth(it_token))
        self.assertEqual(res_self_del.status_code, 400)

        # Admissions cannot delete staff
        res_adm_del = self.client.delete(f'/api/staff/{created_id}', headers=_auth(adm_token))
        self.assertEqual(res_adm_del.status_code, 403)

        # IT Department deletes another staff member
        res_del = self.client.delete(f'/api/staff/{created_id}', headers=_auth(it_token))
        self.assertEqual(res_del.status_code, 200)

    # 12. Stripe Connect Accounts v2 Onboarding & Status Check
    def test_15_stripe_connect_v2_onboarding_and_status(self):
        class FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload
                self.ok = 200 <= status_code < 300
                self.text = str(payload)

            def json(self):
                return self._payload

        post_calls = []
        get_calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            post_calls.append({'url': url, 'headers': headers, 'json': json})
            if url.endswith('/v2/core/accounts'):
                return FakeResp(200, {'id': 'acct_v2_teacher_001'})
            if url.endswith('/v2/core/account_links'):
                return FakeResp(200, {'url': 'https://connect.stripe.com/setup/v2/test_link'})
            return FakeResp(404, {'error': {'message': 'Unknown endpoint'}})

        def fake_get(url, headers=None, params=None, timeout=None):
            get_calls.append({'url': url, 'headers': headers, 'params': params})
            return FakeResp(200, {
                'id': 'acct_v2_teacher_001',
                'configuration': {
                    'recipient': {
                        'capabilities': {
                            'stripe_balance': {
                                'stripe_transfers': {'status': 'active'}
                            }
                        }
                    }
                },
                'requirements': {
                    'entries': [],
                    'summary': {'minimum_deadline': {'status': 'none'}},
                },
            })

        os.environ['STRIPE_SECRET_KEY'] = 'sk_test_mock_v2_key'
        with patch('app.utils.stripe_connect.requests.post', side_effect=fake_post), \
             patch('app.utils.stripe_connect.requests.get', side_effect=fake_get):
            res_onboard = self.client.post(
                '/api/payroll/my/stripe-connect/onboard',
                headers={'Authorization': f"Bearer {self.tokens['teacher']}", 'Origin': 'https://staging-app.elaaschool.org'},
            )
            self.assertEqual(res_onboard.status_code, 200)
            onboard_data = res_onboard.get_json()
            self.assertEqual(onboard_data['stripe_connect_account_id'], 'acct_v2_teacher_001')
            self.assertEqual(onboard_data['url'], 'https://connect.stripe.com/setup/v2/test_link')

            # Verify exact v2 payloads
            acct_req = post_calls[0]['json']
            self.assertTrue(acct_req['configuration']['recipient']['capabilities']['stripe_balance']['stripe_transfers']['requested'])
            link_req = post_calls[1]['json']
            self.assertEqual(link_req['account'], 'acct_v2_teacher_001')
            self.assertEqual(link_req['use_case']['account_onboarding']['configurations'], ['recipient'])

            res_status = self.client.get(
                '/api/payroll/my/stripe-connect/status',
                headers=_auth(self.tokens['teacher']),
            )
            self.assertEqual(res_status.status_code, 200)
            status_data = res_status.get_json()
            self.assertTrue(status_data['connected'])
            self.assertTrue(status_data['payouts_enabled'])
            self.assertEqual(status_data['transfers_status'], 'active')

    # 13. Recurring Invoice Cron CLI Waits for Email Threads & Avoids Duplicates
    def test_16_generate_invoices_cli_waits_for_emails_and_is_idempotent(self):
        due_date_past = date.today() - timedelta(days=4)
        with self.app.app_context():
            sub = Subscription(
                account_id=self.account_id,
                plan_name='Phase 2 Tuition',
                status='Active',
                cycle='Monthly',
                start_date=due_date_past,
                invoice_generation_day=10,
                due_day=15,
                next_invoice_date=due_date_past,
                items_json=[{'description': 'Phase 2 Tuition', 'amount': 450.0}],
            )
            db.session.add(sub)
            db.session.commit()
            sub_id = sub.id

        email_calls = []
        joined = []

        class FakeThread:
            def join(self, timeout=None):
                joined.append(timeout)

        def fake_send_email(**kwargs):
            email_calls.append(kwargs)
            return FakeThread()

        runner = self.app.test_cli_runner()
        with patch('app.scheduled_tasks.send_email_in_background', side_effect=fake_send_email):
            res1 = runner.invoke(args=['generate-invoices'])
            self.assertEqual(res1.exit_code, 0)
            res2 = runner.invoke(args=['generate-invoices'])
            self.assertEqual(res2.exit_code, 0)

        self.assertEqual(len(email_calls), 1)
        self.assertEqual(email_calls[0]['sender_email'], 'accounting@ela-academy.org')
        self.assertEqual(email_calls[0]['recipients'], ['parent@example.com'])
        self.assertEqual(len(joined), 1)

        with self.app.app_context():
            invoices = Invoice.query.filter_by(account_id=self.account_id).all()
            self.assertEqual(len(invoices), 1)
            self.assertEqual(invoices[0].status, 'Sent')
            self.assertEqual(invoices[0].total_amount, 450.0)
            refreshed_sub = db.session.get(Subscription, sub_id)
            self.assertGreater(refreshed_sub.next_invoice_date, date.today())

    # 14. Saved Card PaymentIntents Always Disable Redirects & Preserve On-Session Return URL
    def test_17_saved_card_payment_intent_sets_allow_redirects_never_and_return_url(self):
        from app.services import stripe_service

        calls = []

        class FakeIntent:
            id = 'pi_test_pm_123'
            status = 'succeeded'
            client_secret = 'pi_secret_pm_123'

        def fake_create(**kwargs):
            calls.append(kwargs)
            return FakeIntent()

        os.environ['STRIPE_SECRET_KEY'] = 'sk_test_mock_key'
        with patch('app.services.stripe_service.stripe.PaymentIntent.create', side_effect=fake_create):
            with self.app.app_context():
                # 1. New card (unconfirmed)
                stripe_service.create_payment_intent(amount_in_cents=5000, customer_id='cus_1')
                # 2. Saved card on-session confirmation
                stripe_service.create_payment_intent(
                    amount_in_cents=5000,
                    customer_id='cus_1',
                    payment_method_id='pm_test_123',
                    confirm=True,
                    off_session=False,
                    return_url='https://app.elaaschool.org/parent/payments',
                )
                # 3. Saved card off-session admin charge (must NOT pass return_url)
                stripe_service.create_payment_intent(
                    amount_in_cents=5000,
                    customer_id='cus_1',
                    payment_method_id='pm_test_123',
                    confirm=True,
                    off_session=True,
                )

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0]['automatic_payment_methods'], {'enabled': True, 'allow_redirects': 'never'})
        self.assertNotIn('payment_method', calls[0])

        self.assertEqual(calls[1]['automatic_payment_methods'], {'enabled': True, 'allow_redirects': 'never'})
        self.assertEqual(calls[1]['payment_method'], 'pm_test_123')
        self.assertIs(calls[1]['confirm'], True)
        self.assertEqual(calls[1]['return_url'], 'https://app.elaaschool.org/parent/payments')

        self.assertEqual(calls[2]['automatic_payment_methods'], {'enabled': True, 'allow_redirects': 'never'})
        self.assertEqual(calls[2]['payment_method'], 'pm_test_123')
        self.assertIs(calls[2]['off_session'], True)
        self.assertIs(calls[2]['confirm'], True)
        self.assertNotIn('return_url', calls[2])


if __name__ == '__main__':
    unittest.main()
