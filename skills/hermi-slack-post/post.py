"""Operator Slack operations. Retain the Hermes sender for independent text posts."""

import contextlib
import io
import json
import logging
import os
import sys
from pathlib import Path

from hermes_cli.config import get_hermes_home


def load_access():
    try:
        access = json.loads((Path(get_hermes_home()) / "slack-access.json").read_text())
        for key in ("operators", "internal_users", "cross_read_channels"):
            if not isinstance(access[key], list) or not all(
                isinstance(v, str) and v for v in access[key]
            ):
                raise ValueError
        if not access["operators"] or not access["workspace"] or not access["self"]:
            raise ValueError
        if not isinstance(access.get("aliases", {}), dict) or not isinstance(
            access.get("pinned", {}), dict
        ):
            raise ValueError
        return access
    except (OSError, ValueError, TypeError, KeyError):
        raise SystemExit("Configure a private slack-access.json before use.") from None


ACCESS = load_access()
TEAM = ACCESS["workspace"]
ALIASES = ACCESS.get("aliases", {})
PINNED = ACCESS.get("pinned", {})


def require(ok, reason):
    if not ok:
        raise SystemExit(reason)


def check_source(allowed):
    e = os.getenv
    require(
        e("HERMES_SESSION_PLATFORM") == "slack"
        and e("HERMES_SESSION_SCOPE_ID") == TEAM
        and e("HERMES_CRON_SESSION", "") in ("", "0"),
        "Only interactive Slack requests are supported.",
    )
    actor = e("HERMES_SESSION_ACTOR_ID")
    chat = e("HERMES_SESSION_CHAT_ID", "")
    require(
        actor in ACCESS["operators"]
        and (
            chat in allowed
            or (chat.startswith("D") and e("HERMES_SESSION_CHAT_TYPE") == "dm")
        ),
        "A verified operator in an approved Slack conversation is required.",
    )
    return chat


def resolve(ref, allowed):
    from gateway.channel_directory import load_directory
    from gateway.outbound.send import _resolve_tool_target

    label = ref.strip().removeprefix("#").lower()
    label = ALIASES.get(label, label)
    rows = load_directory()["platforms"]["slack"]
    ids = {
        r["id"]
        for r in rows
        if r.get("id") in allowed
        and label in (r["id"].lower(), r.get("name", "").lower().lstrip("#"))
    }
    require(
        len(ids) == 1,
        "Unknown or ambiguous channel. Ask for the exact approved channel.",
    )
    dest = ids.pop()
    require(
        PINNED.get(label, dest) == dest and dest.startswith("C"),
        "Channel mapping changed. Stop.",
    )
    require(
        _resolve_tool_target("slack:" + dest) == ("slack", dest, None, None),
        "Native Slack target unavailable.",
    )
    return dest


def destination(cfg, dest):
    from slack_sdk import WebClient

    api = WebClient(token=cfg.token, timeout=15, retry_handlers=[])
    who = api.auth_test()
    require(
        who["team_id"] == TEAM
        and who["user_id"] == ACCESS["self"]
        and "chat:write" in who.headers.get("x-oauth-scopes", "").split(","),
        "Unexpected Slack identity or scope.",
    )
    info = api.conversations_info(channel=dest)["channel"]
    require(
        info["id"] == dest
        and info.get("is_shared") is False
        and info.get("is_member")
        and not any(
            info.get(k)
            for k in (
                "is_archived",
                "is_ext_shared",
                "is_pending_ext_shared",
                "is_shared",
                "is_im",
                "is_mpim",
            )
        )
        and not (info.get("properties") or {}).get("posting_restricted_to"),
        "Channel unavailable, shared externally or restricted.",
    )
    if dest in PINNED.values():
        require(
            PINNED.get(info["name"]) == dest,
            "Slack channel renamed. Verify before posting.",
        )
    return api, who, info


def check_destination(cfg, dest):
    return destination(cfg, dest)[2]["name"]


def deliver(dest, body):
    from gateway.outbound.send import send_message_tool

    result = json.loads(
        send_message_tool(dict(action="send", target="slack:" + dest, message=body))
    )
    require(
        result.get("success")
        and result.get("chat_id") == dest
        and result.get("message_id")
        and not result.get("skipped")
        and not result.get("partial_success"),
        "Delivery unconfirmed. Do not retry automatically.",
    )
    return result["message_id"]


def main():
    logging.disable(logging.CRITICAL)
    require(
        len(sys.argv) == 3 and sys.argv[1] in ("check", "post"),
        "Use check CHANNEL or post CHANNEL with plain text on stdin.",
    )
    from gateway.config import Platform, load_gateway_config
    from hermes_cli.env_loader import load_hermes_dotenv

    with contextlib.redirect_stderr(io.StringIO()):
        load_hermes_dotenv()
        cfg = load_gateway_config().platforms[Platform.SLACK]
    from ops import Ops

    req = {"action": "post", "channel": sys.argv[2]}
    client = Ops(cfg, req)
    dest, channel = client.ch, client.info["name"]
    require(client.source != dest, "Use a normal reply in the current channel.")
    if sys.argv[1] == "check":
        print("Verified #" + channel, dest, "No message sent.")
        return
    req["text"] = sys.stdin.read(3501)
    result = client.run(req)
    print("Confirmed Slack delivery", dest, result["ts"])


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(
            "Slack operation failed or unconfirmed. Check the destination before retrying."
        ) from None
