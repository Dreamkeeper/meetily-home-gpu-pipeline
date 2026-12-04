// Read-only, windowless Bitrix24 calendar reader over a BitrixTasks-style MCP server (tools my_calendar,
// calendar_event_get, bitrix_read), reusing the OAuth session that mcp-remote already stored for the same
// Windows user (~/.mcp-auth). It never opens a browser: without a usable session it fails with
// MCP_SIGN_IN_REQUIRED, and you sign in once with `npx mcp-remote@0.16.7 <endpoint>`.
//
//   node bitrix_mcp.mjs <mcp-remote chunk that exports connectToRemoteServer>   (request JSON on stdin)
//   endpoint: env BITRIX_MCP_ENDPOINT
//   request: {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}  -> events in Bitrix24 REST shape
//            {"event_id": 123}                           -> [{name, position, status}]
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const endpoint = process.env.BITRIX_MCP_ENDPOINT;
const requireSignIn = () => { throw new Error('MCP_SIGN_IN_REQUIRED'); };

function text(value) {
    // Servers may wrap user-authored fields as <untrusted source="...">...</untrusted>; keep the text only.
    return value?.replace(/^<untrusted source="[^"]+">([\s\S]*)<\/untrusted>$/, '$1');
}

async function main() {
    if (!endpoint) throw new Error('MCP_NO_ENDPOINT');
    const request = JSON.parse(readFileSync(0, 'utf8'));
    const sdk = await import(pathToFileURL(process.argv[2]).href);
    const serverUrlHash = createHash('md5').update(endpoint).digest('hex');   // mcp-remote's token file key
    if (!await sdk.hasUsableTokens(serverUrlHash)) requireSignIn();
    const discovery = await sdk.discoverOAuthServerInfo(endpoint, {});
    if (new URL(discovery.authorizationServerUrl).origin !== new URL(endpoint).origin) {
        throw new Error('MCP_AUTH_ORIGIN_CHANGED');   // never hand the stored tokens to another host
    }
    const auth = new sdk.NodeOAuthClientProvider({
        ...discovery, serverUrl: discovery.authorizationServerUrl,
        resourceServerUrl: endpoint, serverUrlHash,
    });
    auth.redirectToAuthorization = requireSignIn;
    const client = new sdk.Client({name: 'meeting-watcher-calendar', version: '1.0.0'});
    async function call(name, args) {
        const reply = await client.callTool({name, arguments: args});
        if (reply.isError) throw new Error('MCP_CALENDAR_READ_FAILED');
        return reply.structuredContent ?? JSON.parse(reply.content[0].text);
    }
    try {
        await sdk.connectToRemoteServer(client, endpoint, auth, {}, requireSignIn, 'http-only');
        if (request.from && request.to) {
            const list = await call('my_calendar', {from_: request.from, to: request.to});
            if (!Array.isArray(list.events)) throw new Error('MCP_INVALID_EVENTS');
            return list.events.map(({id, name, date_from, date_to, is_meeting}) =>
                ({ID: id, NAME: text(name), DATE_FROM: date_from, DATE_TO: date_to, IS_MEETING: is_meeting}));
        }
        const event = await call('calendar_event_get', {event_id: request.event_id});
        if (!Array.isArray(event.attendees)) throw new Error('MCP_INVALID_ATTENDEES');
        const usersById = new Map();
        const ids = [...new Set(event.attendees.map(a => a.user_id).filter(Boolean))];
        for (let i = 0; i < ids.length; i += 50) {
            const users = await call('bitrix_read', {method: 'user.get', params: {ID: ids.slice(i, i + 50)}});
            if (!Array.isArray(users.result)) throw new Error('MCP_INVALID_USERS');
            for (const user of users.result) usersById.set(String(user.ID), user);
        }
        return event.attendees.map(a => {
            const u = usersById.get(String(a.user_id));
            return u && {
                name: [text(u.NAME), text(u.LAST_NAME)].filter(Boolean).join(' '),
                position: text(u.WORK_POSITION) || null,
                status: a.status ?? null,
            };
        }).filter(p => p?.name);
    } finally {
        await client.close();
    }
}

try {
    process.stdout.write(JSON.stringify(await main()));
} catch (error) {
    // Only a fixed error code leaves this process: no server responses or OAuth URLs in the watcher log.
    const messages = [error, error.cause].map(e => e?.message ?? '');
    const code = messages.find(m => /^MCP_[A-Z_]+$/.test(m)) ?? 'MCP_UNAVAILABLE';
    process.stdout.write(JSON.stringify({error: code}));
    process.exitCode = 1;
}
