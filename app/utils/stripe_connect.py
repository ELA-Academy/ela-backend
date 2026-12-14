"""
Stripe Connect Accounts v2 helpers for staff/contractor payout onboarding & status checks.

Uses Stripe REST API v2 (`/v2/core/accounts`, `/v2/core/account_links`) via `requests`
so connected accounts use the modern `recipient` configuration and `stripe_transfers`
capability regardless of local `stripe` SDK version.
"""

import os
import requests

STRIPE_API_BASE = "https://api.stripe.com"
STRIPE_V2_VERSION = os.getenv("STRIPE_V2_API_VERSION", "2026-11-18.endive")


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
            return err.get("message") or resp.text
        return str(err) or resp.text
    except Exception:
        return getattr(resp, "text", "") or f"HTTP {resp.status_code}"


def create_connect_account(api_key, *, email, display_name, staff_id, country="US"):
    """Creates a Stripe Connect v2 recipient account with Express dashboard and transfers requested."""
    payload = {
        "contact_email": email,
        "display_name": display_name or email,
        "identity": {"country": country},
        "dashboard": "express",
        "defaults": {
            "responsibilities": {
                "fees_collector": "application",
                "losses_collector": "application",
            }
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
    """Generates a single-use Stripe onboarding URL for a v2 (or fallback v1) connected account."""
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

    # Fallback for legacy v1 Express connected accounts if any already exist
    try:
        import stripe as _stripe
        _stripe.api_key = api_key
        link = _stripe.AccountLink.create(
            account=account_id,
            refresh_url=refresh_url,
            return_url=return_url,
            type="account_onboarding",
        )
        return link.url
    except Exception:
        raise RuntimeError(err_msg)


def get_connect_account_status(api_key, account_id):
    """Returns payouts_enabled, details_submitted, and transfers_status for a v2 or v1 connected account."""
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
        payouts_enabled = transfers_status == "active"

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
            "transfers_status": transfers_status or "pending",
        }

    # Fallback for legacy v1 connected accounts
    import stripe as _stripe
    _stripe.api_key = api_key
    acct = _stripe.Account.retrieve(account_id)
    payouts_enabled = bool(getattr(acct, "payouts_enabled", False) or getattr(acct, "details_submitted", False))
    return {
        "payouts_enabled": payouts_enabled,
        "details_submitted": bool(getattr(acct, "details_submitted", False)),
        "transfers_status": "active" if payouts_enabled else "pending",
    }
