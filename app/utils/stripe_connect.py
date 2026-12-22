"""
Stripe Connect Accounts v2 helpers for white-labeled direct-to-bank contractor payouts.

Staff/contractors NEVER open or log into a Stripe account (`"dashboard": "none"`).
Instead, ELA Academy collects their US bank routing/account number and verification details
directly inside the app and provisions a silent Stripe v2 recipient subaccount with an
attached external US bank account for automated ACH payouts.
"""

from datetime import datetime, timezone
import os
import re
import requests

STRIPE_API_BASE = "https://api.stripe.com"
STRIPE_V2_VERSION = os.getenv("STRIPE_V2_API_VERSION", "2026-11-18.endive")

US_STATE_MAP = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "district of columbia": "DC", "washington dc": "DC", "florida": "FL",
    "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY",
    "louisiana": "LA", "maine": "ME", "maryland": "MD", "massachusetts": "MA",
    "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO",
    "montana": "MT", "nebraska": "NE", "nevada": "NV", "new hampshire": "NH",
    "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI",
    "south carolina": "SC", "south dakota": "SD", "tennessee": "TN",
    "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "puerto rico": "PR",
}
VALID_US_STATE_CODES = set(US_STATE_MAP.values())


class StripeAccountNotFoundError(RuntimeError):
    """Raised when a stored Stripe Connect account ID does not exist in the current mode."""


def _v2_headers(api_key):
    return {
        "Authorization": f"Bearer {api_key}",
        "Stripe-Version": STRIPE_V2_VERSION,
        "Content-Type": "application/json",
    }


def _extract_stripe_error(resp):
    try:
        payload = resp.json() or {}
        err = payload.get("error") or {}
        if isinstance(err, dict):
            return err.get("user_message") or err.get("message") or resp.text
        return str(err) or resp.text
    except Exception:
        return getattr(resp, "text", "") or f"HTTP {resp.status_code}"


def normalize_us_state(raw_state):
    cleaned = (raw_state or "").strip()
    if not cleaned:
        return ""
    upper = cleaned.upper()
    if upper in VALID_US_STATE_CODES:
        return upper
    return US_STATE_MAP.get(cleaned.lower(), upper[:2])


def normalize_us_phone(raw_phone):
    digits = re.sub(r"\D", "", str(raw_phone or ""))
    if len(digits) == 10:
        digits = "1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        # Replace fictional 555-555 subscriber range if typed in dev/testing
        if digits[1:4] == "555":
            return None
        return f"+{digits}"
    if str(raw_phone or "").strip().startswith("+") and len(digits) >= 10:
        return f"+{digits}"
    return None


def parse_dob_parts(raw_dob):
    s = (raw_dob or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(s[:10], fmt)
            return {"year": dt.year, "month": dt.month, "day": dt.day}
        except ValueError:
            continue
    return None


def split_legal_name(full_name):
    parts = [p for p in (full_name or "").strip().split() if p]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], parts[0]
    return parts[0], " ".join(parts[1:])


