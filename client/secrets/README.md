# client/secrets (not in git)

Create these files by hand; everything else in this folder is ignored by git.

| File | Contents | Used by |
|---|---|---|
| `service_token.txt` | Bearer token of the GPU service; the same value as `service_token.txt` next to `server/service.py` on the GPU box. Any random string, e.g. `python -c "import secrets; print(secrets.token_urlsafe(32))"` | `watcher.py`, `voice.py` (job API). In `single_pc` mode optional: the client falls back to `server/service_token.txt` |
| `bitrix_webhook.txt` | Bitrix24 incoming webhook URL with `calendar` and `user` permissions (a trailing example method like `/profile.json` is fine) | `bitrix.py`, `reminders.py` |
| `bitrix_mcp.json` | Instead of the webhook, for portals where incoming webhooks are switched off: a BitrixTasks-style MCP server with the tools `my_calendar`, `calendar_event_get` and `bitrix_read`. JSON keys: `endpoint` (the server's MCP URL); `mcp_remote_dir` (an installed `mcp-remote` 0.16.7 package folder, e.g. from `npm install mcp-remote@0.16.7`) or `sdk` (its `dist/chunk-*.js` file that exports `connectToRemoteServer`); optional `node` (path to node.exe, default `node`) and `ca` (a corporate root certificate, passed as `NODE_EXTRA_CA_CERTS`). Sign in once in a normal terminal with `npx mcp-remote@0.16.7 <endpoint>`; the watcher reuses that session from `~/.mcp-auth` and never opens a browser itself. Read-only: your calendar, event attendees and their names | `bitrix.py`, `reminders.py` |
| `telegram_token.txt` | Bot token from @BotFather; then send any message to the bot and run `python notify.py setup` | `notify.py` |
