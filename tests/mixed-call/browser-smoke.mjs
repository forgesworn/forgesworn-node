import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import {
    chat, closeClients, connectBrowser, counts, createRoom, credentialRequests, join, joinCall,
    measure, newPage, pairKeeper,
} from './run.mjs';

const docker = (...args) => execFileSync('docker', args, { encoding: 'utf8', timeout: 15000 }).trim();
const rotation = fileURLToPath(new URL('./rotate.py', import.meta.url));
const rotate = mode => execFileSync('python3', [rotation, mode], { stdio: 'inherit', timeout: 130000 });
const report = (stage, fields = {}) => console.log(JSON.stringify({ stage, ...fields }));

async function waitUntil(check, label, timeoutMs) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        if (check()) return;
        await delay(500);
    }
    throw new Error(label);
}

async function interruptLink() {
    const [id, owner] = docker('inspect', '--format', '{{.Id}} {{index .Config.Labels "fsn-call"}}',
        'fsn-call-home-link').split(' ');
    assert.equal(owner, process.env.CALL_LAB_ID, 'The home adapter must belong to this run');
    const port = docker('port', 'fsn-call-front', '443/tcp').split(':').at(-1);
    const probe = () => spawnSync('curl', ['-fsS', '--max-time', '2', '--noproxy', '*',
        '--cacert', process.env.CALL_LAB + '/cert/ca.crt',
        '--connect-to', 'room.call.test:443:127.0.0.1:' + port, 'https://room.call.test/node/v1/info'],
    { encoding: 'utf8', timeout: 3000 });
    const serviceKey = response => {
        assert.equal(response.status, 0, 'The room service must be reachable');
        const key = JSON.parse(response.stdout).serviceKey;
        assert.match(key, /^[a-f0-9]{64}$/);
        return key;
    };
    const original = serviceKey(probe());
    const started = Date.now();
    docker('stop', '--time', '2', id);
    try {
        const closed = probe();
        assert.notEqual(closed.status, 0, 'The edge must refuse new room connections while home is offline');
        await delay(3000);
    } finally {
        docker('start', id);
    }
    await waitUntil(() => probe().status === 0, 'The room service did not reconnect', 20000);
    assert.equal(serviceKey(probe()), original, 'The node identity changed during recovery');
    report('link-reconnected', { elapsedMs: Date.now() - started, sameServiceKey: true });
}

function roomCount() {
    const value = JSON.parse(docker('exec', 'fsn-call-home', '/opt/kithmoot-node/kithmoot-node',
        'status', '--state', '/data/managed'));
    const status = value.result ?? value;
    assert(Number.isInteger(status.rooms), 'The managed node did not report a room count');
    return status.rooms;
}

async function run() {
    await connectBrowser(process.env.CALL_BROWSER_ENDPOINT);
    const keeper = await newPage(0, false);
    await pairKeeper(keeper);
    const invite = await createRoom(keeper, 'Disposable Link call');
    const guest = await newPage(1, false);
    await join(guest, invite, false, keeper);
    assert.equal(roomCount(), 1);
    await chat(keeper, 'Keeper before the interruption');
    await chat(guest, 'Guest before the interruption');
    await joinCall(keeper);
    await joinCall(guest);
    assert(await measure('initial-media', 2, -1, 55), 'Both TURN/TLS media directions must work');

    rotate('--expect-deferred');
    assert(await measure('media-after-deferral', 2, -1, 25), 'Deferral must preserve media');
    await interruptLink();
    assert(await measure('recovered-media', 2, -1, 100), 'Both media directions must recover in the original call');
    await chat(guest, 'Guest after the interruption');
    await chat(keeper, 'Keeper after the interruption');

    await guest.locator('#leaveCall').click();
    await keeper.locator('#leaveCall').click();
    await waitUntil(() => counts().allocations === 0, 'The ended call still has TURN allocations', 65_000);
    rotate('--if-idle');
    await keeper.locator('#roomIdentity').click();
    await keeper.locator('#endRoom').click();
    await keeper.locator('#actionConfirm').click();
    await waitUntil(() => roomCount() === 0, 'The disposable room did not close on the node', 25_000);
    const issued = credentialRequests.filter(request => request.status === 200);
    assert.deepEqual([...new Set(issued.map(request => request.index))].sort(), [0, 1]);
    for (const request of issued) {
        assert.deepEqual(request.urls, ['turns:turn.room.call.test:443?transport=tcp']);
    }
    report('browser-smoke-pass', { directions: 2, chat: 'both ways before and after the fault', roomClosed: true });
}

try {
    await run();
} catch (error) {
    // Playwright error messages can contain a private room invitation.
    console.error(String(error.message).split('\n')[0].replace(/#[^\s"']+/g, '[room invitation]'));
    process.exitCode = 1;
} finally {
    await closeClients();
}
