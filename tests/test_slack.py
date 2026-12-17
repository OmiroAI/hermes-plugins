"""Offline contracts for the Slack extensions. No Slack session or provider is used."""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "hermi-slack-post"


def module(path):
    spec = importlib.util.spec_from_file_location("fixture_module", path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name, obj in {
        "hermes_cli.config": NS(get_hermes_home=lambda: tmp_path),
        "agent.redact_phone_policy": NS(
            redact_for_chat_egress=lambda s: s.replace("SENSITIVE", "[redacted]")
        ),
        "gateway.platforms.base": NS(
            validate_media_delivery_path=lambda p: Path(p).is_file()
        ),
    }.items():
        monkeypatch.setitem(sys.modules, name, obj)
    return tmp_path


@pytest.fixture
def conversation(home):
    return module(ROOT / "plugins/hermi-slack-conversation/__init__.py")


def test_reply_fallback(conversation):
    long = "The proposal is ready. " * 202 + "SENSITIVE"
    assert conversation.report(long, "other") is None
    assert conversation.report("a" * 3500, "slack") is None
    assert conversation.report(long + "\nMEDIA:/example.md", "slack") is None
    lead, path = conversation.report(long, "slack").split("MEDIA:")
    assert len(lead) < 3500
    assert Path(path).read_text() == long.replace("SENSITIVE", "[redacted]")
    assert Path(path).stat().st_mode & 0o077 == 0


def test_dm_and_passive_handling(conversation):
    e = NS(
        source=NS(platform="slack", chat_type="dm", thread_id=None),
        internal=False,
        reply_to_message_id=None,
        reply_expected=False,
        raw_message={},
        text="👏",
        message_id="root",
        media_urls=[],
        channel_context=None,
    )
    conversation.ingress(e)
    assert e.reply_anchor_override == ""
    e.source.chat_type = "group"
    e.source.thread_id = "root"
    assert conversation.ingress(e)["action"] == "skip"
    e.reply_expected = True
    assert conversation.ingress(e) is None


@pytest.fixture
def ops(home, monkeypatch):
    (home / "slack-access.json").write_text(
        json.dumps(
            dict(
                workspace="team",
                self="assistant",
                operators=["operator"],
                internal_users=["operator", "colleague"],
                cross_read_channels=["a", "b"],
            )
        )
    )
    monkeypatch.setitem(sys.modules, "post", module(SKILL / "post.py"))
    return module(SKILL / "ops.py")


def test_no_access_policy(home):
    with pytest.raises(SystemExit):
        module(SKILL / "post.py")


def test_actor_and_cron(ops, monkeypatch):
    for k, v in dict(
        PLATFORM="slack", ACTOR_ID="operator", SCOPE_ID="team", CHAT_ID="a"
    ).items():
        monkeypatch.setenv("HERMES_SESSION_" + k, v)
    monkeypatch.delenv("HERMES_CRON_SESSION", raising=False)
    assert ops.check_source({"a"}) == "a"
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")
    with pytest.raises(SystemExit):
        ops.check_source({"a"})
    monkeypatch.delenv("HERMES_CRON_SESSION")
    monkeypatch.setenv("HERMES_SESSION_ACTOR_ID", "peer")
    with pytest.raises(SystemExit):
        ops.check_source({"a"})


def test_read_boundaries(ops):
    source = dict(id="a", is_private=True, is_member=True, is_shared=False)
    dest = dict(source, id="b")
    people = {"a": ["operator", "assistant"], "b": ["operator", "assistant"]}
    api = NS(
        conversations_members=lambda channel, **kw: dict(members=people[channel]),
        users_info=lambda user: dict(
            user=dict(
                id=user,
                team_id="team",
                deleted=False,
                is_restricted=False,
                is_ultra_restricted=False,
                is_bot=False,
            )
        ),
    )

    def check():
        ops.check_audience(api, source, dest, "operator", "assistant")

    check()
    people["b"].append("colleague")
    with pytest.raises(SystemExit):
        check()
    people["a"].append("colleague")
    check()
    dest["is_private"] = False
    with pytest.raises(SystemExit):
        check()
    dest["is_private"] = True
    for users in people.values():
        users.append("external")
    with pytest.raises(SystemExit):
        check()


def test_cleanup_guards(ops):
    obj = object.__new__(ops.Ops)
    obj.ch = "lab"
    obj.me = "assistant"
    obj.who = {"bot_id": "bot"}
    obj.can_change = True
    obj.api = Mock()
    old = dict(
        ts="1700000000.000001",
        text="draft",
        user="assistant",
        bot_id="bot",
        reply_count=1,
    )
    new = dict(old, ts="1700000000.000002", text="replacement", reply_count=0)
    obj.exact = lambda ts: old if ts == old["ts"] else new
    req = dict(
        action="delete",
        ts=old["ts"],
        sha256=ops.digest(b"draft"),
        confirm="delete-verified-original",
        replacement=dict(ts=new["ts"], sha256=ops.digest(b"replacement")),
    )
    obj.link_ts = None
    with pytest.raises(SystemExit, match="replies"):
        obj.run(req)
    old.update(reply_count=0, user="someone")
    with pytest.raises(SystemExit, match="eligible"):
        obj.run(req)
    new.update(text="different")
    with pytest.raises(SystemExit, match="mismatch"):
        obj.run(req)
    obj.api.chat_delete.assert_not_called()


def test_peer_gate_and_human_resumption(home, monkeypatch):
    guard = Mock()
    guard.admit.return_value = guard.chain_admit.return_value = (True, "ok")
    monkeypatch.setitem(
        sys.modules,
        "gateway.bot_loop_guard",
        NS(BotLoopGuard=lambda settings: guard, BotLoopGuardSettings=NS),
    )
    path = ROOT / "plugins/hermi-slack-peers"
    peers = module(path / "__init__.py")
    peers.HOME = home
    peers.POLICY = home / "peers.json"
    assert peers.policy() is None
    cfg = json.loads((path / "peers.example.json").read_text())
    channel = "CEXAMPLELAB"
    identity = dict(
        name="Reviewer", bot_id="bot", app_id="app", role="QA", channels=[channel]
    )
    cfg.update(
        enabled=True,
        workspace="team",
        self="assistant",
        max_hops=1,
        agents={"peer": identity},
        channels={channel: "lab"},
    )
    peers.save(peers.POLICY, cfg)
    adapter = NS(
        _team_bot_user_ids={"team": "assistant"},
        _slack_allow_bots=lambda: "none",
        config=NS(extra=dict(allowed_channels=[channel], api_human_users=["operator"])),
        _event_declares_bot_sender=lambda e: False,
    )
    listener = peers.Listener(adapter)
    listener.review = AsyncMock()
    root = "1700000000.000001"

    async def send(n, uid="peer", text="What should we test?", **extra):
        e = dict(
            user=uid,
            type="message",
            channel=channel,
            text=text,
            ts=f"1700000000.{n:06d}",
            thread_ts=root,
        )
        if uid != "operator":
            e.update(bot_id="bot", app_id="app")
        e.update(extra)
        listener.accept(dict(team_id="team", event=e), None)
        await asyncio.gather(*list(listener.tasks))

    async def run():
        await send(1, "unknown")
        await send(1, "assistant")
        await send(1, app_id="wrong")
        await send(1, text="Thanks!")
        await send(1, text="Please delete that message")
        listener.review.assert_not_called()
        await send(1)
        await send(1, type="app_mention")
        await send(2, "operator", bot_id="bot")
        await send(3, text="Another question?")
        assert listener.review.await_count == 1
        await send(4, "operator")
        await send(5)
        assert listener.review.await_count == 2
        (home / "STOP").touch()
        await send(6, thread_ts="1700000000.000006")
        assert listener.review.await_count == 2

    asyncio.run(run())


@pytest.mark.parametrize("success", [True, False, "error"])
def test_verified_thread_context(ops, monkeypatch, success):
    mirror = Mock(return_value=success)
    if success == "error":
        mirror.side_effect = RuntimeError("unavailable")
    monkeypatch.setitem(sys.modules, "gateway.mirror", NS(mirror_to_session=mirror))
    monkeypatch.setitem(
        sys.modules, "thread_context", module(SKILL / "thread_context.py")
    )
    monkeypatch.setenv("HERMES_SESSION_ACTOR_ID", "operator")
    root = "1700000000.000001"
    ts = "1700000001.000001"
    client = ops.Ops.__new__(ops.Ops)
    client.me, client.who, client.show = "me", {"bot_id": "bot"}, False
    client.ch, client.source, client.link_ts = "b", "a", None
    client.api = Mock()
    client.api.chat_postMessage.return_value = dict(channel="b", ts=ts)
    client.exact = Mock(
        side_effect=[
            dict(ts=root),
            dict(ts=ts, thread_ts=root, text="Delivered", user="me", bot_id="bot"),
        ]
    )
    result = client.run(dict(action="post", channel="b", root=root, text="Delivered"))
    assert result["mirrored"] is (success is True)
    assert result["ts"] == ts
    client.api.chat_postMessage.assert_called_once()
    mirror.assert_called_once_with(
        "slack",
        "b",
        "Delivered",
        thread_id=root,
        source_label="slack",
        user_id="operator",
    )


def test_unconfirmed_and_file_context(home, monkeypatch):
    mirror = Mock(return_value=True)
    monkeypatch.setitem(sys.modules, "gateway.mirror", NS(mirror_to_session=mirror))
    sync = module(SKILL / "thread_context.py").mirror_verified
    msg = dict(ts="2", thread_ts="1", text="SENSITIVE", channel="b")
    receipt = dict(
        ts="2", root="1", own=True, verified=True, files=["F1"], file_id="F1"
    )
    for updates in [dict(own=False), dict(root="3"), dict(ts="3")]:
        assert not sync("b", "1", msg, {**receipt, **updates})["mirrored"]
    mirror.assert_not_called()
    assert sync("b", "1", msg, receipt)["mirrored"]
    assert mirror.call_args.args == ("slack", "b", "[redacted]\n[Slack attachment F1]")
