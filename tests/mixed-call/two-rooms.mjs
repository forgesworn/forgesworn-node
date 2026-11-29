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
    const started = Date.now();
    let deadline = started + 120_000; // Initial connection establishment.
    let previousAt = started, healthyAt, lastExpiryMs, expiries;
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
        healthySamples = full ? healthySamples + 1 : 0;
        if (healthyAt === undefined && healthySamples === 2) {
            // A device can fetch credentials on admission and again on joining its
            // call. Only renewals after both rooms are passing qualify this run.
            expiries = pages.map((_, i) => Math.max(...credentialRequests
                .filter(r => r.index === i && r.status === 200).map(r => r.expiresAt)));
            assert(expiries.every(Number.isSafeInteger), 'Missing initial TURN expiry for one of the ten devices');
            lastExpiryMs = 1000 * Math.max(...expiries);
            assert(lastExpiryMs > now, 'All initial TURN credentials have already expired');
            healthyAt = now;
            deadline = Math.max(lastExpiryMs, healthyAt + 300_000) + 90_000;
        }
        afterExpiry = full && previousAt >= lastExpiryMs ? afterExpiry + 1 : 0;
        const refreshed = expiries?.filter((old, i) =>
            credentialRequests.some(r => r.index === i && r.status === 200 && r.expiresAt > old)).length ?? 0;

        report('sample', { elapsedSeconds: Math.round((now - started) / 1000), rooms: media, refreshed,
            pastOriginalExpiry: previousAt >= lastExpiryMs, ...sampleQuality(before, after, (now - previousAt) / 1000),
            ...counts(containerPrefix) });
        if (afterExpiry >= 2 && refreshed === 10 && now - healthyAt >= 300_000) {
            await checkChats(rooms, 'after renewal');
            report('pass', { seconds: Math.round((now - started) / 1000), devices: pages.length });
            return;
        }
        before = after;
        previousAt = now;
    }
    throw Error('Two consecutive full media samples required before and after TURN expiry, with all ten credentials refreshed');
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
