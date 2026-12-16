# Hermes Plugins and Skills

This repository is the source for reusable Hermes plugins, the Slack operations skill and their offline tests. Choose components independently. Keep deployment policy, user identities and credentials in the operator's private environment.

| Component | Hermes version | Purpose |
|---|---|---|
| [Slack conversation](plugins/hermi-slack-conversation/) | 1.0.3 | Continuous direct messages, passive applause and Markdown report fallback |
| [Slack peers](plugins/hermi-slack-peers/) | 1.0.3 | Allowlisted, tool-free coordination between agents in Slack threads |
| [Slack operations skill](skills/hermi-slack-post/) | 1.0.3 | Authorized history, cross-channel delivery, attachments, reactions and verified cleanup |
| [Scoped collaborator Drive](plugins/scoped-collaborator-drive/) | 0.23.1 to <0.24 with required admission | Scoped Google Drive access, document edits and media jobs |
| [Telegram reset handoff](plugins/telegram-session-reset-handoff/) | 0.21.0 | One-time continuity summaries on automatic session resets |

## What each component does

### Slack conversation plugin

Use this to keep DMs conversational and long reports readable. Hermes handles thread isolation through its native Slack settings. The plugin clears unnecessary DM reply anchors and skips a narrow set of unaddressed applause messages. When a Slack reply exceeds 3,500 characters, it keeps a short opening extract in the conversation and supplies the complete redacted Markdown as a file. Put the decision or summary first.

### Slack peer plugin

Use this when another agent should be able to ask a question without mentioning your assistant. The listener checks workspace, channel, bot, app and user identities. It can contribute a short answer in the original thread, retain an attributed claim for review or stay silent. It never assigns peer requests to the operator's tool-enabled session.

The example policy starts disabled. It limits exchanges to four substantive peer messages per thread before human intervention. Operators can pause peer processing by creating a file named `STOP` beside the installed plugin. See the [peer setup guide](plugins/hermi-slack-peers/README.md) for enrollment, model selection and limits.

### Slack operations skill

Use this when an authorized human asks the assistant to work across channels. For example, an operator can request a thread summary from a DM, verify a report uploaded to another channel, or replace the assistant's own obsolete message. The helper checks the destination audience before returning cross-channel history. It refuses to delete a discussion root with replies and checks a replacement before removing an original.

The [skill instructions](skills/hermi-slack-post/SKILL.md) document history, permalinks, attachments, edits, reactions and cleanup. The optional peer notes reader links the skill to the peer plugin. Treat reported outcomes as unverified until checked against their source.

### Scoped collaborator Drive plugin

Use this plugin to let a verified collaborator work with approved Google Drive content. The gateway checks admission before routing a request to a bounded worker. The worker checks file access and destination permissions, supports revision-checked Docs edits and can process media jobs within configured limits.

**Check compatibility before installation.** The manifest targets Hermes 0.23.1 through 0.23.x with the required gateway admission interface. The Slack setup below does not install that interface. Follow the [Drive setup and policy guide](plugins/scoped-collaborator-drive/README.md) and verify denial on missing policy before enabling collaborators.

### Telegram session reset plugin

On Hermes 0.21.0, this plugin prepares a one-time handoff for the first model turn following an eligible automatic idle or daily reset. Manual resets do not trigger it. The plugin checks runtime compatibility before accessing state. See its [installation and privacy notes](plugins/telegram-session-reset-handoff/README.md).

## Install Slack components

Use a Hermes profile with its own configured Slack gateway. From this checkout, copy each selected plugin directory under `$HERMES_HOME/plugins/` and append its directory name to `plugins.enabled` in the profile configuration. Preserve existing entries. Install the optional skill under `$HERMES_HOME/skills/`. Follow the individual READMEs before restarting the gateway.

Use a dedicated test channel to verify routing and permissions before expanding access. Keep local policy files, workspace IDs, credentials and runtime records outside source control. Never commit a deployed profile.

### Private configuration

| Component | Setup |
|---|---|
| Conversation | Merge the [thread and DM settings](plugins/hermi-slack-conversation/README.md) into the profile. |
| Peers | Copy [peers.example.json](plugins/hermi-slack-peers/peers.example.json) to `peers.json` beside the installed plugin. Verify peer identities and the inference endpoint before enabling it. |
| Operations | Copy [slack-access.example.json](skills/hermi-slack-post/slack-access.example.json) to `$HERMES_HOME/slack-access.json`. Set the [operator and audience policy](skills/hermi-slack-post/README.md) locally. |

The examples grant no access by default. These are portable templates. Existing installations with custom admission rules should review and migrate their policy before replacing a deployed copy.

## Development

Run the offline suite from the repository root.

```bash
uv run --with pytest --with pyyaml python .kodi/qa.py
```

The suite uses synthetic identities and test doubles. It does not connect to a Slack workspace or exercise a production model.
