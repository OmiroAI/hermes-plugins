"""Mirror only a Slack-confirmed delivery into its existing Hermes thread."""

import os


def mirror_verified(channel, root, message, receipt):
    # A mirror failure must never turn a confirmed Slack send into a retry.
    if not root:
        return receipt
    receipt["mirrored"] = False
    try:
        if not (
            receipt["own"]
            and receipt["root"] == root == message.get("thread_ts")
            and receipt["ts"] == message["ts"] != root
            and message.get("channel", channel) == channel
        ):
            return receipt
        text = message.get("text") or ""
        if receipt.get("verified") and receipt.get("file_id") in receipt["files"]:
            text = f"{text}\n[Slack attachment {receipt['file_id']}]"
        if not text.strip():
            return receipt
        from agent.redact_phone_policy import redact_for_chat_egress
        from gateway.mirror import mirror_to_session

        receipt["mirrored"] = bool(
            mirror_to_session(
                "slack",
                channel,
                redact_for_chat_egress(text),
                thread_id=root,
                source_label="slack",
                user_id=os.getenv("HERMES_SESSION_ACTOR_ID") or None,
            )
        )
    except Exception:
        pass
    return receipt
