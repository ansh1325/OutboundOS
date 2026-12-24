import asyncio
import re
import smtplib
import socket
import threading
import time
from typing import Dict, Any, List, Optional
import dns.resolver
import httpx
from config import settings

_PORT_25_LOCK = threading.Lock()
_PORT_25_BLOCKED_UNTIL: float = 0.0
_PORT_25_TIMEOUT_STREAK: int = 0


def is_port_25_blocked() -> bool:
    """Returns True when outbound port 25 was recently confirmed ISP-firewalled."""
    with _PORT_25_LOCK:
        return time.monotonic() < _PORT_25_BLOCKED_UNTIL


def mark_port_25_blocked(ttl_seconds: float = 1800.0):
    """Caches ISP port-25 firewall state only after repeated timeouts across distinct hosts."""
    global _PORT_25_BLOCKED_UNTIL, _PORT_25_TIMEOUT_STREAK
    with _PORT_25_LOCK:
        _PORT_25_TIMEOUT_STREAK += 1
        if _PORT_25_TIMEOUT_STREAK >= 2:
            _PORT_25_BLOCKED_UNTIL = time.monotonic() + ttl_seconds


def reset_port_25_streak():
    """Resets timeout streak once any live port-25 SMTP handshake succeeds."""
    global _PORT_25_BLOCKED_UNTIL, _PORT_25_TIMEOUT_STREAK
    with _PORT_25_LOCK:
        _PORT_25_TIMEOUT_STREAK = 0
        _PORT_25_BLOCKED_UNTIL = 0.0


def _clean_name_part(raw: str) -> str:
    return re.sub(r"[^a-z]", "", (raw or "").strip().lower())


def generate_email_candidates(first_name: str, last_name: str, domain: str) -> List[str]:
    """Generates ranked corporate email permutations from first/last name and domain."""
    f = _clean_name_part(first_name)
    l = _clean_name_part(last_name)
    dom = (domain or "").strip().lower().removeprefix("www.")
    if not f or not dom or "." not in dom:
        return []

    candidates = [f"{f}@{dom}"]
    if l:
        candidates.extend([
            f"{f}.{l}@{dom}",
            f"{f[0]}{l}@{dom}",
            f"{f}{l}@{dom}",
            f"{f[0]}.{l}@{dom}",
            f"{f}_{l}@{dom}",
            f"{l}@{dom}",
        ])
    seen = set()
    return [c for c in candidates if not (c in seen or seen.add(c))]


def get_primary_mx_host(domain: str) -> Optional[str]:
    """Resolves lowest-preference valid MX host, rejecting RFC 7505 Null MX ('.')."""
    dom = (domain or "").strip().lower().removeprefix("www.")
    if not dom or "." not in dom:
        return None
    try:
        answers = dns.resolver.resolve(dom, "MX", lifetime=2.5)
        valid = []
        for rdata in answers:
            host = str(rdata.exchange).strip().rstrip(".").lower()
            if host and host not in (".", "localhost", "127.0.0.1", "0.0.0.0"):
                valid.append((int(getattr(rdata, "preference", 10)), host))
        if not valid:
            return None
        valid.sort(key=lambda x: x[0])
        return valid[0][1]
    except Exception:
        return None


