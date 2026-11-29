import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import {
    chat, closeClients, connectBrowser, counts, createRoom, credentialRequests,
    join, joinCall, newPage, pages, pairKeeper, score, snapshot,
} from './run.mjs';

const report = (stage, values) => console.log(JSON.stringify({ stage, ...values }));
const containerPrefix = process.env.CALL_CONTAINER_PREFIX || 'fsn-call';

async function admitGuests(keeper, name, count) {
    const invite = await createRoom(keeper, name);
    const guests = [];
    while (guests.length < count) {
        const guest = await newPage(pages.length, false);
        await join(guest, invite, false, keeper);
        guests.push(guest);
    }
    report('enrolled', { room: name, guests: count });
    return guests;
}

async function checkChats(rooms, stage) {
    for (const [index, group] of rooms.entries()) {
        const message = 'Room ' + (index + 1) + ' ' + stage;
        await chat(group.at(-1), message, group);
        for (const other of rooms[1 - index]) {
            assert(!(await other.locator('#chatLog').innerText()).includes(message), 'Message appeared in the other room');
        }
    }
}

function sampleQuality(before, after, seconds) {
    const framesPerSecond = [], jitter = [], loss = [];
    for (const [receiver, peers] of after.entries()) {
        for (const peer of peers) {
            const old = before[receiver].find(row => row.local === peer.local && row.peer === peer.peer);
            if (!old || !peer.route) continue;
            let frames = 0;
            for (const [mid, count] of Object.entries(peer.inboundVideo)) {
                frames += Math.max(0, count - (old.inboundVideo[mid] ?? 0));
            }
            framesPerSecond.push(frames / seconds);
            jitter.push(peer.jitter * 1000);
            const lost = Math.max(0, peer.lostAudio - old.lostAudio);
            const received = Math.max(0, peer.incomingAudio - old.incomingAudio);
            if (lost + received > 0) loss.push(100 * lost / (lost + received));
        }
    }
    const sorted = framesPerSecond.sort((a, b) => a - b);
    const round = n => Number.isFinite(n) ? +n.toFixed(2) : null;
    return { minFps: round(sorted[0]), medianFps: round(sorted[Math.floor(sorted.length / 2)]),
        maxJitterMs: round(Math.max(...jitter)), maxAudioLossPercent: round(Math.max(...loss)) };
}

function progressingRelayPaths(before, after, groups) {
    const paths = new Map();
    for (const group of groups) {
        const byOrigin = new Map();
        for (const page of group) {
            for (const row of after[page]) if (row.local) byOrigin.set(row.local, { page, row });
        }
        for (const receiver of group) {
            for (const peer of after[receiver]) {
                const sender = byOrigin.get(peer.peer);
                if (!peer.route || !peer.relayCandidate || !sender || sender.page === receiver || sender.row.peer !== peer.local) continue;
                const old = before[receiver].find(row => row.local === peer.local && row.peer === peer.peer);
                if (!old?.route || old.relayCandidate !== peer.relayCandidate || old.relayExpiresAt !== peer.relayExpiresAt) continue;
                const camera = Object.entries(peer.inboundVideo).some(([mid, frames]) =>
                    !sender.row.shareMids.includes(mid) && frames > (old.inboundVideo[mid] ?? 0));
                if (!camera || peer.incomingAudio <= old.incomingAudio || peer.energy <= old.energy) continue;
                const direction = `${sender.page}/${receiver}`;
                if (!paths.has(direction)) paths.set(direction, []);
                paths.get(direction).push(peer);
            }
        }
    }
    return paths;
}