def provision_direct_bank_recipient(
    api_key,
    *,
    staff_id,
    email,
    legal_name,
    routing_number,
    account_number,
    account_type="Checking",
    bank_name="",
    dob_str="",
    ssn_last4="",
    phone="",
    address=None,
    client_ip="127.0.0.1",
    existing_account_id=None,
    business_url="https://elaaschool.org",
):
    """
    Creates or updates a silent white-labeled Stripe Connect v2 recipient account
    (`dashboard: "none"`) and attaches the contractor's US bank account directly,
    requiring ZERO Stripe account creation or redirect by the staff member.
    """
    import stripe as _stripe
    _stripe.api_key = api_key

    clean_routing = re.sub(r"\D", "", str(routing_number or ""))
    clean_acct_num = re.sub(r"\D", "", str(account_number or ""))
    if len(clean_routing) != 9:
        raise ValueError("Please enter a valid 9-digit US bank routing number.")
    if len(clean_acct_num) < 4 or len(clean_acct_num) > 17:
        raise ValueError("Please enter a valid US bank account number.")

    given_name, surname = split_legal_name(legal_name)
    if not given_name or not surname:
        raise ValueError("Account holder's first and last legal name are required.")

    addr = address or {}
    line1 = (addr.get("street") or addr.get("line1") or "").strip()
    city = (addr.get("city") or "").strip()
    state = normalize_us_state(addr.get("state"))
    postal_code = re.sub(r"[^\d-]", "", str(addr.get("zip") or addr.get("postal_code") or "")).strip()

    if not line1 or not city or not state or not postal_code:
        raise ValueError("US street address, city, 2-letter state, and ZIP code are required for direct deposit verification.")
    if state not in VALID_US_STATE_CODES:
        raise ValueError(f"'{state}' is not a valid 2-letter US state code (e.g. TX, CA, NY).")

    dob_parts = parse_dob_parts(dob_str)
    if not dob_parts:
        raise ValueError("Date of birth is required for US direct deposit verification.")

    clean_ssn4 = re.sub(r"\D", "", str(ssn_last4 or ""))[-4:]
    if len(clean_ssn4) != 4:
        raise ValueError("Last 4 digits of SSN are required for US direct deposit verification.")

    e164_phone = normalize_us_phone(phone)
    if not e164_phone:
        # Use a compliant US fallback phone only in Stripe test mode if staff phone is missing/555
        if str(api_key).startswith("sk_test_"):
            e164_phone = "+12025550123"
        else:
            raise ValueError("A valid 10-digit US phone number is required for direct deposit verification.")

    safe_ip = (client_ip or "").split(",")[0].strip()
    if not safe_ip or safe_ip in ("localhost", "::1"):
        safe_ip = "127.0.0.1"

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    individual_block = {
        "given_name": given_name,
        "surname": surname,
        "email": email,
        "phone": e164_phone,
        "date_of_birth": dob_parts,
        "address": {
            "line1": line1,
            "city": city,
            "state": state,
            "postal_code": postal_code,
            "country": "US",
        },
        "id_numbers": [{"type": "us_ssn_last_4", "value": clean_ssn4}],
    }

    acct_id = None
    if existing_account_id:
        check_resp = requests.get(
            f"{STRIPE_API_BASE}/v2/core/accounts/{existing_account_id}",
            headers=_v2_headers(api_key),
            timeout=20,
        )
        if check_resp.ok:
            existing_data = check_resp.json() or {}
            # Only reuse if it is already a white-label dashboard=none account
            if existing_data.get("dashboard") == "none" and not existing_data.get("closed"):
                acct_id = existing_account_id

    if acct_id:
        update_payload = {
            "contact_email": email,
            "display_name": legal_name,
            "identity": {
                "attestations": {
                    "terms_of_service": {
                        "account": {"date": now_iso, "ip": safe_ip}
                    }
                },
                "individual": individual_block,
            },
            "defaults": {
                "currency": "usd",
                "profile": {
                    "business_url": business_url,
                    "product_description": "Independent contractor / educator services for ELA Academy",
                },
            },
            "configuration": {
                "recipient": {
                    "capabilities": {
                        "stripe_balance": {
                            "stripe_transfers": {"requested": True}
                        }
                    }
                }
            },
            "metadata": {"staff_id": str(staff_id), "email": email},
        }
        up_resp = requests.post(
            f"{STRIPE_API_BASE}/v2/core/accounts/{acct_id}",
            headers=_v2_headers(api_key),
            json=update_payload,
            timeout=25,
        )
        if not up_resp.ok:
            raise RuntimeError(_extract_stripe_error(up_resp))
    else:
        create_payload = {
            "contact_email": email,
            "display_name": legal_name,
            "identity": {
                "country": "US",
                "entity_type": "individual",
                "attestations": {
                    "terms_of_service": {
                        "account": {"date": now_iso, "ip": safe_ip}
                    }
                },
                "individual": individual_block,
            },
            "dashboard": "none",
            "defaults": {
                "currency": "usd",
                "profile": {
                    "business_url": business_url,
                    "product_description": "Independent contractor / educator services for ELA Academy",
                },
                "responsibilities": {
                    "fees_collector": "application",
                    "losses_collector": "application",
                },
            },
            "configuration": {
                "recipient": {
                    "capabilities": {
                        "stripe_balance": {
                            "stripe_transfers": {"requested": True}
                        }
                    }
                }
            },
            "metadata": {"staff_id": str(staff_id), "email": email},
        }
        cr_resp = requests.post(
            f"{STRIPE_API_BASE}/v2/core/accounts",
            headers=_v2_headers(api_key),
            json=create_payload,
            timeout=25,
        )
        if not cr_resp.ok:
            raise RuntimeError(_extract_stripe_error(cr_resp))
        acct_id = (cr_resp.json() or {}).get("id")
        if not acct_id:
            raise RuntimeError("Stripe recipient provisioning did not return an account ID.")

    # Attach external US bank account as default USD payout destination
    try:
        existing_banks = _stripe.Account.list_external_accounts(acct_id, object="bank_account", limit=10)
        old_bank_ids = [b.id for b in getattr(existing_banks, "data", [])]
    except Exception:
        old_bank_ids = []

    ext_bank = _stripe.Account.create_external_account(
        acct_id,
        external_account={
            "object": "bank_account",
            "country": "US",
            "currency": "usd",
            "routing_number": clean_routing,
            "account_number": clean_acct_num,
            "account_holder_name": legal_name,
            "account_holder_type": "individual",
            "default_for_currency": True,
            "metadata": {
                "staff_id": str(staff_id),
                "account_type": account_type or "Checking",
            },
        },
    )

    for old_id in old_bank_ids:
        if old_id != ext_bank.id:
            try:
                _stripe.Account.delete_external_account(acct_id, old_id)
            except Exception:
                pass

    detected_bank_name = (bank_name or "").strip() or getattr(ext_bank, "bank_name", "") or "US Bank"
    detected_last4 = getattr(ext_bank, "last4", "") or clean_acct_num[-4:]

    status_info = get_connect_account_status(api_key, acct_id)
    return {
        "account_id": acct_id,
        "external_bank_id": ext_bank.id,
        "bank_name": detected_bank_name,
        "bank_last4": detected_last4,
        "routing_number": clean_routing,
        "payouts_enabled": bool(status_info.get("payouts_enabled") or status_info.get("details_submitted")),
        "transfers_status": status_info.get("transfers_status", "active"),
    }


