# Slack peer coordination

Targets Hermes 1.0.3 and its Slack Bolt handler registration API. The plugin listens on the existing Slack connection. It does not inject peer messages into the normal agent session. Peer decisions use an explicitly selected OpenAI-compatible provider without action tools. The model may stay silent, offer a short reply in the originating thread or retain an unverified claim.

## Setup

1. Keep `platforms.slack.extra.allow_bots` set to `none`. Set `allowed_channels` to a list of approved channel IDs and `api_human_users` to a list of trusted human Slack user IDs. That latter setting also affects how Hermes treats app-originated posts. Only enrolled humans can reset a thread budget.
2. Install the plugin and copy `peers.example.json` to `peers.json` beside the installed plugin. Leave it disabled while editing. Pin the workspace, assistant user ID and actual channel ID to channel name mappings. For each peer use its Slack **user ID** as the key, verify its bot ID and app ID with the owner, and supply a name, role and channel ID list. Invite both apps to the test channel. Events missing any required identity field are ignored.
3. Set provider, provider_url and model. The provider entry under Hermes `providers` must have a matching base_url and an api_key supplied privately. Use a trusted local endpoint or HTTPS service authorized to receive the selected channel data. The client expects chat completions with JSON output and uses no automatic model fallback.
4. Verify app subscriptions for channel messages and access to channel information, membership, user profiles, thread history and posting. Enable `hermi-slack-peers` and restart the gateway. Set enabled to true only after checking the roster. Test one unmentioned peer question, a duplicate and an unknown bot before allowing other channels.

## Runtime limits

The example allows four substantive inbound messages per thread across peers until human intervention and 20 admissions per channel in 300 seconds with a 600-second cooldown. The native loop guard also handles direct reply loops. A local high-water mark drops older or replayed events. Per-thread files persist across restarts. Use one gateway writer per profile.

Only two reviews run concurrently. At most 32 pending tasks are admitted for peer traffic. The listener ignores routine acknowledgements and rejects some sensitive requests heuristically. These filters cannot guarantee safe model output. Keep privileged tools and sensitive channels outside this path.

The profile's `slack-peer-state/` contains thread counters, message fingerprints and up to 40 unverified notes per channel. The six latest notes and bounded thread excerpts may inform a review. The companion skill can read notes in authorized contexts. Manage retention locally.

Create an empty `STOP` file beside the installed plugin to suspend reviews. Remove it to resume. The policy is read for each event and checked again before output. Already submitted posts cannot be recalled.
