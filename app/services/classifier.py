import re

from app.models.ticket import TicketCategory, TicketPriority
from app.schemas.ticket import ClassificationResult

_CATEGORY_RULES: list[tuple[TicketCategory, tuple[str, ...]]] = [
    (
        TicketCategory.SECURITY,
        (
            "security incident",
            "data leak",
            "brute force",
            "2fa bypass",
            "unauthorized",
            "compromised",
            "ransomware",
            "vulnerability",
            "phishing",
            "suspicious",
            "malware",
            "exploit",
            "breach",
            "hacked",
            "hack",
            "ddos",
            "leak",
            "cve",
        ),
    ),
    (
        TicketCategory.BILLING,
        (
            "double charge",
            "cancel plan",
            "credit card",
            "overcharged",
            "subscription",
            "payment",
            "invoice",
            "billing",
            "refund",
            "charged",
            "charge",
            "receipt",
            "renewal",
            "pricing",
            "payout",
        ),
    ),
    (
        TicketCategory.ACCOUNT,
        (
            "reset password",
            "cannot sign in",
            "email change",
            "locked out",
            "verification",
            "permissions",
            "password",
            "lockout",
            "username",
            "account",
            "profile",
            "sign up",
            "signup",
            "login",
            "2fa",
            "mfa",
        ),
    ),
    (
        TicketCategory.TECHNICAL,
        (
            "stack trace",
            "not loading",
            "integration",
            "connection",
            "exception",
            "database",
            "downtime",
            "timeout",
            "latency",
            "webhook",
            "outage",
            "server",
            "broken",
            "crash",
            "error",
            "sync",
            "slow",
            "bug",
            "api",
            "500",
            "502",
            "503",
        ),
    ),
]

_PRIORITY_RULES: list[tuple[TicketPriority, tuple[str, ...]]] = [
    (
        TicketPriority.CRITICAL,
        (
            "production down",
            "complete outage",
            "security incident",
            "system down",
            "all users",
            "ransomware",
            "compromised",
            "data loss",
            "emergency",
            "critical",
            "breach",
            "outage",
            "sev1",
            "p0",
        ),
    ),
    (
        TicketPriority.HIGH,
        (
            "payment failed",
            "double charge",
            "high priority",
            "immediately",
            "unauthorized",
            "overcharged",
            "cannot work",
            "locked out",
            "blocked",
            "urgent",
            "crash",
            "broken",
            "asap",
            "down",
            "500",
        ),
    ),
    (
        TicketPriority.MEDIUM,
        (
            "password",
            "timeout",
            "latency",
            "invoice",
            "problem",
            "refund",
            "failed",
            "error",
            "issue",
            "login",
            "slow",
            "bug",
        ),
    ),
    (
        TicketPriority.LOW,
        (
            "feature request",
            "documentation",
            "suggestion",
            "question",
            "cosmetic",
            "feedback",
            "inquiry",
            "how to",
            "minor",
            "typo",
        ),
    ),
]

_SUGGESTED_RESOLUTIONS: dict[TicketCategory, str] = {
    TicketCategory.SECURITY: (
        "Revoke active sessions or tokens for affected accounts, review authentication "
        "and access logs, and escalate immediately for security verification."
    ),
    TicketCategory.BILLING: (
        "Verify the customer's recent invoices, payment gateway transaction logs, and "
        "subscription status before issuing any refund or adjustment."
    ),
    TicketCategory.ACCOUNT: (
        "Check the user's account lock/active status, verify identity, and guide them "
        "through a password reset or MFA recovery flow."
    ),
    TicketCategory.TECHNICAL: (
        "Inspect application and database logs around the timestamp of the issue, "
        "reproduce the failing request, and verify dependent service health."
    ),
    TicketCategory.GENERAL: (
        "Review product documentation or FAQ guidance, clarify any missing details with "
        "the requester, and route to the appropriate support queue."
    ),
}


def _match_keywords(text: str, keywords: tuple[str, ...]) -> list[str]:
    """Return keywords that match as whole words/phrases in lowercased text."""
    matched: list[str] = []
    for keyword in keywords:
        pattern = rf"(?<!\w){re.escape(keyword)}(?!\w)"
        if re.search(pattern, text):
            matched.append(keyword)
    return matched


def classify_ticket(title: str, description: str) -> ClassificationResult:
    """Classify a ticket's category and priority using explainable keyword rules."""
    title_lower = title.lower()
    description_lower = description.lower()

    category_scores: dict[TicketCategory, int] = {}
    category_matches: dict[TicketCategory, list[str]] = {}

    for category, keywords in _CATEGORY_RULES:
        title_hits = _match_keywords(title_lower, keywords)
        desc_hits = _match_keywords(description_lower, keywords)
        combined = list(dict.fromkeys([*title_hits, *desc_hits]))
        if combined:
            category_matches[category] = combined
            # Title matches carry higher weight than description-only matches.
            category_scores[category] = (len(title_hits) * 2) + len(
                [kw for kw in desc_hits if kw not in title_hits]
            )

    if category_scores:
        best_score = max(category_scores.values())
        selected_category = next(
            category
            for category, _ in _CATEGORY_RULES
            if category_scores.get(category) == best_score
        )
    else:
        selected_category = TicketCategory.GENERAL

    priority_matches: list[str] = []
    selected_priority: TicketPriority | None = None
    combined_text = f"{title_lower}\n{description_lower}"

    for priority, keywords in _PRIORITY_RULES:
        hits = _match_keywords(combined_text, keywords)
        if hits:
            selected_priority = priority
            priority_matches = hits
            break

    if selected_priority is None:
        if selected_category == TicketCategory.SECURITY:
            selected_priority = TicketPriority.HIGH
        elif selected_category == TicketCategory.GENERAL:
            selected_priority = TicketPriority.LOW
        else:
            selected_priority = TicketPriority.MEDIUM

    all_matched_keywords = list(
        dict.fromkeys([*category_matches.get(selected_category, []), *priority_matches])
    )

    if all_matched_keywords:
        keyword_summary = ", ".join(all_matched_keywords)
        explanation = (
            f"Rule-based keyword analysis assigned category '{selected_category.value}' "
            f"and priority '{selected_priority.value}' based on matched terms: {keyword_summary}."
        )
    else:
        explanation = (
            f"Rule-based keyword analysis defaulted to category '{selected_category.value}' "
            f"and priority '{selected_priority.value}' because no category or urgency keywords matched."
        )

    return ClassificationResult(
        category=selected_category,
        priority=selected_priority,
        matched_keywords=all_matched_keywords,
        explanation=explanation,
        suggested_resolution=_SUGGESTED_RESOLUTIONS[selected_category],
    )