def create_connect_account(api_key, *, email, display_name, staff_id, country="US"):
    """Creates a white-labeled Stripe Connect v2 recipient account (`dashboard: none`)."""
    payload = {
        "contact_email": email,
        "display_name": display_name or email,
        "identity": {"country": country, "entity_type": "individual"},
        "dashboard": "none",
        "defaults": {
            "currency": "usd",
            "profile": {
                "business_url": "https://elaaschool.org",
                "product_description": "Independent contractor / educator services for ELA Academy",
            },
            "responsibilities": {
                "fees_collector": "application",
                "losses_collector": "application",
            },
        },
        "configuration": {
            "recipient": {
                "capabilities": {
                    "stripe_balance": {
                        "stripe_transfers": {"requested": True}
                    }
                }
            }
        },
        "metadata": {"staff_id": str(staff_id), "email": email},
    }
    resp = requests.post(
        f"{STRIPE_API_BASE}/v2/core/accounts",
        headers=_v2_headers(api_key),
        json=payload,
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(_extract_stripe_error(resp))
    data = resp.json() or {}
    acct_id = data.get("id")
    if not acct_id:
        raise RuntimeError("Stripe v2 account creation succeeded without returning an account ID.")
    return acct_id


def create_onboarding_link(api_key, *, account_id, refresh_url, return_url):
    """Legacy onboarding link fallback if ever invoked for older Express accounts."""
    payload = {
        "account": account_id,
        "use_case": {
            "type": "account_onboarding",
            "account_onboarding": {
                "configurations": ["recipient"],
                "refresh_url": refresh_url,
                "return_url": return_url,
                "collection_options": {"fields": "eventually_due"},
            },
        },
    }
    resp = requests.post(
        f"{STRIPE_API_BASE}/v2/core/account_links",
        headers=_v2_headers(api_key),
        json=payload,
        timeout=20,
    )
    if resp.ok:
        data = resp.json() or {}
        if data.get("url"):
            return data["url"]
        raise RuntimeError("Stripe v2 account link response missing URL.")

    err_msg = _extract_stripe_error(resp)
    if resp.status_code == 404 or "no such account" in err_msg.lower():
        raise StripeAccountNotFoundError(err_msg)
    raise RuntimeError(err_msg)


def get_connect_account_status(api_key, account_id):
    """Returns payouts_enabled, details_submitted, and transfers_status for a connected recipient."""
    import stripe as _stripe
    _stripe.api_key = api_key

    v1_payouts_enabled = False
    try:
        v1_acct = _stripe.Account.retrieve(account_id)
        v1_payouts_enabled = bool(getattr(v1_acct, "payouts_enabled", False))
    except Exception:
        pass

    resp = requests.get(
        f"{STRIPE_API_BASE}/v2/core/accounts/{account_id}",
        headers=_v2_headers(api_key),
        params=[("include[0]", "configuration.recipient"), ("include[1]", "requirements")],
        timeout=20,
    )
    if resp.ok:
        data = resp.json() or {}
        transfers_status = (
            (((data.get("configuration") or {}).get("recipient") or {}).get("capabilities") or {})
            .get("stripe_balance") or {}
        ).get("stripe_transfers", {}).get("status")
        payouts_enabled = v1_payouts_enabled or (transfers_status == "active")

        req = data.get("requirements") or {}
        req_entries = req.get("entries") or []
        min_status = ((req.get("summary") or {}).get("minimum_deadline") or {}).get("status")
        details_submitted = (
            payouts_enabled
            or (transfers_status == "pending")
            or (len(req_entries) == 0 and min_status not in ("currently_due", "past_due"))
        )
        return {
            "payouts_enabled": payouts_enabled,
            "details_submitted": details_submitted,
            "transfers_status": "active" if payouts_enabled else (transfers_status or "pending"),
            "requirements_due": [e.get("description") for e in req_entries if e.get("description")],
        }

    return {
        "payouts_enabled": v1_payouts_enabled,
        "details_submitted": v1_payouts_enabled,
        "transfers_status": "active" if v1_payouts_enabled else "pending",
        "requirements_due": [],
    }