async function run() {
    await connectBrowser(process.env.CALL_BROWSER_ENDPOINT);
    const keeper = await newPage(0, false);
    await pairKeeper(keeper);

    // One keeper creates both rooms. Five guests stay in B while the keeper calls in A.
    const roomB = await admitGuests(keeper, 'Room B', 5);
    const roomA = [keeper, ...await admitGuests(keeper, 'Room A', 4)];
    const rooms = [roomA, roomB];
    await checkChats(rooms, 'before calls');

    for (let i = 0; i < 5; i++) {
        await Promise.all(rooms.map(group => joinCall(group[i])));
        report('joined', { devicesPerRoom: i + 1, ...counts(containerPrefix) });
    }

    const groups = rooms.map(group => group.map(page => pages.indexOf(page)));
    const expectedPaths = groups.reduce((total, group) => total + group.length * (group.length - 1), 0);
    const started = Date.now();
    let deadline = started + 120_000; // Initial connection establishment.
    let previousAt = started, healthyAt, lastExpiryMs, initialPaths, httpExpiries;
    let healthySamples = 0, afterExpiry = 0;
    let before = await snapshot(pages.length);
    while (Date.now() < deadline) {
        await delay(5000);
        const after = await snapshot(pages.length);
        const now = Date.now();
        const media = groups.map(indices => {
            const row = score(indices.map(i => before[i]), indices.map(i => after[i]), -1);
            return { relay: row.relayPaths, audio: row.audio, camera: row.camera };
        });
        const full = media.every(room => room.relay === 20 && room.audio === 20 && room.camera === 20);
        const paths = progressingRelayPaths(before, after, groups);
        healthySamples = full && paths.size === expectedPaths ? healthySamples + 1 : 0;
        if (healthyAt === undefined && healthySamples === 2) {
            // Only use the TURN credentials configured on progressing relay paths.
            const expiries = [...paths.values()].flat().map(path => path.relayExpiresAt);
            assert(expiries.every(expiry => Number.isSafeInteger(expiry) && expiry * 1000 > now),
                'Missing or expired initial TURN login on an active media path');
            initialPaths = paths;
            lastExpiryMs = 1000 * Math.max(...expiries);
            httpExpiries = pages.map((_, i) => Math.max(...credentialRequests
                .filter(r => r.index === i && r.status === 200 && Number.isSafeInteger(r.expiresAt)).map(r => r.expiresAt)));
            healthyAt = now;
            deadline = Math.max(lastExpiryMs, healthyAt + 300_000) + 90_000;
        }
        const renewedPaths = initialPaths ? [...paths].filter(([direction, peers]) =>
            peers.every(peer => Number.isSafeInteger(peer.relayExpiresAt)
                && peer.relayExpiresAt * 1000 > Math.max(lastExpiryMs, now)
                // Changing an existing peer's configuration can retain its old allocation.
                && initialPaths.get(direction)?.every(initial => initial.local !== peer.local))).length : 0;
        const pastOriginalExpiry = previousAt >= lastExpiryMs;
        afterExpiry = full && pastOriginalExpiry && renewedPaths === expectedPaths ? afterExpiry + 1 : 0;
        const httpRefreshed = httpExpiries?.filter((old, i) => Number.isFinite(old) &&
            credentialRequests.some(r => r.index === i && r.status === 200 && r.expiresAt > old)).length ?? 0;

        report('sample', { elapsedSeconds: Math.round((now - started) / 1000), rooms: media, renewedPaths, httpRefreshed,
            pastOriginalExpiry, ...sampleQuality(before, after, (now - previousAt) / 1000),
            ...counts(containerPrefix) });
        if (afterExpiry >= 2 && now - healthyAt >= 300_000) {
            await checkChats(rooms, 'after renewal');
            report('pass', { seconds: Math.round((now - started) / 1000), devices: pages.length, renewedPaths, httpRefreshed });
            return;
        }
        before = after;
        previousAt = now;
    }
    throw Error('Two consecutive full media samples required before and after TURN expiry, with a renewed relay candidate on every path');
}

try {
    await run();
} catch (error) {
    // Playwright errors can contain a room invitation URL. Keep those local to the browser.
    console.error(String(error.message).split('\n')[0].replace(/#[^\s"']+/g, '[room invitation]'));
    process.exitCode = 1;
} finally {
    await closeClients();
}
