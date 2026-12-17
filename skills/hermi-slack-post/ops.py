"""One operator-authorized Slack operation. Input and output are JSON, never shell fragments."""

import contextlib
import hashlib
import io
import json
import logging
import os
import re
import stat
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from hermes_cli.config import get_hermes_home
from post import ACCESS, TEAM, check_source, deliver, destination, require, resolve

STAGE = Path(get_hermes_home()) / "home" / "slack-reports"
MAX_FILE = 20 * 1024 * 1024
MAX_BODY = 3400


def stamp(v):
    require(
        isinstance(v, str) and re.fullmatch(r"[0-9]{10}\.[0-9]{6}", v),
        "Supply exact Slack ts as a string.",
    )
    return v


def digest(b):
    return hashlib.sha256(b).hexdigest()


def body(s):
    require(
        isinstance(s, str)
        and s.strip()
        and len(s) <= MAX_BODY
        and not re.search(r"(?i)MEDIA:|\[\[|<!|@(channel|here|everyone)\b|<@|\x00", s),
        "Use short text without mentions or control markers.",
    )
    return s.strip()


def stage(filename):
    require(
        isinstance(filename, str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._ -]{0,150}", filename)
        and Path(filename).suffix.lower()
        in {
            ".md",
            ".txt",
            ".csv",
            ".pdf",
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".docx",
            ".pptx",
            ".xlsx",
        },
        "Use a plain staged report or document filename.",
    )
    require(STAGE.resolve() == STAGE, "Unsafe staging folder.")
    with os.fdopen(
        os.open(STAGE / filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as f:
        s = os.fstat(f.fileno())
        require(
            stat.S_ISREG(s.st_mode)
            and s.st_uid == os.getuid()
            and s.st_nlink == 1
            and 0 < s.st_size <= MAX_FILE,
            "Unsafe, empty or oversized file.",
        )
        data = f.read(MAX_FILE + 1)
    require(len(data) == s.st_size, "File changed during read.")
    return data


def page(response):
    cursor = (response.get("response_metadata") or {}).get("next_cursor") or ""
    return dict(cursor=cursor, more=bool(cursor or response.get("has_more")))


def channel_ref(value, who):
    require(isinstance(value, str) and value.strip(), "Channel required.")
    if "://" not in value:
        return value, None, None
    u = urlsplit(value)
    match = re.fullmatch(r"/archives/(C[A-Z0-9]+)/p([0-9]{10})([0-9]{6})/?", u.path)
    require(
        u.scheme == "https" and u.netloc == urlsplit(who["url"]).netloc and match,
        "Use a canonical message link from this workspace.",
    )
    channel, sec, micro = match.groups()
    params = parse_qs(u.query)
    require(
        params.get("cid", [channel]) == [channel]
        and len(params.get("thread_ts", [])) <= 1,
        "Inconsistent permalink.",
    )
    return (
        channel,
        sec + "." + micro,
        stamp(params["thread_ts"][0]) if "thread_ts" in params else None,
    )


def allowed_source(cfg):
    from slack_sdk import WebClient

    allowed = set(cfg.extra["allowed_channels"])
    source = check_source(allowed)
    api = WebClient(token=cfg.token, timeout=15, retry_handlers=[])
    who = api.auth_test()
    require(
        who["team_id"] == TEAM and who["user_id"] == ACCESS["self"],
        "Unexpected Slack workspace or identity.",
    )
    actor = os.environ["HERMES_SESSION_ACTOR_ID"]
    if source.startswith("D"):
        info = api.conversations_info(channel=source)["channel"]
        require(
            info.get("is_im")
            and info.get("user") == actor
            and info.get("id") == source,
            "Operator DM mismatch.",
        )
    else:
        destination(cfg, source)
    return allowed, source, actor, who


def member(api, channel, actor):
    cursor = ""
    for _ in range(10):
        res = api.conversations_members(
            channel=channel, limit=200, cursor=cursor or None
        )
        if actor in res["members"]:
            return True
        cursor = page(res)["cursor"]
        if not cursor:
            break
    return False


def audience_members(api, channel):
    """Read the entire audience or refuse. Slack may return short or empty pages."""
    cursor = ""
    people = set()
    seen = set()
    for _ in range(50):
        r = api.conversations_members(channel=channel, limit=200, cursor=cursor or None)
        batch = r.get("members")
        require(
            isinstance(batch, list)
            and all(isinstance(uid, str) and uid for uid in batch),
            "Cannot establish the Slack audience.",
        )
        people.update(batch)
        cursor = page(r)["cursor"]
        if not cursor:
            require(not r.get("has_more") and people, "Incomplete audience.")
            return people
        require(cursor not in seen, "Repeated Slack page. Stop.")
        seen.add(cursor)
    require(False, "Incomplete audience. Stop.")


def check_internal(info, channel):
    require(
        info.get("id") == channel
        and info.get("is_member") is True
        and type(info.get("is_private")) is bool
        and info.get("is_shared") is False
        and info.get("context_team_id", TEAM) == TEAM
        and not info.get("pending_shared")
        and not any(
            info.get(k)
            for k in (
                "is_org_shared",
                "is_ext_shared",
                "is_pending_ext_shared",
                "is_archived",
                "is_im",
                "is_mpim",
                "is_frozen",
            )
        ),
        "Unverified, shared or unavailable channel.",
    )


def check_audience(api, material, reply, actor, me):
    """The current Slack session is the answer destination, never an argument supplied by the model."""
    source = material["id"]
    check_internal(material, source)
    check_internal(reply, reply["id"])
    require(
        {source, reply["id"]} <= set(ACCESS["cross_read_channels"]),
        "Cross-channel read outside policy.",
    )
    private = material["is_private"]
    require(
        not private or reply["is_private"],
        "Private material cannot go to a public channel.",
    )
    people = audience_members(api, reply["id"])
    require(
        {actor, me} <= people,
        "Requesting operator or assistant missing from the reply audience.",
    )
    if private:
        access = audience_members(api, source)
        require(
            people <= access,
            "Some readers do not have source access. Use an authorized operator DM.",
        )
    # Public internal content is accessible to full workspace members even before joining.
    for uid in sorted(people - {me}):
        require(
            uid in ACCESS["internal_users"],
            "Unverified reader. Use an authorized operator DM.",
        )
        u = api.users_info(user=uid)["user"]
        require(
            u.get("id") == uid
            and u.get("team_id") == TEAM
            and all(
                u.get(k) is False
                for k in ("deleted", "is_bot", "is_restricted", "is_ultra_restricted")
            )
            and not u.get("is_stranger")
            and not u.get("is_app_user"),
            "Audience includes an unverified, external, app or guest account.",
        )


class Ops:
    def __init__(self, cfg, req):
        allowed, self.source, actor, who = allowed_source(cfg)
        ref, self.link_ts, self.link_root = channel_ref(req["channel"], who)
        self.ch = resolve(ref, allowed)
        self.api, self.who, self.info = destination(cfg, self.ch)
        self.scopes = set(self.who.headers.get("x-oauth-scopes", "").split(","))
        require(
            not self.info.get("is_private") or member(self.api, self.ch, actor),
            "Operator membership in this private channel could not be verified.",
        )
        self.show = (
            self.source.startswith("D")
            or self.source == self.ch
            or not self.info.get("is_private")
        )
        self.me = self.who["user_id"]
        self.can_change = self.show
        if req.get("action") in (
            "audience",
            "history",
            "get",
            "thread",
            "verify",
            "peer_notes",
        ):
            if self.source != self.ch and not self.source.startswith("D"):
                reply = self.api.conversations_info(channel=self.source)["channel"]
                require(reply.get("id") == self.source, "Reply channel mismatch.")
                check_audience(self.api, self.info, reply, actor, self.me)
                self.show = True

    def exact(self, ts):
        r = self.api.reactions_get(channel=self.ch, timestamp=stamp(ts), full=True)
        m = r.get("message") or {}
        require(
            r.get("channel") == self.ch
            and m.get("ts") == ts
            and m.get("type") == "message",
            "Message identity unconfirmed.",
        )
        return m

    def owned(self, m):
        return bool(
            m.get("user") == self.me
            and m.get("bot_id") == self.who.get("bot_id")
            and m.get("bot_id")
        )

    def row(self, m, show=False):
        from agent.redact_phone_policy import redact_for_chat_egress

        text = m.get("text", "")
        item = dict(
            ts=m["ts"],
            root=m.get("thread_ts") or m["ts"],
            own=self.owned(m),
            replies=m.get("reply_count", 0),
            sha256=digest(text.encode()),
            files=[f.get("id") for f in m.get("files", [])],
            edited=bool(m.get("edited")),
        )
        if show and self.show:
            item["untrusted_text"] = redact_for_chat_egress(text)[:5000]
            item["truncated"] = len(text) > 5000
            item["author"] = m.get("user")
        return item

    def root(self, ts):
        m = self.exact(ts)
        require(
            m.get("thread_ts", ts) == ts
            and not m.get("is_locked")
            and m.get("subtype") not in ("tombstone", "message_deleted"),
            "Supply an existing unlocked root.",
        )
        return ts

    def editable(self, ts, expected):
        m = self.exact(ts)
        require(
            self.owned(m)
            and not m.get("files")
            and not m.get("attachments")
            and m.get("subtype") in (None, "bot_message")
            and m.get("text")
            and not m.get("pinned_to")
            and not m.get("is_starred"),
            "Only ordinary unpinned assistant text is eligible.",
        )
        require(
            self.row(m)["sha256"] == expected, "Original changed or digest mismatch."
        )
        require(
            not m.get("reply_count")
            and not m.get("latest_reply")
            and not m.get("reply_users_count"),
            "Preserve messages with replies.",
        )
        if not m.get("thread_ts") or m["thread_ts"] == ts:
            r = self.api.conversations_replies(channel=self.ch, ts=ts, limit=2)
            rows = r["messages"]
            require(
                not page(r)["more"]
                and len(rows) == 1
                and rows[0]["ts"] == ts
                and self.owned(rows[0])
                and not rows[0].get("reply_count")
                and self.row(rows[0])["sha256"] == expected,
                "Cannot prove root has no replies.",
            )
        return m

    def verifyfile(self, fid, expected, ts=None, root=None, *, posted=False):
        require(re.fullmatch("F[A-Z0-9]+", fid), "File ID required.")
        f = self.api.files_info(file=fid)["file"]
        require(
            f["id"] == fid
            and f["user"] == self.me
            and 0 < f["size"] <= MAX_FILE
            and not f.get("is_external"),
            "Unexpected file owner, type or size.",
        )
        shares = [
            r
            for bychannel in f.get("shares", {}).values()
            for r in bychannel.get(self.ch, [])
            if (not ts or r["ts"] == ts) and (not root or r.get("thread_ts") == root)
        ]
        require(len(shares) == 1, "Unconfirmed file share in destination.")
        m = self.exact(shares[0]["ts"])
        require(
            self.owned(m) and any(x.get("id") == fid for x in m.get("files", [])),
            "File share unconfirmed.",
        )
        import requests

        url = f["url_private_download"]
        u = urlsplit(url)
        require(
            u.scheme == "https"
            and u.netloc == "files.slack.com"
            and u.path.startswith("/files-pri/"),
            "Unexpected file host.",
        )
        with requests.get(
            url,
            headers={"Authorization": "Bearer " + self.api.token},
            timeout=20,
            stream=True,
            allow_redirects=False,
        ) as response:
            require(
                response.status_code == 200,
                "Private Slack file could not be read back.",
            )
            h = hashlib.sha256()
            n = 0
            for part in response.iter_content(65536):
                n += len(part)
                require(n <= f["size"], "Unexpected download size.")
                h.update(part)
        require(n == f["size"] and h.hexdigest() == expected, "File content mismatch.")
        receipt = dict(
            self.row(m), file_id=fid, file_sha256=expected, bytes=n, verified=True
        )

        if posted and root:
            from thread_context import mirror_verified

            return mirror_verified(self.ch, root, m, receipt)
        return receipt

    def replacement(self, r, original):
        ts = stamp(r["ts"])
        require(ts != original, "A separate replacement is required.")
        m = self.exact(ts)
        require(
            self.owned(m)
            and m.get("thread_ts") != original
            and m.get("subtype") not in ("tombstone", "message_deleted"),
            "Replacement must be assistant-owned and independent of the old message.",
        )
        if m.get("files"):
            return self.verifyfile(r["file_id"], r["file_sha256"], ts)
        require(
            m.get("text", "").strip() and self.row(m)["sha256"] == r["sha256"],
            "Replacement text mismatch.",
        )
        return self.row(m)

    def run(self, r):
        op = r["action"]
        fields = {
            "audience": "",
            "history": "limit cursor oldest latest",
            "thread": "ts limit cursor oldest latest",
            "get": "ts",
            "verify": "ts sha256 file_id file_sha256",
            "post": "root text",
            "upload": "root file file_sha256 text",
            "edit": "ts sha256 text",
            "delete": "ts sha256 replacement confirm",
            "add": "ts emoji",
            "remove": "ts emoji",
        }
        require(
            op in fields
            and not set(r) - {"action", "channel"} - set(fields[op].split()),
            "Unknown action or parameter. Supply root explicitly for threaded delivery.",
        )
        ts = r.get("ts", self.link_ts)
        if op == "audience":
            require(self.show, "Audience not authorized.")
            return dict(authorized=True, reply_channel=self.source)
        if self.link_ts:
            require(ts == self.link_ts, "Conflicting target timestamp.")
            linked = self.exact(ts)
            require(
                not self.link_root or (linked.get("thread_ts") or ts) == self.link_root,
                "Wrong thread.",
            )
            require(
                op not in ("history", "post", "upload"),
                "Use the channel and explicit root for sends.",
            )
        if op in ("history", "thread"):
            require(
                self.show, "Read private material from the target or your operator DM."
            )
            count = r.get("limit", 10)
            require(type(count) == int and 1 <= count <= 15, "Limit 1 through 15.")
            args = dict(channel=self.ch, limit=count, cursor=r.get("cursor") or None)
            for k in ("oldest", "latest"):
                if k in r:
                    args[k] = stamp(r[k])
            if op == "thread":
                m = self.exact(ts)
                data = self.api.conversations_replies(
                    ts=m.get("thread_ts") or ts, **args
                )
            else:
                data = self.api.conversations_history(**args)
            return dict(
                messages=[self.row(m, True) for m in data["messages"]], **page(data)
            )
        if op in ("get", "verify"):
            m = self.exact(ts)
            if op == "verify":
                if r.get("file_id"):
                    return self.verifyfile(r["file_id"], r["file_sha256"], ts)
                require(
                    self.owned(m) and self.row(m)["sha256"] == r["sha256"],
                    "Ownership or text mismatch.",
                )
            result = self.row(m, True)
            result["permalink"] = self.api.chat_getPermalink(
                channel=self.ch, message_ts=ts
            )["permalink"]
            return result
        if op in ("post", "upload"):
            require(not ts, "Specify root explicitly, never ts for sends.")
            root = self.root(r["root"]) if "root" in r else None
            if op == "upload":
                filename = r["file"]
                data = stage(filename)
                sha = digest(data)
                require(sha == r["file_sha256"], "Check staged bytes before upload.")
                caption = body(r["text"]) if r.get("text") else ""
                upload = self.api.files_upload_v2(
                    channel=self.ch,
                    thread_ts=root,
                    filename=filename,
                    content=data,
                    initial_comment=caption,
                )
                fid = upload["files"][0]["id"]
                result = self.verifyfile(fid, sha, root=root, posted=True)
                require(
                    result["root"] == (root or result["ts"]),
                    "Unexpected attachment destination.",
                )
                return result
            text = body(r["text"])
            if root:
                post = self.api.chat_postMessage(
                    channel=self.ch,
                    text=text,
                    thread_ts=root,
                    reply_broadcast=False,
                    unfurl_links=False,
                    unfurl_media=False,
                )
                require(post["channel"] == self.ch, "Unexpected post destination.")
                ts = post["ts"]
            else:
                require(
                    self.ch != self.source,
                    "Use the normal reply in the current channel.",
                )
                ts = deliver(self.ch, text)
            m = self.exact(ts)
            require(
                self.owned(m) and (m.get("thread_ts") or ts) == (root or ts),
                "Post routing or ownership mismatch.",
            )
            receipt = dict(self.row(m, True), exact_text=m.get("text") == text)
            if root:
                from thread_context import mirror_verified

                return mirror_verified(self.ch, root, m, receipt)
            return receipt
        if op in ("add", "remove"):
            name = r["emoji"]
            require(re.fullmatch("[a-z0-9_+-]{1,64}", name), "Use a Slack emoji name.")

            def present(m):
                return any(
                    x["name"] == name and self.me in x.get("users", [])
                    for x in m.get("reactions", [])
                )

            want = op == "add"
            if present(self.exact(ts)) != want:
                fn = self.api.reactions_add if want else self.api.reactions_remove
                fn(channel=self.ch, timestamp=ts, name=name)
            require(present(self.exact(ts)) == want, "Reaction state unconfirmed.")
            return dict(ts=ts, reaction=name, present=want)
        if op == "edit":
            require(
                self.can_change,
                "Edit private content only from the target or a operator DM.",
            )
            text = body(r["text"])
            self.editable(ts, r["sha256"])
            result = self.api.chat_update(
                channel=self.ch,
                ts=ts,
                text=text,
                blocks=[],
                attachments=[],
                link_names=False,
            )
            require(
                result["ts"] == ts and result["channel"] == self.ch,
                "Edit destination mismatch.",
            )
            m = self.exact(ts)
            require(self.owned(m) and m["text"] == result["text"], "Edit unconfirmed.")
            return dict(self.row(m, True), exact_text=m["text"] == text)
        if op == "delete":
            require(
                r.get("confirm") == "delete-verified-original" and self.can_change,
                "Explicit cleanup confirmation required in permitted context.",
            )
            stamp(ts)
            self.replacement(r["replacement"], ts)
            old = self.editable(ts, r["sha256"])
            res = self.api.chat_delete(channel=self.ch, ts=ts)
            require(
                res.get("ts") == ts and res.get("channel") == self.ch,
                "Delete not confirmed.",
            )
            from slack_sdk.errors import SlackApiError

            try:
                after = self.exact(ts)
            except SlackApiError as exc:
                require(
                    exc.response.get("error") == "message_not_found",
                    "Delete readback inconclusive.",
                )
            else:
                require(
                    after.get("subtype") in ("tombstone", "message_deleted"),
                    "Original still visible. Stop.",
                )
            return dict(ts=old["ts"], deleted=True)
        require(False, "Unsupported action.")


def main():
    logging.disable(logging.CRITICAL)
    from gateway.config import Platform, load_gateway_config
    from hermes_cli.env_loader import load_hermes_dotenv
    from slack_sdk.errors import SlackApiError

    with contextlib.redirect_stderr(io.StringIO()):
        load_hermes_dotenv()
        cfg = load_gateway_config().platforms[Platform.SLACK]
    raw = sys.stdin.read(32769)
    require(len(raw) <= 32768, "Oversized request.")
    r = json.loads(raw)
    try:
        client = Ops(cfg, r)
        print(
            json.dumps(
                dict(channel=client.ch, result=client.run(r)), ensure_ascii=False
            )
        )
    except SlackApiError as e:
        code = e.response.get("error", "unknown")
        needed = e.response.get("needed", "") if code == "missing_scope" else ""
        wait = e.response.headers.get("Retry-After", "")
        detail = re.sub(
            "[^a-zA-Z_0-9,: -]", "", " ".join(map(str, [code, needed, wait]))
        )[:120]
        raise SystemExit(
            "Slack API: " + detail + ". Check state before retrying."
        ) from None


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(
            "Operation unconfirmed. Check input and destination before retrying."
        ) from None
