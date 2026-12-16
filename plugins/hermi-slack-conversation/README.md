# Slack conversation

Targets Hermes 1.0.3. Enable `hermi-slack-conversation` as described in the [repository README](../../README.md).

Hermes handles thread routing. Configure these settings in the profile if you want independent channel roots, shared participants within a thread and continuous ordinary DMs. Merge them with your existing Slack settings and preserve your sender and channel restrictions.

```yaml
thread_sessions_per_user: false
platforms:
  slack:
    reply_to_mode: all
    allow_silence: true
    extra:
      reply_in_thread: true
      reply_broadcast: false
      dm_top_level_threads_as_sessions: false
      thread_followup_silence: true
display:
  platforms:
    slack:
      streaming: false
```

The ingress hook clears the reply anchor on ordinary DMs and skips unaddressed, top-level applause or celebration emoji without accompanying content. Other messages remain with Hermes.

The output hook converts Slack text over 3,500 characters into an opening extract and a redacted Markdown file using the native MEDIA directive. Existing explicit attachments pass through. Put an executive summary first. The extract is mechanical. Give the Slack app file upload access and verify media delivery in a test thread. Files remain under the profile's `home/slack-reports/` directory. Apply your own retention policy.

Check a DM, a thread reply and a long test response after installation. To disable, remove the enabled plugin entry and restart the gateway.
