# Slack operations skill

This skill targets the Hermes 1.0.3 Slack gateway and its Python environment. It works independently of both plugins. The optional peer notes reader expects the [peer plugin](../../plugins/hermi-slack-peers/).

## Access policy

Install this directory into the profile's skills directory. Copy `slack-access.example.json` to `$HERMES_HOME/slack-access.json` outside the checkout. Restrict it to the service account and edit it locally.

| Field | Value |
|---|---|
| workspace | Slack team ID |
| self | Bot user ID returned by Slack auth.test |
| operators | Slack user IDs allowed to request operations |
| internal_users | Verified full internal member IDs eligible to read across channels, including eligible operators |
| cross_read_channels | Channel IDs allowed to participate in cross-channel reads. Both endpoints must be present. |
| aliases | Optional map from lowercase aliases to channel names without the hash prefix |
| pinned | Optional map from channel names to channel IDs to catch renames |

Keep operators, internal users and channel sets current. Never add guests, external collaborators or bots to the human lists. Cross-channel reads use one trust domain. Do not include channels that must remain in separate domains. The example grants no operator access.

The scripts check session context, the configured Slack directory, gateway allowed channels and live Slack access. For private cross-channel reads the entire private destination audience must belong to the source. Cross-channel read permission does not expand private cleanup rights. The live checks cannot control other tools, stop a shell user from changing environment variables or prevent later audience changes. Use only in an appropriately restricted Hermes profile.

## Verify

Use the existing Slack installation and Python environment with Hermes and slack_sdk available. Depending on operations, the app needs channel metadata and history, user lookup, DM metadata, posting, reaction and file permissions. File verification uses the private Slack download endpoint and rejects unexpected redirects. Operators should grant only the scopes needed.

From a verified operator conversation, start with `python post.py check example-lab` for an approved channel other than the current one. Follow [SKILL.md](SKILL.md) for the JSON interface. Test writes only on disposable, authorized content. Read back the exact target before retrying an uncertain write. The cleanup checks are deliberately conservative and do not make Slack mutations atomic.
