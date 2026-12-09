import { pathToFileURL, fileURLToPath } from 'node:url';
import { calibrateAndroidOutput, nativeFrameReport, preflightAndroidOutput, recordAndroidOutput } from './android-output.mjs';
import { receiverReport, startReceiverSampling, waveformCompleteness } from './receiver-sampling.mjs';
import { openAndroidAudioObserver } from './android-audio-observer.mjs';
import { openAndroidRepair } from './android-repair.mjs';
import { countDesktopTlsSockets, observeDesktopListener } from './desktop-listener.mjs';
import { reconnectStages } from './reconnect-stages.mjs';
import { installRecoveryEvents, recoveryClocks, RecoveryTiming } from './recovery-timing.mjs';
import { chatPassed, chatProbe, nativeChatReport, rendererReceipts, submitRendererChat } from './recovery-chat.mjs';
import { desktopPeerStates } from '../desktop-peer-states.mjs';
import assert from 'node:assert/strict';
import { execFile, execFileSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { setTimeout as delay } from 'node:timers/promises';
import { promisify } from 'node:util';

const require = createRequire(process.env.KITHMOOT_CHECKOUT + '/package.json');
const { chromium, _electron: electron } = require('playwright');
const { expect } = require('@playwright/test');
const { generateSecretKey, finalizeEvent, getPublicKey } = require('nostr-tools/pure');
const { getConversationKey, encrypt, decrypt } = require('nostr-tools/nip44');
const lab = process.env.CALL_LAB;
const webHome = 'https://app.call.test/j/';
const desktopHome = 'https://kithmoot.forgesworn.dev/j/';
const roomHost = 'room.call.test';
const log = (stage, args = {}) => console.log(JSON.stringify({ stage, elapsedMs: Date.now() - start, ...args }));
const wanted = 4;
const desktopMode = true;
const nativeMode = true;
const start = Date.now();
const contexts = [];
const pages = [];
let browser;
let app;
let nativeRepair;
let androidAudioObserver;
const credentialRequests = [];
const accessResponses = [];
const run = promisify(execFile);

async function android(operation, ...args) {
    try {
        const { stdout } = await run('python3', [fileURLToPath(new URL('./android.py', import.meta.url)), operation, ...args], { timeout: 115000 });
        for (const val of stdout.trim().split('\n')) if (val) console.log(val);
        return stdout.trim();
    } catch (error) {
        for (const line of String(error.stdout ?? '').trim().split('\n')) {
            if (line.startsWith('{"androidDecodedFrameAdvances":') || line.startsWith('{"androidRecoveryChat') || line.startsWith('{"androidCallControls":') || line.startsWith('{"androidAdmissionControls":')) console.log(line);
        }
        console.log(String(error.stderr ?? '').split('\n').filter(line => line.startsWith('RuntimeError:')).join('\n'));
        throw new Error('Android fixture step failed: ' + operation, { cause: error });
    }
}

async function initContext(context, index, keeper) {
    await context.addInitScript(({ roomHost, index }) => {
        if (!window.isSecureContext) return;
        localStorage.setItem('kithmoot.relays.v1', JSON.stringify({ default: [
            { url: 'wss://app.call.test/__test-relay', read: true, write: true },
        ] }));
        localStorage.setItem('kithmoot.name', index === 0 ? 'Keeper' : 'Caller ' + index);
        localStorage.setItem('kithmoot.call.micOnJoin', 'off');
        localStorage.setItem('kithmoot.call.voicePreset', 'off');
        const Audio = window.AudioContext;
        window.AudioContext = class extends Audio { constructor(options = {}) { super({ ...options, sinkId: { type: 'none' } }); } };
        const Socket = window.WebSocket;
        window.WebSocket = class extends Socket {
            constructor(url, protocols) {
                const target = new URL(url);
                if (target.host === roomHost && target.pathname === '/events') {
                    super(url, protocols);
                    for (const event of ['open', 'close']) this.addEventListener(event, () => {
                        window.qaRecoveryEvents.push({ at: Date.now(), event: 'room-socket-' + event });
                    });
                } else {
                    super('wss://app.call.test/__test-relay', protocols);
                }
            }
        };

        const Peer = window.RTCPeerConnection;
        window.qaPeers = [];
        window.qaIce = [];
        window.RTCPeerConnection = class extends Peer {
            constructor(options) {
                super(options);
                window.qaWatchConnection(this, window.qaPeers.push(this) - 1);
                this.addEventListener('icecandidateerror', e => {
                    const url = String(e.url);
                    window.qaIce.push([e.errorCode, url.startsWith('turns:turn.room.call.test:443')]);
                });
            }
        };

        const getUserMedia = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
        navigator.mediaDevices.getUserMedia = async constraints => {
            const defaultVideo = constraints?.video && { width: 320, height: 240, frameRate: { max: 12 } };
            if (!constraints?.audio) return getUserMedia({ ...constraints, video: defaultVideo });
            // The output-free audio sink lets the renderer clock advance on
            // hosts where headless Chromium has no working speaker device.
            const audio = new AudioContext({ sampleRate: 48000, sinkId: { type: 'none' } });
            const tone = audio.createOscillator();
            tone.type = 'triangle';
            tone.frequency.value = 350 + 40 * index;
            const volume = audio.createGain();
            volume.gain.value = 0.24;
            const destination = audio.createMediaStreamDestination();
            tone.connect(volume).connect(destination);
            tone.start();
            await audio.resume();
            const result = destination.stream;
            (window.qaAudio ??= []).push(audio);
            if (defaultVideo) {
                const camera = await getUserMedia({ video: defaultVideo });
                for (const track of camera.getVideoTracks()) result.addTrack(track);
            }
            return result;
        };
    }, { roomHost, index });
    await context.addInitScript(installRecoveryEvents);
    if (keeper) {
        const key = generateSecretKey();
        await context.exposeFunction('qaPubkey', async () => getPublicKey(key));
        await context.exposeFunction('qaSign', async envelope => finalizeEvent(envelope, key));
        await context.exposeFunction('qaEncrypt', async (peer, value) => encrypt(value, getConversationKey(key, peer)));
        await context.exposeFunction('qaDecrypt', async (peer, value) => decrypt(value, getConversationKey(key, peer)));
        await context.addInitScript(() => {
            window.nostr = {
                getPublicKey: window.qaPubkey, signEvent: window.qaSign,
                nip44: { encrypt: window.qaEncrypt, decrypt: window.qaDecrypt },
            };
        });
    }
}

async function newPage(index, desktop = index === 1 && desktopMode) {
    let context;
    let page;
    if (desktop) {
        const desktopRoot = lab + '/kithmoot/desktop';
        const packaged = process.env.CALL_SIGNED_DESKTOP;
        const profile = lab + '/desktop-user-' + index;
        const executable = packaged ?? desktopRoot + '/node_modules/electron/dist/Electron.app/Contents/MacOS/Electron';
        const spki = execFileSync('sh', ['-c', 'openssl x509 -pubkey -noout -in "$1" | openssl pkey -pubin -outform der | openssl dgst -sha256 -binary | openssl base64 -A',
            'spki', lab + '/cert/room.crt'], { encoding: 'utf8' }).trim();
        app = await electron.launch({
            executablePath: executable,
            args: [...(packaged ? ['--user-data-dir=' + profile] : [desktopRoot]), '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream',
                '--allow-loopback-in-peer-connection', '--autoplay-policy=no-user-gesture-required',
                '--no-proxy-server', '--ignore-certificate-errors-spki-list=' + spki,
                '--host-resolver-rules=MAP app.call.test [::1], MAP room.call.test [::1], MAP turn.room.call.test [::1], MAP * ~NOTFOUND',
            ],
            env: { ...process.env, KITHMOOT_DESKTOP_TEST_PROFILE: profile },
            timeout: 30000,
        });
        if (packaged) {
            const runtime = await app.evaluate(({ app }) => ({
                packaged: app.isPackaged, version: app.getVersion(), profile: app.getPath('userData'),
                electron: process.versions.electron,
            }));
            assert.equal(runtime.packaged, true);
            assert.equal(runtime.version, process.env.CALL_CLIENT_VERSION);
            assert.equal(runtime.profile, profile);
            log('desktop-runtime', { packaged: true, version: runtime.version, electron: runtime.electron });
        }
        context = app.context();
        page = await app.firstWindow();
    } else {
        context = await browser.newContext({
            permissions: ['camera', 'microphone'], serviceWorkers: 'block',
            viewport: { width: 1360, height: 890 },
        });
        contexts.push(context);
        page = await context.newPage();
    }
    page.setDefaultTimeout(16000);
    await initContext(context, index, index === 0);
    if (desktop) await page.waitForURL(desktopHome, { waitUntil: 'commit' });
    let accessSuccesses = 0;
    let lastAccessReport = 0;
    page.on('response', async response => {
        try {
            const url = new URL(response.url());
            if (['app.call.test', 'kithmoot.forgesworn.dev'].includes(url.hostname) &&
                url.pathname.endsWith('.js') && !/javascript/i.test(response.headers()['content-type'] ?? '')) {
                log('fixture-asset-response', { index, status: response.status(), name: url.pathname.split('/').at(-1) });
            }
            if (url.hostname !== roomHost) return;
            if (url.pathname === '/node/v1/access') {
                if (response.request().method() === 'POST' && response.ok()) accessResponses.push({ index, receivedAt: Date.now() });
                if (response.ok()) accessSuccesses++;
                if (!response.ok() || Date.now() - lastAccessReport >= 15000) {
                    log('access-response', { index, status: response.status(), successes: accessSuccesses });
                    lastAccessReport = Date.now();
                }
                return;
            }
            if (url.pathname !== '/v1/credentials' || response.request().method() !== 'POST') return;
            const value = response.ok() ? await response.json() : {};
            const elapsed = Math.round((Date.now() - start) / 1000);
            credentialRequests.push({ index, status: response.status(), expiresAt: value.expiresAt, elapsed,
                receivedAt: Date.now(), urls: value.urls });
            log('credential-response', { index, status: response.status(),
                expiresInSeconds: typeof value.expiresAt === 'number' ? value.expiresAt - Math.floor(Date.now() / 1000) : null });
        } catch {}
    });
    page.on('requestfailed', request => {
        const url = new URL(request.url());
        if (url.hostname === roomHost && url.pathname === '/node/v1/access') {
            log('access-request-failed', { index, successes: accessSuccesses });
        }
        if (url.hostname === roomHost && url.pathname === '/v1/credentials') {
            log('credential-request-failed', { index });
        }
    });
    page.on('pageerror', error => log('page-error', { index, name: error.name }));
    pages.push(page);
    return page;
}

async function openSettings(page, name) {
    await page.locator('#openAppSettings').click();
    await page.locator('#settingsPane .infoRow').filter({ has: page.locator('.infoRowTitle', { hasText: new RegExp('^' + name + '$') }) }).click();
    await expect(page.locator('#settingsTitle')).toHaveText(name);
}

async function pairKeeper(keeper) {
    const pairing = readFileSync(lab + '/pairing.txt', 'utf8').match(/#kithmoot-node=[-\w]+/)?.[0];
    assert(pairing, 'Fixture pairing is present');
    await keeper.goto(webHome + '?signin=nostr');
    await keeper.getByRole('button', { name: /Browser extension/ }).click();
    await expect(keeper.locator('#homeSignIn')).toBeHidden({ timeout: 25000 });
    await openSettings(keeper, 'Calls');
    await keeper.locator('#settingsPane .infoRow').filter({ has: keeper.locator('.infoRowTitle', { hasText: /^Your KithMoot node$/ }) }).click();
    await keeper.locator('#nodePairingInput').fill(pairing);
    await keeper.locator('#nodePair').click();
    await keeper.locator('#actionConfirm').click();
    await expect(keeper.locator('#nodeHost')).toHaveText(roomHost, { timeout: 25000 });
}

async function createRoom(keeper, roomName = 'Disposable call qualification') {
    await keeper.locator('#railChats').click();
    if (await keeper.locator('#newRoom').isVisible()) {
        await keeper.locator('#newRoom').click();
    } else {
        await keeper.locator('#newMenuButton').click();
        await keeper.locator('#newMenuRoom').click();
    }
    await keeper.locator('#roomName').fill(roomName);
    if (await keeper.locator('#newRoomYourName').isVisible()) await keeper.locator('#newRoomYourName').fill('Keeper');
    await expect(keeper.locator('#roomOnNode')).toBeChecked();
    await keeper.locator('#create').click();
    await expect(keeper.locator('#chatInput:visible, #join:visible').first()).toBeVisible({ timeout: 25000 });
    if (await keeper.locator('#join').isVisible()) {
        await keeper.locator('#join').click();
    }
    await expect(keeper.locator('#chatInput')).toBeVisible({ timeout: 20000 });
    return keeper.url();
}

async function admit(keeper) {
    const card = keeper.locator('.approvalCard.knock');
    await expect(card).toHaveCount(1, { timeout: 30000 });
    await card.getByRole('button', { name: 'Let in', exact: true }).click();
}

async function join(page, invite, desktop, keeper = pages[0]) {
    const destination = desktop ? desktopHome + new URL(invite).hash : invite;
    const fragmentOnly = desktop && page.url().split('#')[0] === destination.split('#')[0];
    await page.goto(destination, { waitUntil: 'commit' });
    // The invitation is the first document that needs the fixture init scripts.
    // Re-enter a fragment-only invitation as the signed deep-link handler does.
    if (fragmentOnly) await page.reload({ waitUntil: 'commit', timeout: 45000 });
    if (desktop) await page.waitForFunction(() => window.qaRecoveryIdentities instanceof Map &&
        Array.isArray(window.qaPeers), null, { timeout: 30000 });
    await page.locator('#actionConfirm').click();
    await admit(keeper);
    await expect(page.locator('#chatInput')).toBeVisible({ timeout: 30000 });
}

async function chat(page, message, recipients = pages) {
    await page.locator('#chatInput').fill(message);
    await page.locator('#chatInput').press('Enter');
    for (const other of recipients) {
        await expect(other.locator('#chatLog')).toContainText(message, { timeout: 24000 });
    }
}

async function joinCall(page) {
    await page.locator('#callToggle').click();
    await expect(page.locator('#deviceControls')).toBeVisible();
    const microphone = page.locator('#toggleMic');
    if (await microphone.getAttribute('data-on') !== 'true') await microphone.click();
    await expect(page.locator('#toggleMic')).toHaveAttribute('data-on', 'true', { timeout: 20000 });
    const camera = page.locator('#toggleCamera');
    if (await camera.getAttribute('data-on') !== 'true') await camera.click();
    await expect(page.locator('#toggleCamera')).toHaveAttribute('data-on', 'true', { timeout: 20000 });
}

async function snapshot(active) {
    return Promise.all(pages.slice(0, active).map(page => page.evaluate(async () => {
        const stats = [];
        const origin = description => /^o=\S+ (\S+)/m.exec(description?.sdp ?? '')?.[1] ?? null;
        for (const call of window.qaPeers ?? []) {
            if (call.connectionState !== 'connected') continue;
            const rows = await call.getStats().catch(() => null);
            if (!rows || call.connectionState !== 'connected') continue;
            const state = { local: origin(call.localDescription), peer: origin(call.remoteDescription),
                incomingAudio: 0, lostAudio: 0, jitter: 0, energy: 0, outgoingAudio: 0, sentVideo: 0, route: false, inboundVideo: {},
                sentByMid: {}, shareMids: [], relayCandidate: null, relayExpiresAt: null };
            for (const entry of rows.values()) {
                if (entry.type === 'transport' && entry.selectedCandidatePairId) {
                    const pair = rows.get(entry.selectedCandidatePairId);
                    const local = rows.get(pair?.localCandidateId);
                    const remote = rows.get(pair?.remoteCandidateId);
                    const tls = local?.relayProtocol === 'tls';
                    if (tls && local?.candidateType === 'relay' && remote?.candidateType === 'relay'
                        && local?.url?.startsWith('turns:turn.room.call.test:443')) {
                        state.route = true;
                        state.relayCandidate = local.id;
                        const turnUrl = url => url.replace(/\?transport=tcp$/, '');
                        const server = call.getConfiguration().iceServers?.find(({ urls }) =>
                            [urls].flat().some(url => turnUrl(url) === turnUrl(local.url)));
                        const expiry = /^(\d{1,12}):[a-f0-9]{24}$/.exec(server?.username ?? '')?.[1];
                        if (expiry) state.relayExpiresAt = Number(expiry);
                    }
                }
                if (entry.type === 'inbound-rtp' && entry.kind === 'video') {
                    const mid = entry.mid ?? entry.trackIdentifier;
                    state.inboundVideo[mid] = (state.inboundVideo[mid] ?? 0) + (entry.framesDecoded ?? 0);
                }
                if (entry.type === 'inbound-rtp' && entry.kind === 'audio') {
                    state.incomingAudio += entry.packetsReceived ?? 0;
                    state.lostAudio += entry.packetsLost ?? 0;
                    state.jitter = Math.max(state.jitter, entry.jitter ?? 0);
                    state.energy += entry.totalAudioEnergy ?? 0;
                }
                if (entry.type === 'outbound-rtp' && entry.kind === 'audio') state.outgoingAudio += entry.packetsSent ?? 0;
                if (entry.type === 'outbound-rtp' && entry.kind === 'video') {
                    state.sentVideo += entry.framesEncoded ?? 0;
                    state.sentByMid[entry.mid] = (state.sentByMid[entry.mid] ?? 0) + (entry.framesEncoded ?? 0);
                }
            }
            state.shareMids = call.getTransceivers().filter(t => !!t.sender.track?.getSettings()?.displaySurface)
                .map(t => t.mid).filter(m => m !== null);
            stats.push(state);
        }
        return stats;
    })));
}

const knownBrowserOrigins = new Set();
function score(before, after, expectedShare) {
    for (const peers of [...before, ...after]) {
        for (const peer of peers) {
            if (peer.local) knownBrowserOrigins.add(peer.local);
        }
    }
    const byOrigin = new Map();
    after.forEach((rows, user) => rows.forEach(row => {
        if (row.local) byOrigin.set(row.local, { row, user });
    }));
    const paths = new Map();
    const nativePaths = new Map();
    const outputs = [0, 0, 0];
    after.forEach((rows, to) => rows.forEach(b => {
        const a = before[to].find(item => item.local === b.local && item.peer === b.peer);
        if (!a) return;
        outputs[0] += Number(b.outgoingAudio > a.outgoingAudio);
        outputs[1] += Number(b.sentVideo > a.sentVideo);
        outputs[2] += Number(b.incomingAudio > a.incomingAudio);
        if (!b.route) return;
        const other = byOrigin.get(b.peer);
        if (!other && nativeMode && b.peer && !knownBrowserOrigins.has(b.peer)) {
            nativePaths.set(to, {
                camera: Object.entries(b.inboundVideo).some(([mid, frames]) => frames > (a.inboundVideo[mid] ?? 0)),
                audio: b.energy > a.energy && b.incomingAudio > a.incomingAudio, nativePackets: b.incomingAudio > a.incomingAudio,
                sentAudio: b.outgoingAudio > a.outgoingAudio,
                sentCamera: b.sentVideo > a.sentVideo,
                sentShare: b.shareMids.some(mid => (b.sentByMid[mid] ?? 0) > (a.sentByMid[mid] ?? 0)),
            });
            return;
        }
        if (!other || other.user === to || other.row.peer !== b.local) return;
        const advanced = Object.entries(b.inboundVideo).filter(([mid, frames]) => frames > (a.inboundVideo[mid] ?? 0));
        const share = other.user === expectedShare && advanced.some(([mid]) => other.row.shareMids.includes(mid));
        const camera = advanced.some(([mid]) => !other.row.shareMids.includes(mid));
        const audio = b.incomingAudio > a.incomingAudio && b.energy > a.energy;
        const key = to + '/' + other.user;
        const previous = paths.get(key);
        paths.set(key, { share: share || previous?.share, camera: camera || previous?.camera, audio: audio || previous?.audio });
    }));
    const all = [...paths.values()];
    const native = [...nativePaths.values()];
    return { relayPaths: all.length, audio: all.filter(p => p.audio).length, camera: all.filter(p => p.camera).length,
        browserPaths: Object.fromEntries(paths), nativePaths: Object.fromEntries(nativePaths), share: all.filter(p => p.share).length, nativeRelay: native.length, nativeCamera: native.filter(p => p.camera).length,
        nativeAudio: native.filter(p => p.audio).length, nativeAudioPackets: native.filter(p => p.nativePackets).length, sentCameraToNative: native.filter(p => p.sentCamera).length,
        sentAudioToNative: native.filter(p => p.sentAudio).length, sentShareToNative: native.filter(p => p.sentShare).length, packetsSentPaths: outputs[0],
        framesSentPaths: outputs[1], packetsReceivedPaths: outputs[2] };
}

function counts(prefix = 'fsn-call') {
    const docker = (...args) => execFileSync('docker', ['exec', ...args], { encoding: 'utf8' });
    const edge = docker(prefix + '-edge', 'cat', '/proc/net/tcp').split('\n');
    const turn = docker(prefix + '-home', 'cat', '/proc/net/udp').split('\n');
    const sockets = edge.filter(line => {
        const fields = line.trim().split(/\s+/);
        return fields[1]?.endsWith(':2512') && fields[3] === '01'; // 9490
    }).length;
    const allocations = turn.filter(line => {
        const port = parseInt(line.trim().split(/\s+/)[1]?.split(':')[1], 16);
        return port >= 49160 && port <= 49287;
    }).length;
    return { sockets, allocations };
}

async function measure(stage, active, share, seconds = 44, androidInCall = false, timing) {
    const deadline = (timing?.restoredAt ?? Date.now()) + seconds * 1000;
    if (timing) timing.deadline = deadline;
    const expected = active * (active - 1);
    let best = {};
    let consecutive = 0;
    let lastReported = 0;
    while (Date.now() < deadline) {
        const before = await snapshot(active);
        const windowStart = Date.now();
        let after;
        if (timing) {
            timing.observe(before, windowStart);
            do {
                await delay(300);
                after = await snapshot(active);
                timing.observe(after, Date.now());
            } while (Date.now() - windowStart < 2000);
        } else {
            await delay(2000);
            after = await snapshot(active);
        }
        const windowEnd = Date.now();
        const row = score(before, after, share);
        const full = row.audio === expected && row.camera === expected && (share < 0 || row.share === active - 1)
            && (!androidInCall || (row.nativeCamera === active && row.sentCameraToNative === active
                && row.sentAudioToNative === active && row.nativeAudio === active && (share < 0 || row.sentShareToNative === 1)));
        if ((row.audio + row.camera + row.share + row.nativeCamera + row.nativeAudio) >
            ((best.audio ?? -1) + (best.camera ?? -1) + (best.share ?? -1) + (best.nativeCamera ?? -1) + (best.nativeAudio ?? -1))) best = row;
        if (Date.now() - lastReported > 1600 || full) {
            log(stage + '/sample', { active, ...row, windowStartMs: windowStart - start, windowEndMs: windowEnd - start,
                ...(timing ? {} : counts()) });
            lastReported = Date.now();
        }
        if (windowEnd > deadline) {
            log(stage + '/late-window', { overBudgetMs: windowEnd - deadline });
            break;
        }
        consecutive = full ? consecutive + 1 : 0;
        if (consecutive >= 2) {
            if (timing) timing.confirmedAt = windowEnd;
            log(stage, { active, result: 'pass', confirmedAtMs: windowEnd - start, ...row, ...counts() });
            return true;
        }
    }
    log(stage, { active, result: 'shortfall', best, ...counts() });
    for (const [index, page] of pages.slice(0, active).entries()) {
        const diag = await page.evaluate(() => ({
            audioContexts: (window.qaAudio ?? []).map(c => c.state),
            registrySize: (window.qaPeers ?? []).length,
            callOpen: document.querySelector('#callToggle')?.getAttribute('aria-expanded'),
            leaveVisible: !!document.querySelector('#leaveCall')?.getClientRects().length,
            active: (window.qaPeers ?? []).filter(p => p.connectionState !== 'closed').map(p => [p.connectionState, p.iceConnectionState]),
            ice: (window.qaIce ?? []).slice(-12),
        })).catch(() => ({}));
        const states = await page.evaluate(desktopPeerStates).catch(() => []);
        log('peer-diagnostics', { checkpoint: stage, index, ...diag, states });
    }
    try {
        execFileSync('docker', ['exec', 'fsn-call-home', '/opt/kithmoot-node/kithmoot-node', 'status', '--state', '/data/managed'],
            { stdio: 'ignore', timeout: 4000 });
        log('node-at-shortfall', { checkpoint: stage, status: 'available' });
    } catch {
        log('node-at-shortfall', { checkpoint: stage, status: 'unavailable' });
    }
    return false;
}

async function selectedDesktopRoutes() {
    const peers = (await snapshot(wanted))[1];
    const routes = peers.filter(peer => peer.route && peer.local && peer.peer &&
        peer.relayCandidate && Number.isSafeInteger(peer.relayExpiresAt));
    if (peers.length !== wanted || routes.length !== wanted ||
        new Set(routes.map(peer => peer.local)).size !== wanted || new Set(routes.map(peer => peer.peer)).size !== wanted) return [];
    return routes;
}

async function reportRecovery(stage, timing, clocks, faultAt, startRequestAt) {
    const observed = await timing.report(pages, clocks, faultAt);
    const firstResponse = (responses, index) => {
        const response = responses.find(row => row.index === index && row.receivedAt >= startRequestAt);
        return response ? response.receivedAt - timing.restoredAt : null;
    };
    const mints = credentialRequests.filter(row => row.status === 200);
    const sessionResponsesMs = pages.map((_, index) => ({
        index, access: firstResponse(accessResponses, index), credentials: firstResponse(mints, index),
    }));
    const recovery = { ...observed, sessionResponsesMs };
    log(stage + '/first-media', recovery);
    return recovery;
}

async function recoverDesktop(stage, targetExpiry = 0, hardExpiry = false) {
    const docker = (...args) => execFileSync('docker', args, { encoding: 'utf8' }).trim();
    const [sidecar, owner] = docker('container', 'inspect', 'fsn-call-desktop-ipv6',
        '--format', '{{.Id}} {{index .Config.Labels "fsn-call"}}').split(' ');
    assert.equal(owner, process.env.CALL_LAB_ID);
    assert.match(sidecar, /^[a-f0-9]{64}$/);
    const sessions = () => countDesktopTlsSockets(docker('exec', sidecar, 'cat', '/proc/net/tcp'), '01');
    const inspectPeers = async phase => {
        const states = await Promise.all(pages.map(page => page.evaluate(desktopPeerStates)));
        log(stage + '/peers', { phase, states });
    };
    const clocks = await recoveryClocks(pages);
    await inspectPeers('connected');
    const before = sessions();
    assert(before > 0);
    if (targetExpiry) {
        await delay(Math.max(0, targetExpiry - 4500 - Date.now()));
        if (Date.now() >= targetExpiry) throw new Error('Missed scheduled credential boundary');
    }
    const originals = hardExpiry ? await selectedDesktopRoutes() : [];
    const expires = originals.map(peer => peer.relayExpiresAt * 1000);
    if (hardExpiry) {
        assert.equal(originals.length, wanted, 'Four active selected desktop TURN/TLS routes immediately before cut');
        assert(Math.min(...expires) - Date.now() > 65000, 'All four active credentials precede their renewal window');
    }
    const sampleReceivers = process.env.CALL_ORDINARY_ONLY === '1';
    let nativeVideo;
    if (sampleReceivers) {
        // Settle the native sheet before the timed cut. A failed monitor still
        // permits capture of browser, desktop and emulator audio evidence.
        nativeVideo = run('python3', [fileURLToPath(new URL('./android.py', import.meta.url)), 'sample-video'],
            { timeout: 200000 }).then(({ stdout }) => JSON.parse(stdout), () => []);
        const deadline = Date.now() + 24000;
        while (!existsSync(lab + '/native-video-ready') && Date.now() < deadline) await delay(200);
    }
    const finishAndroidOutput = sampleReceivers ? await recordAndroidOutput(process.env) : null;
    if (sampleReceivers) {
        await Promise.all(pages.map(page => page.evaluate(startReceiverSampling)));
        await delay(2000);
    }
    docker('stop', '-t', '0', sidecar);
    const cutAt = Date.now();
    let restartRequestedAt;
    try {
        if (hardExpiry) {
            const observedInitialMints = originals.filter(peer => credentialRequests.some(r =>
                r.index === 1 && r.status === 200 && r.expiresAt === peer.relayExpiresAt)).length;
            log(stage + '/expired-credentials-start', { remainingMs: expires.map(end => end - cutAt), observedInitialMints });
            const deadline = Math.max(...expires) + 3000;
            await delay(Math.max(0, (deadline - Date.now()) / 2));
            const beforeSample = await snapshot(wanted);
            await delay(2000);
            const row = score(beforeSample, await snapshot(wanted), -1);
            const unaffected = Object.entries(row.browserPaths).filter(([key, path]) =>
                !key.split('/').includes('1') && path.audio && path.camera).length;
            const native = Object.entries(row.nativePaths).filter(([index, path]) =>
                index !== '1' && path.audio && path.camera && path.sentAudio && path.sentCamera).length;
            log(stage + '/during-outage', { unaffectedWebDirections: unaffected, unaffectedAndroidLinks: native });
            await delay(Math.max(0, deadline - Date.now()));
        } else {
            await delay(8000);
        }
    } finally {
        restartRequestedAt = Date.now();
        await run('docker', ['start', sidecar], { timeout: 15000 });
    }
    const dockerStartCompletedAt = Date.now();
    const listener = await observeDesktopListener(restartRequestedAt, async timeout => {
        const { stdout } = await run('docker', ['exec', sidecar, 'cat', '/proc/net/tcp'], { timeout });
        return stdout;
    });
    const restartAt = listener.observedReadyAt;
    const fromStart = at => at === null ? null : at - start;
    log(stage + '/listener-readiness', { probe: 'desktop-ingress-tcp-443-listen',
        dockerStartRequestedAtMs: fromStart(restartRequestedAt), dockerStartCompletedAtMs: fromStart(dockerStartCompletedAt),
        earliestPossibleReadyAtMs: fromStart(listener.earliestPossibleReadyAt), readyProbeStartedAtMs: fromStart(listener.readyProbeStartedAt),
        observedReadyAtMs: fromStart(restartAt), readinessBoundMs: listener.readinessBoundMs,
        probes: listener.probes, failedProbes: listener.failedProbes });
    if (restartAt === null) throw Error('Desktop TLS listener was not observed after Docker start');
    const timing = new RecoveryTiming(restartAt);
    const expiryOffsets = targetExpiry ? { stoppedMsFromExpiry: cutAt - targetExpiry, restoredMsFromExpiry: restartAt - targetExpiry } : {};
    log(stage + '/restored', { before, restoredAtMs: restartAt - start, interruptionMs: restartAt - cutAt,
        interruptionBoundsMs: [listener.earliestPossibleReadyAt - cutAt, restartAt - cutAt], ...expiryOffsets });
    if (targetExpiry && !(cutAt < targetExpiry && restartAt > targetExpiry)) process.exitCode = 2;
    const recovered = await measure(stage, wanted, -1, 120, true, timing);
    log(stage + '/timing', { recoveryMs: recovered ? timing.confirmedAt - restartAt : null, observationMs: Date.now() - restartAt,
        connections: sessions(), recovered });
    if (sampleReceivers) {
        const endAt = Date.now();
        // Android's visible counters refresh every two seconds. Keep its
        // reader through the next refreshes independently of the room gate.
        const stopVideo = delay(10000).then(() => {
            writeFileSync(lab + '/stop-native-video', '');
            return nativeVideo;
        });
        const [recordings, androidOutput, nativeSamples, afterClocks, recovery] = await Promise.all([
            Promise.all(pages.map(page => page.evaluate(() => window.qaStopReceiverSampling()))),
            finishAndroidOutput(cutAt, restartAt, endAt), stopVideo, recoveryClocks(pages),
            reportRecovery(stage, timing, clocks, cutAt, restartRequestedAt),
        ]);
        const androidVideo = nativeFrameReport(nativeSamples, cutAt, restartAt, Date.now());
        const observed = receiverReport(recordings, clocks, cutAt, restartAt, endAt, afterClocks);
        const waveforms = waveformCompleteness(observed.paths, androidOutput.paths);
        const endpoint = androidOutput.virtualSpeaker ?? androidOutput;
        const endpointWaveforms = waveformCompleteness(observed.paths, endpoint.paths);
        const endpointPassed = endpoint.transport.passed && endpointWaveforms.passed;
        log(stage + '/receiver-media', { ...observed, androidInput: process.env.CALL_ANDROID_INPUT,
            androidOutput, androidVideo, waveforms, virtualSpeakerPassed: endpointPassed });
        const stages = reconnectStages({ affected: 'desktop', reference: 'desktop-listener-ready-observed',
            faultAt: cutAt, restoredAt: restartAt, endAt, beforeClocks: clocks, afterClocks, recovery,
            receivers: observed, speaker: endpoint, confirmedAt: timing.confirmedAt, deadline: timing.deadline });
        log(stage + '/reconnect-stages', stages);
        if (!stages.allSoundCoverage.complete) process.exitCode = 2;
        if (androidAudioObserver) log(stage + '/android-audio-input', await androidAudioObserver.report(cutAt, restartAt, endAt));
        if (!endpointPassed || !androidOutput.transport.passed || !waveforms.passed) process.exitCode = 2;
    } else {
        await reportRecovery(stage, timing, clocks, cutAt, restartRequestedAt);
    }
    await inspectPeers(recovered ? 'recovered' : 'timeout');
    if (hardExpiry) {
        const routes = await selectedDesktopRoutes();
        const reissued = credentialRequests.filter(r => r.index === 1 && r.status === 200 && r.receivedAt >= restartRequestedAt);
        const desktopAccessResponses = accessResponses.filter(row => row.index === 1).map(row => row.receivedAt);
        const laterAccess = desktopAccessResponses.find(time => time >= restartRequestedAt);
        const sockets = sessions();
        const evidence = {
            previousRouteCount: originals.length, affectedRoutes: routes.length,
            beforeEarliestMs: Math.min(...expires) - cutAt, afterLatestMs: restartRequestedAt - Math.max(...expires),
            accessWhileDown: desktopAccessResponses.filter(time => time > cutAt && time < restartRequestedAt).length,
            mintsWhileDown: credentialRequests.filter(r => r.index === 1 && r.status === 200 && r.receivedAt > cutAt && r.receivedAt < restartRequestedAt).length,
            firstAccessAfterStartRequestMs: laterAccess === undefined ? null : laterAccess - restartRequestedAt,
            firstCredentialAfterStartRequestMs: reissued.length ? reissued[0].receivedAt - restartRequestedAt : null,
            replacementConnections: routes.filter(peer => !originals.some(old => old.local === peer.local)).length,
            // The node's 300 s maximum TTL bounds even unused credentials held before the cut.
            newSelectedCredentials: routes.filter(peer => peer.relayExpiresAt * 1000 >
                Math.max(...expires, Math.ceil(cutAt / 1000) * 1000 + 300000)).length,
            observedNewMints: routes.filter(peer => reissued.some(r => r.expiresAt === peer.relayExpiresAt)).length, sockets,
        };
        const passed = recovered && evidence.beforeEarliestMs >= 65000 && evidence.afterLatestMs > 0 &&
            !evidence.accessWhileDown && !evidence.mintsWhileDown && laterAccess !== undefined &&
            evidence.replacementConnections === wanted && evidence.newSelectedCredentials === wanted && sockets > 0;
        log(stage + '/expired-credentials', { ...evidence, result: passed ? 'pass' : 'shortfall' });
        if (!passed) process.exitCode = 2;
    }
    await checkRecoveryClients(stage, restartAt);
    await reportNativeRepair(stage, cutAt, restartAt);
    if (!recovered) process.exitCode = 2;
}

async function reportNativeRepair(stage, faultAt, restoredAt) {
    if (nativeRepair) log(stage + '/android-repair', await nativeRepair.report(faultAt, restoredAt));
}

async function logInputRoute(stage) {
    if (process.env.CALL_ANDROID_INPUT === 'framework') {
        try {
            const capture = JSON.parse(await android('framework-input-status'));
            log(stage + '/android-input', capture);
            if (!capture.passed) process.exitCode = 2;
        } catch {
            log(stage + '/android-input', { passed: false, reason: 'Android recording configuration unavailable' });
            process.exitCode = 2;
        }
    }
}

async function checkRecoveryClients(stage, restoredAt) {
    await logInputRoute(stage);
    try {
        await android('receive', String(restoredAt));
        log(stage + '/android-receive', { result: 'pass' });
    } catch {
        log(stage + '/android-receive', { result: 'shortfall' });
        process.exitCode = 2;
    }
    const desktop = chatProbe('desktop');
    const keeper = chatProbe('keeper');
    const phone = chatProbe('android');
    const native = android('recovery-chat', stage, String(restoredAt), desktop.messageId, keeper.messageId, phone.messageId)
        .catch(error => String(error.cause?.stdout ?? ''));
    const browserProbes = [await submitRendererChat(pages, desktop, restoredAt), await submitRendererChat(pages, keeper, restoredAt)];
    const nativeReport = nativeChatReport(await native, stage, [desktop, keeper]);
    const androidActions = nativeReport.actions.filter(action => action.messageId === undefined);
    const actions = nativeReport.actions.filter(action => action.messageId === phone.messageId)
        .map(({ messageId, ...action }) => action);
    const outbound = { ...phone, actions, recipients: await rendererReceipts(pages, phone, restoredAt,
        actions.some(action => action.action === 'submit' && action.result !== 'not-attempted')) };
    const inbound = await Promise.all(browserProbes.map(async ({ receipts, ...probe }) => {
        const observed = await receipts;
        return { ...probe, recipients: [...observed, {
            recipient: 'android', observation: 'remote-chat-hierarchy',
            result: 'unavailable', firstObservedAfterReferenceMs: null,
            ...nativeReport.receipts.get(probe.messageId),
        }] };
    }));
    const webPassed = probe => chatPassed({ ...probe, recipients: probe.recipients.slice(0, pages.length) });
    const [desktopChat, keeperChat] = inbound.map(webPassed);
    log(stage + '/chat', { result: desktopChat && keeperChat ? 'pass' : 'shortfall', desktopChat, keeperChat });
    const androidReceived = inbound.every(probe => probe.recipients.at(-1).result === 'observed');
    const androidReplied = actions.some(action => action.action === 'submit') && chatPassed(outbound);
    const replyRequired = stage === 'certificate-rotation' || stage.startsWith('handoff-');
    const returnChecked = androidActions.some(({ action, result }) =>
        action === 'return-to-call' && (result === 'pass' || result === 'no-control'));
    const androidChat = androidReceived && returnChecked && (!replyRequired || androidReplied);
    const recipients = outbound.recipients.filter(receipt => receipt.result === 'observed').length;
    log(stage + '/android-chat', { result: androidChat ? 'pass' : 'shortfall', recipients, expectedRecipients: pages.length,
        androidReceived, androidReplied });
    log(stage + '/chat-probes', { probes: [...inbound, outbound], androidActions });
    if (!desktopChat || !keeperChat || !androidChat) process.exitCode = 2;
}

async function handoffAndroid() {
    const counters = async () => JSON.parse(await android('handoff-egress'));
    async function checkEgress(stage, target, before, requireExclusive = false) {
        const after = await counters();
        const bytes = Object.fromEntries(Object.keys(after).map(key => [key, after[key] - before[key]]));
        const exclusive = bytes[target] > 0 && Object.keys(bytes).every(key => key === target || bytes[key] === 0);
        const passed = bytes[target] > 0 && Object.values(bytes).every(n => n >= 0) && (!requireExclusive || exclusive);
        log(stage + '/app-egress', { target, bytes, exclusive, requireExclusive, passed });
        if (!passed) process.exitCode = 2;
    }
    async function checkHandoffClients(stage, target, since, requireExclusive) {
        const before = await counters();
        const clocks = await recoveryClocks(pages);
        const finishOutput = await recordAndroidOutput(process.env);
        const start = Date.now();
        await Promise.all(pages.map(page => page.evaluate(startReceiverSampling)));
        await checkRecoveryClients(stage, since);
        const end = Date.now();
        const [output, recordings] = await Promise.all([
            finishOutput(start, since, end),
            Promise.all(pages.map(page => page.evaluate(() => window.qaStopReceiverSampling()))),
        ]);
        const heardAllFour = recording => recording.transport.passed &&
            Object.keys(recording.paths).length === wanted &&
            Object.values(recording.paths).every(path => path.positivePerThird.every(count => count > 0));
        const virtualSpeakerPassed = heardAllFour(output.virtualSpeaker ?? output);
        const detected = heardAllFour(output) && virtualSpeakerPassed;
        log(stage + '/android-speaker', { detected, virtualSpeakerPassed, recordingBeganAfterReferenceMs: start - since, ...output });
        const { paths, sampling } = receiverReport(recordings, clocks, start, start, end);
        const positive = Object.fromEntries(sampling.map(({ receiver }) =>
            [receiver, paths[receiver + '<-android'].audio.positiveSamples]));
        const positivePerThird = Object.fromEntries(sampling.map(({ receiver }) =>
            [receiver, paths[receiver + '<-android'].audio.positivePerThird]));
        log(stage + '/android-microphone', { input: process.env.CALL_ANDROID_INPUT, positive, positivePerThird, sampling });
        if (!detected || sampling.length !== wanted ||
            Object.values(positivePerThird).some(counts => counts.includes(0))) process.exitCode = 2;
        await checkEgress(stage, target, before, requireExclusive);
        log(stage + '/checkpoint-finished', { elapsedSinceReferenceMs: Date.now() - since });
    }
    const baseline = await counters();
    await android('receive');
    await checkEgress('before-handoff', 'WIFI', baseline);
    let firstProcess;
    async function measureChange(stage, reference, apply) {
        const clocks = await recoveryClocks(pages);
        const finishOutput = await recordAndroidOutput(process.env);
        await Promise.all(pages.map(page => page.evaluate(startReceiverSampling)));
        await delay(2000);
        const change = JSON.parse(await apply());
        firstProcess ??= change.processId;
        assert.equal(change.processId, firstProcess, 'Android must stay in the same process across network changes');
        const timing = new RecoveryTiming(change.observedAt);
        const recovered = await measure(stage, wanted, -1, 120, true, timing);
        const endAt = Date.now();
        log(stage + '/timing', { recovered, networkObservationMs: change.observedAt - change.requestedAt,
            ...(change.defaultNetworkChanged ? { defaultNetworkChangeMs: change.observedAt - change.requestedAt } : {}),
            receiverWindowsMs: recovered ? timing.confirmedAt - change.observedAt : null, ...counts() });
        const [recordings, speaker, afterClocks, recovery] = await Promise.all([
            Promise.all(pages.map(page => page.evaluate(() => window.qaStopReceiverSampling()))),
            finishOutput(change.requestedAt, change.observedAt, endAt), recoveryClocks(pages),
            reportRecovery(stage, timing, clocks, change.requestedAt, change.requestedAt),
        ]);
        const receivers = receiverReport(recordings, clocks, change.requestedAt, change.observedAt, endAt, afterClocks);
        const stages = reconnectStages({ affected: 'android', reference,
            faultAt: change.requestedAt, restoredAt: change.observedAt, endAt, beforeClocks: clocks, afterClocks,
            recovery, receivers, speaker: speaker.virtualSpeaker ?? speaker, confirmedAt: timing.confirmedAt, deadline: timing.deadline });
        log(stage + '/reconnect-stages', stages);
        if (!stages.allSoundCoverage.complete) process.exitCode = 2;
        if (speaker.consoleSpeaker) log(stage + '/console-speaker', speaker.consoleSpeaker);
        if (!recovered) process.exitCode = 2;
        return change;
    }
    for (const target of ['MOBILE', 'WIFI']) {
        const stage = 'handoff-' + target.toLowerCase();
        const change = await measureChange(stage, 'android-default-network-observed', () => android('handoff', target));
        await checkHandoffClients(stage, target, change.observedAt, target === 'MOBILE');
        await android('handoff-check', target, change.networkId, String(firstProcess));
        await reportNativeRepair(stage, change.requestedAt, change.observedAt);
        if (target === 'WIFI') {
            const wifiOnly = 'handoff-wifi-only';
            const withdrawn = await measureChange(wifiOnly, 'android-mobile-withdrawal-observed',
                () => android('handoff-withdraw-mobile', change.networkId, String(firstProcess)));
            await checkHandoffClients(wifiOnly, target, withdrawn.observedAt, true);
            await android('handoff-check', target, change.networkId, String(firstProcess));
            await reportNativeRepair(wifiOnly, withdrawn.requestedAt, withdrawn.observedAt);
        }
    }
}

async function rotateCertificate() {
    const stage = 'certificate-rotation';
    await android('receive');
    if (!(await measure('healthy-before-rotation', wanted, -1, 60, true))) {
        throw new Error('Five-client precondition unavailable before rotating certificate');
    }
    const clocks = await recoveryClocks(pages);
    const { stdout } = await run('python3', [fileURLToPath(new URL('./rotate.py', import.meta.url))], { timeout: 150000 });
    const change = JSON.parse(stdout);
    log(stage + '/operator', change);
    const timing = new RecoveryTiming(change.servingAt);
    const recovered = await measure(stage, wanted, -1, 120, true, timing);
    const allocations = counts().allocations;
    log(stage + '/timing', { recovered, recoveryMs: recovered ? timing.confirmedAt - change.servingAt : null,
        observationMs: Date.now() - change.servingAt, newAllocations: allocations });
    await reportRecovery(stage, timing, clocks, change.requestedAt, change.servingAt);
    await checkRecoveryClients(stage, change.servingAt);
    await reportNativeRepair(stage, change.requestedAt, change.servingAt);
    if (!recovered || !allocations) process.exitCode = 2;
}


async function connectBrowser(endpoint) {
    endpoint ??= process.env.CALL_BROWSER_ENDPOINT;
    endpoint ??= execFileSync('docker', ['logs', 'fsn-call-browser'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })
        .split('\n').find(line => line.startsWith('ws://'));
    assert(endpoint, 'Fixture browser server is ready');
    browser = await chromium.connect(endpoint.replace(/ws:\/\/[^:]+:/, 'ws://127.0.0.1:'));
}

async function runMixed() {
    const qualifySpeaker = process.env.CALL_ANDROID_INPUT === 'framework' &&
        (process.env.CALL_ORDINARY_ONLY === '1' || process.env.CALL_HANDOFF_ONLY === '1');
    if (qualifySpeaker) {
        const receipt = await calibrateAndroidOutput(process.env);
        log('android-speaker-calibration', receipt);
        if (!receipt.passed) throw Error('Android speaker calibration failed');
        if (!receipt.virtualSpeaker.passed) process.exitCode = 2;
    }
    if (process.env.CALL_HANDOFF_ONLY === '1') await android('handoff-radios');
    await connectBrowser();
    const keeper = await newPage(0);
    await pairKeeper(keeper);
    const invite = await createRoom(keeper);
    log('room-created', { elapsedSeconds: Math.round((Date.now() - start) / 1000) });
    for (let index = 1; index < wanted; index++) {
        const guest = await newPage(index);
        await join(guest, invite, index === 1 && desktopMode);
        log('guest-admitted', { devices: index + 1, desktop: index === 1 && desktopMode });
    }

    if (nativeMode) {
        writeFileSync(lab + '/android-invite.txt', invite, { mode: 0o600, flag: 'w' });
        log('waiting-android', {});
        const asking = android('ask');
        try {
            await Promise.all([asking, admit(keeper)]);
        } catch (error) {
            log('android-admission-failed', { keeperKnocks: await keeper.locator('.approvalCard.knock').count() });
            throw error;
        }
    }

    await chat(keeper, 'Keeper test message');
    await chat(pages.at(-1), 'Guest test reply');
    if (nativeMode) {
        await android('chat');
        for (const page of pages) await expect(page.locator('#chatLog')).toContainText('Android test reply', { timeout: 15000 });
    }
    log('chat-passed', { recipientPages: pages.length, ...counts() });

    {
        await joinCall(keeper);
        // Admit the phone into the established call before the final browser
        // enables media. Each caller still joins through its ordinary controls.
        for (let index = 1; index < wanted - 1; index++) {
            await joinCall(pages[index]);
            if (!(await measure('call', index + 1, -1, 45))) {
                throw new Error('Browser and desktop baseline unavailable');
            }
        }
        if (process.env.CALL_OBSERVE_ANDROID_AUDIO === '1') androidAudioObserver = await openAndroidAudioObserver(process.env);
        await android('call');
        await joinCall(pages.at(-1));
        if (!(await measure('healthy-five', wanted, -1, 120, true))) {
            throw new Error('Healthy five-client baseline unavailable');
        }
        await logInputRoute('healthy-five');
        if (qualifySpeaker) {
            const receipt = await preflightAndroidOutput(process.env);
            log('healthy-five/android-speaker-preflight', receipt);
            if (!receipt.passed) throw Error('Five-caller Android speaker preflight failed');
            if (!receipt.virtualSpeaker.passed) process.exitCode = 2;
        }
        try {
            nativeRepair = await openAndroidRepair(process.env);
        } catch {
            log('android-repair-unavailable');
        }
        await chat(pages[1], 'Desktop before interruption');
        const originals = new Map();
        for (const r of credentialRequests) {
            if (r.status === 200 && !originals.has(r.index)) originals.set(r.index, r.expiresAt);
        }
        if (process.env.CALL_HANDOFF_ONLY === '1') {
            await handoffAndroid();
            log('done', { result: process.exitCode ? 'shortfall' : 'pass' });
            return;
        }
        if (process.env.CALL_ROTATION_ONLY === '1') {
            await rotateCertificate();
            log('done', { result: process.exitCode ? 'shortfall' : 'pass' });
            return;
        }
        if (process.env.CALL_EXPIRY_ONLY === '1') {
            try {
                await android('receive');
                log('baseline/android-receive', { result: 'pass' });
            } catch {
                log('baseline/android-receive', { result: 'shortfall' });
                process.exitCode = 2;
            }
            if (!(await measure('healthy-before-hard-expiry', wanted, -1, 60, true))) {
                throw new Error('Five-client precondition unavailable before the hard-expiry interruption');
            }
            await recoverDesktop('expiry-cut', 0, true);
            log('done', { result: process.exitCode ? 'shortfall' : 'pass' });
            return;
        } else {
            await recoverDesktop('first-cut');
            if (process.env.CALL_ORDINARY_ONLY === '1') {
                log('done', { result: process.exitCode ? 'shortfall' : 'pass' });
                return;
            }
        }
        assert.equal(originals.size, wanted, 'All four initial credential expiries are needed for the later renewal comparison');
        const lastExpiry = Math.max(...originals.values());
        // Select a credential seen on a connected desktop TURN/TLS path.
        // An unrelated successful mint may belong to a failed probe.
        const choiceDeadline = Date.now() + 90000;
        let targetExpiry = 0;
        do {
            const peers = (await snapshot(wanted))[1];
            const expiries = peers.filter(peer => peer.route && Number.isSafeInteger(peer.relayExpiresAt))
                .map(peer => peer.relayExpiresAt * 1000)
                .filter(expiry => expiry > Date.now() + 55000);
            if (expiries.length) targetExpiry = Math.min(...expiries);
            if (!targetExpiry) await delay(1500);
        } while (!targetExpiry && Date.now() < choiceDeadline);
        assert(targetExpiry, 'A future credential was observed on the selected desktop TURN route');
        const mintObserved = credentialRequests.some(r => r.index === 1 && r.status === 200 && r.expiresAt * 1000 === targetExpiry);
        log('scheduled-expiry', { secondsUntilExpiry: Math.round((targetExpiry - Date.now()) / 1000), mintObserved });
        await delay(Math.max(0, targetExpiry - 50000 - Date.now()));
        if (!(await measure('healthy-before-boundary', wanted, -1, 43, true))) {
            throw new Error('Five-client precondition unavailable before desktop credential expiry');
        }
        await recoverDesktop('expiry-cut', targetExpiry);
        const renewed = [...originals].map(([index, first]) => {
            const last = Math.max(...credentialRequests.filter(r => r.index === index && r.status === 200).map(r => r.expiresAt));
            return { index, advanceSeconds: last - first };
        });
        log('expiry', { renewed, secondsPastOriginal: Math.floor(Date.now() / 1000) - lastExpiry });
        assert(renewed.every(r => r.advanceSeconds > 0), 'All four callers renewed credentials');
        if (!(await measure('healthy-after-expiry', wanted, -1, 120, true))) process.exitCode = 2;
        log('done', { result: process.exitCode ? 'shortfall' : 'pass' });

    }
}

async function closeClients() {
    androidAudioObserver?.close();
    nativeRepair?.close();
    // Electron may defer normal quit while a call or a tray window is open.
    // Bound shutdown so the outer fixture can always tear down the emulator
    // and Docker project, even when a renderer stops answering Playwright.
    const child = app?.process();
    const closing = [];
    if (app) closing.push(app.close());
    if (browser) closing.push(browser.close());
    await Promise.race([Promise.allSettled(closing), delay(5000)]);
    if (child && child.exitCode === null && child.signalCode === null) {
        child.kill('SIGTERM');
        await Promise.race([new Promise(resolve => child.once('exit', resolve)), delay(2000)]);
        if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
    }
}

export { credentialRequests, pairKeeper, connectBrowser, closeClients, newPage, createRoom, join, joinCall, chat, snapshot, score, counts, measure, pages };

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
    try {
        await runMixed();
    } catch (error) {
        const source = String(error.stack ?? '').match(/run\.mjs:(\d+):(\d+)/);
        const operation = /^(?:[a-zA-Z]+\.)?[a-zA-Z]+(?=:)/.exec(String(error.message ?? ''))?.[0];
        const networkError = /net::ERR_[A-Z_]+/.exec(String(error.message ?? ''))?.[0];
        log('fixture-failed', { reason: error.name, line: source ? Number(source[1]) : undefined, operation, networkError });
        process.exitCode = 1;
    } finally {
        await closeClients();
    }
    process.exit(process.exitCode ?? 0);
}