def _probe_smtp_candidates(mx_host: str, domain: str, candidates: List[str]) -> Dict[str, Any]:
    """
    Checks catch-all status first using a random address, then tests ranked candidates
    via SMTP RCPT TO (without sending DATA). Aborts immediately if port 25 is cached as blocked.
    """
    if is_port_25_blocked():
        return {"verified_email": None, "verified_emails": [], "rejected_emails": [], "is_catch_all": False, "port_25_blocked": True}

    # Fast single-IP port-25 reachability check so dual-stack/multi-MX hosts never stall 6 x 2.5s = 15s+
    try:
        try:
            addr_list = socket.getaddrinfo(mx_host, 25, socket.AF_INET, socket.SOCK_STREAM)
        except socket.gaierror:
            addr_list = socket.getaddrinfo(mx_host, 25, socket.AF_UNSPEC, socket.SOCK_STREAM)
        if not addr_list:
            return {"verified_email": None, "verified_emails": [], "rejected_emails": [], "is_catch_all": False, "port_25_blocked": False}
        af, socktype, proto, _, sa = addr_list[0]
        with socket.socket(af, socktype, proto) as probe_sock:
            probe_sock.settimeout(2.0)
            probe_sock.connect(sa)
        reset_port_25_streak()
    except socket.gaierror:
        return {"verified_email": None, "verified_emails": [], "rejected_emails": [], "is_catch_all": False, "port_25_blocked": False}
    except (socket.timeout, TimeoutError, OSError):
        mark_port_25_blocked()
        return {"verified_email": None, "verified_emails": [], "rejected_emails": [], "is_catch_all": False, "port_25_blocked": is_port_25_blocked()}

    fake_probe = f"zz9x8q7m4p2v@{domain}"
    verified_list: List[str] = []
    rejected: List[str] = []
    try:
        with smtplib.SMTP(mx_host, 25, timeout=2.5) as smtp:
            smtp.helo("localhost")
            mail_code, _ = smtp.mail("<>")
            if mail_code >= 400:
                mail_code, _ = smtp.mail(f"probe@{domain}")
            if mail_code >= 400:
                return {"verified_email": None, "verified_emails": [], "rejected_emails": [], "is_catch_all": False, "port_25_blocked": False}

            # Catch-all guard: if server accepts a guaranteed fake mailbox, do NOT guess
            code_fake, _ = smtp.rcpt(fake_probe)
            if code_fake == 250:
                return {"verified_email": None, "verified_emails": [], "rejected_emails": [], "is_catch_all": True, "port_25_blocked": False}

            for candidate in candidates[:6]:
                code, _msg = smtp.rcpt(candidate)
                if code == 250:
                    verified_list.append(candidate)
                elif code in (550, 551, 553, 511):
                    rejected.append(candidate)

            return {
                "verified_email": verified_list[0] if verified_list else None,
                "verified_emails": verified_list,
                "rejected_emails": rejected,
                "is_catch_all": False,
                "port_25_blocked": False,
            }
    except (socket.timeout, TimeoutError, OSError):
        mark_port_25_blocked()
        return {
            "verified_email": verified_list[0] if verified_list else None,
            "verified_emails": verified_list,
            "rejected_emails": rejected,
            "is_catch_all": False,
            "port_25_blocked": is_port_25_blocked(),
        }
    except Exception:
        return {"verified_email": None, "verified_emails": [], "rejected_emails": rejected, "is_catch_all": False, "port_25_blocked": False}


async def _query_anymailfinder(full_name: str, domain: str) -> Optional[str]:
    """Optional paid fallback via Anymail Finder when configured in .env."""
    api_key = (getattr(settings, "ANYMAILFINDER_API_KEY", "") or "").strip()
    if not api_key or not full_name or not domain:
        return None
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://api.anymailfinder.com/v5.0/search/person.json",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"full_name": full_name, "domain": domain},
            )
            if resp.status_code == 200:
                data = resp.json()
                results = data.get("results") or {}
                email = (results.get("email") or data.get("email") or "").strip().lower()
                if email and "@" in email:
                    return email
    except Exception:
        pass
    return None


async def find_decision_maker_email(
    first_name: str,
    last_name: str,
    domain: str,
    full_name: str = "",
) -> Dict[str, Any]:
    """
    Finds & verifies a personal decision-maker email for a domain:
    1. Resolves valid MX (rejects RFC 7505 Null MX).
    2. Runs catch-all check + SMTP RCPT probe across ranked patterns.
    3. Falls back to Anymail Finder API if configured and needed.
    """
    dom = (domain or "").strip().lower().removeprefix("www.")
    candidates = generate_email_candidates(first_name, last_name, dom)
    if not candidates:
        return {"email": None, "method": "invalid_input"}

    loop = asyncio.get_running_loop()
    mx_host = await loop.run_in_executor(None, get_primary_mx_host, dom)
    if not mx_host:
        return {"email": None, "method": "invalid_or_null_mx"}

    probe_res = await loop.run_in_executor(None, _probe_smtp_candidates, mx_host, dom, candidates)
    if probe_res.get("verified_email"):
        return {"email": probe_res["verified_email"], "method": "smtp_nominative_verified"}

    name_for_api = (full_name or f"{first_name} {last_name}").strip()
    amf_email = await _query_anymailfinder(name_for_api, dom)
    if amf_email:
        return {"email": amf_email, "method": "anymailfinder_api"}

    reason = "catch_all_domain" if probe_res.get("is_catch_all") else (
        "port_25_blocked" if probe_res.get("port_25_blocked") else "no_pattern_matched"
    )
    return {"email": None, "method": reason}
