"""Combine only validated data returned by enabled agent handlers."""

from __future__ import annotations


def build_reply(
    results: list[str],
    unavailable: list[str] | None = None,
    *,
    out_of_scope: bool = False,
    approval_action: str | None = None,
    future_approval_action: str | None = None,
) -> str:
    sections = list(results)
    if unavailable:
        sections.append("Unavailable results: " + ", ".join(dict.fromkeys(unavailable)) + ".")
    if out_of_scope:
        sections.append("Part of this request is outside the available ShopSync AI features; no action was performed for that part.")
    if approval_action:
        sections.append(f"The {approval_action.replace('_', ' ')} request was recorded for a separate owner action decision. This chat message did not execute it.")
    if future_approval_action:
        if future_approval_action in {"ship", "refund", "price_change"}:
            sections.append(
                f"The {future_approval_action.replace('_', ' ')} request needs a matching saved target and an enabled specialist before a separate owner action decision. "
                "No action proposal was queued and nothing was executed."
            )
        else:
            sections.append(
                f"A {future_approval_action.replace('_', ' ')} would require owner approval once that feature exists. "
                "No pending request was created and nothing was executed."
            )
    return "\n\n".join(sections) if sections else "No matching enabled agent could answer this request."
