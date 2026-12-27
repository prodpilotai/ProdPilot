# IDE compatibility

ProdPilot is a standard MCP server over stdio with no code for any particular
editor. This page says how each client connects, how it behaves around tool
calls, and what was observed in it.

## Clients

| Client | Connect with | Asks before a tool call | Last checked |
| --- | --- | --- | --- |
| VS Code with GitHub Copilot | `prodpilot connect vscode` | Before a tool's first call; you can allow it for the session | 2.0.0, December 2026 |
| Cursor | `prodpilot connect cursor` | Not on a fresh install | 2.0.0, December 2026 |
| Devin, formerly Windsurf | `prodpilot connect devin --project PATH` | Before every call | 1.1.0, October 2026 |

Any other MCP client can start the server with `prodpilot serve`.

## The fix loop in each editor

For 2.0.0 the editors' own agents were given real public projects and asked to fix
every failing rule through ProdPilot. ProdPilot's checkers scored the result.

| Editor | Project | Rules fixed | Score before and after | Rules broken |
| --- | --- | --- | --- | --- |
| VS Code 1.151, Copilot | Express | 15 of 16 | 26 to 87 | none |
| VS Code 1.151, Copilot | React with Vite | 13 of 13 | 29 to 100 | none |
| Cursor 3.27 | Express | 16 of 16 | 26 to 88 | none |

The rule left open in VS Code is STR-002. ProdPilot blocked the refactor and the
agent undid it. A fourth run, Cursor with the React project, is not counted: the
server was not switched on in Cursor when the agent started. These are single runs
that show the loop works in the editor. They do not measure a success rate.

## Things to know

**Cursor runs tools without asking on a fresh install.** Nothing in the client then
stops the agent from calling `prodpilot_deploy`; the tool's description tells the
agent to confirm with you first. Turn on approval for tool calls in Cursor's
settings if you want to confirm every deploy yourself.

**Cursor starts with a new server switched off.** Open **Settings**, **MCP**, and
switch `prodpilot` on before you ask the agent for anything.

**Cursor labels ProdPilot's log lines as errors.** They are the ordinary log,
written to stderr because stdout carries the protocol.

**Devin needs its own file.** Devin imports the configurations of other clients but
blanks the `${workspaceFolder}` they use, so it cannot start the server from them.
`prodpilot connect devin` writes `.devin/mcp_config.local.json` with an absolute
path, and warns if Git would commit it.

**VS Code can refuse the first connection.** Copilot's agent opens on the 2026-07-28
protocol and then sends the older handshake on the same connection. The MCP SDK
refuses that by design with error -32022, and the client's automatic retry
connects. If it does not, restart `prodpilot` from **MCP: List Servers**.

**The largest response.** The blueprint of an Express project is 11,988 bytes. It
arrives whole in Cursor and Devin. Copilot's agent stores a response of that size in
a file and reads it back, which can ask for one more approval. Every other response
is about 3 KB or less.

## Checked on every change

`tests/test_clients.py` starts the server with the exact command each committed
client configuration names, lists the five tools, and calls each of them over the
real transport. A configuration that stops working fails the suite.
