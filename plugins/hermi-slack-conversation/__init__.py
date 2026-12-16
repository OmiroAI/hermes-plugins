"""Use native sessions, delivery, credentials, media checks and gateway redaction."""

import os
import tempfile
from pathlib import Path


def ingress(event, **kwargs):
    src = event.source
    if getattr(src.platform, "value", src.platform) != "slack" or event.internal:
        return
    if src.chat_type == "dm":
        # reply_in_thread also anchors a flat DM unless we clear the optional anchor.
        if not src.thread_id and not event.reply_to_message_id:
            event.reply_anchor_override = ""
        return
    # No questions, decisions, approvals, files, addressed messages or thread replies.
    # Leave ambiguous cases (including "yes", "thanks" and thumbs up) to the model.
    raw = event.raw_message if isinstance(event.raw_message, dict) else {}
    if (
        event.reply_expected is False
        and src.thread_id == event.message_id
        and src.thread_id
        and not event.media_urls
        and not event.channel_context
        and not any(
            raw.get(k)
            for k in ("files", "attachments", "thread_ts", "subtype", "app_id")
        )
        and (event.text or "").strip() in ("👏", "🎉", ":clap:", ":tada:")
    ):
        return {"action": "skip", "reason": "unaddressed top-level applause"}


def report(response_text, platform="", **kwargs):
    # Never modify cron, delegated work, non-Slack replies or an explicit attachment.
    if getattr(platform, "value", platform) != "slack" or len(response_text) <= 3500:
        return
    if (
        "MEDIA:" in response_text
        or "[[as_document]]" in response_text
        or "[[audio" in response_text
    ):
        return
    from agent.redact_phone_policy import redact_for_chat_egress
    from gateway.platforms.base import validate_media_delivery_path
    from hermes_cli.config import get_hermes_home

    text = redact_for_chat_egress(response_text)
    if not text or len(text) <= 3500:
        return
    folder = Path(get_hermes_home()) / "home" / "slack-reports"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink():
        return
    # File names never use message data. The lead is an extract, never a new claim.
    lead = text.strip()[:1250]
    cut = max(
        lead.rfind("\n\n"),
        lead.rfind(". ") + 1,
        lead.rfind("! ") + 1,
        lead.rfind("? ") + 1,
    )
    first = lead.find("\n\n")
    if 60 <= first <= 1000:
        cut = first
    lead = (
        lead[:cut].strip() if cut >= 60 else lead[:1100].rsplit(" ", 1)[0].strip() + "…"
    )
    if lead.count("```") % 2:
        lead += "\n```"
    with tempfile.NamedTemporaryFile(
        "w",
        prefix="Hermi-report-",
        suffix=".md",
        dir=folder,
        encoding="utf-8",
        delete=False,
    ) as out:
        out.write(text)
    if not validate_media_delivery_path(out.name):
        os.unlink(out.name)
        return
    return lead + "\n\nFull report in the Markdown file below.\nMEDIA:" + out.name


def register(ctx):
    ctx.register_hook("pre_gateway_dispatch", ingress)
    ctx.register_hook("transform_llm_output", report)
