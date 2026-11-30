// EmulatorController.streamAudio returns the host timestamp after its PCM read.
// Coverage uses the union of actual packet intervals, including overlaps/gaps.
import { execFile, spawn } from 'node:child_process';
import { lstat, readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { basename, dirname, isAbsolute, join } from 'node:path';
import { createInterface } from 'node:readline';
import { promisify } from 'node:util';
import { toneWindows, speakerCoverage, reportTones } from './android-output.mjs';

const exec = promisify(execFile);
const rate = 8000;

export function analysePackets(packets, requested, stopped, cut, restored, end, clean) {
    const intervals = [];
    const hits = [[], [], [], []];
    let lastEnd = 0, maxGapMs = 0, maxOverlapMs = 0, totalSamples = 0;
    let analysedWindows = 0, rejectedWindows = 0;
    let fill = 0, first, maxInteriorGap = 0;
    const window = Buffer.alloc(1600);
    for (const { at, pcm } of packets) {
        const samples = pcm.length / 2;
        const from = at - samples * 1000 / rate;
        const gap = lastEnd ? from - lastEnd : 0;
        if (lastEnd && at < lastEnd) clean = false;
        maxGapMs = Math.max(maxGapMs, gap);
        maxOverlapMs = Math.max(maxOverlapMs, -gap);
        intervals.push([from - requested, at - requested]);
        lastEnd = at;
        totalSamples += samples;
        if (fill) maxInteriorGap = Math.max(maxInteriorGap, Math.abs(gap));
        let consumed = 0;
        while (consumed < samples) {
            if (!fill) first = from + consumed * 1000 / rate;
            const take = Math.min(800 - fill, samples - consumed);
            pcm.copy(window, fill * 2, consumed * 2, (consumed + take) * 2);
            consumed += take;
            fill += take;
            if (fill !== 800) continue;
            const finish = from + consumed * 1000 / rate;
            // A tone window consists of precisely 800 real samples. Exclude
            // windows with a large internal timing discontinuity. Coverage
            // below independently counts every gap, including smaller ones.
            if (Math.abs(finish - first - 100) <= 10 && maxInteriorGap <= 10) {
                if (finish >= cut && finish <= end) analysedWindows++;
                toneWindows(window).forEach((found, i) => { if (found.length) hits[i].push(finish); });
            } else rejectedWindows++;
            fill = 0;
            maxInteriorGap = 0;
        }
    }
    intervals.sort((a, b) => a[0] - b[0]);
    const transport = speakerCoverage(intervals, cut - requested, end - requested, stopped - requested, stopped - requested);
    transport.passed &&= clean && totalSamples > 0;
    // The upstream output ring can hold 500 ms of samples. A stalled reader
    // may also timestamp previously generated PCM when it resumes. Retain
    // raw first observations and guard cross-boundary timing separately.
    const readEndTimingMarginMs = Math.ceil(500 + 30 + 10 + maxGapMs);
    return { source: 'emulator-grpc-stream-audio', transport,
        paths: reportTones(hits, analysedWindows, cut, restored, end, readEndTimingMarginMs), periodMs: 100, readEndTimingMarginMs,
        packets: packets.length, totalSamples, maxGapMs, maxOverlapMs, rejectedWindows, clean,
        durationMs: totalSamples * 1000 / rate, audioEndMinusStopMs: lastEnd ? Math.round(lastEnd - stopped) : null };
}

export function ownedDiscoveryPath(path, pid) {
    return isAbsolute(path) && /^\d+$/.test(pid) && ['pid_' + pid + '.ini', 'pid_' + pid + '_info.ini'].includes(basename(path)) &&
        basename(dirname(path)) === 'running' && basename(dirname(dirname(path))) === 'avd';
}

// One waiter at a time: before the action, then at the fixed observation end.
export function packetBoundary() {
    let latest = -Infinity, closed = false, notify;
    return {
        observe(at) { latest = at; notify?.(); },
        close() { closed = true; notify?.(); },
        wait(at, limitMs) {
            if (closed || latest >= at) return Promise.resolve(latest >= at);
            return new Promise(resolve => {
                const finish = () => { clearTimeout(timer); notify = undefined; resolve(latest >= at); };
                const timer = setTimeout(finish, limitMs);
                notify = () => { if (closed || latest >= at) finish(); };
            });
        },
    };
}

export async function recordGrpcSpeaker(env, calibration = false) {
    const name = env.CALL_AVD;
    if (env.CALL_LOCAL_EMULATOR !== '1' || !/^fsn-mixed-[a-f0-9]{12}$/.test(name) ||
        !/^emulator-\d+$/.test(env.CALL_SERIAL)) throw Error('Expected the owned local AVD');
    const guest = await exec(env.CALL_LAB + '/remote-adb', ['-s', env.CALL_SERIAL, 'emu', 'avd', 'name'], {timeout: 5000});
    if (guest.stdout.split(/\r?\n/)[0] !== name) throw Error('Wrong streamAudio AVD');
    const pid = (await readFile('/tmp/' + name + '/emulator.pid', 'utf8')).trim();
    if (!/^\d+$/.test(pid)) throw Error('Invalid streamAudio AVD process');
    const command = (await exec('ps', ['-ww', '-p', pid, '-o', 'command='])).stdout.trim().split(/\s+/);
    if (command[command.indexOf('-avd') + 1] !== name ||
        command[command.indexOf('-port') + 1] !== env.CALL_SERIAL.slice(9)) throw Error('Wrong streamAudio AVD process');
    const bridge = env.CALL_LAB + '/remote-adb';
    const response = await exec(bridge, ['-s', env.CALL_SERIAL, 'emu', 'avd', 'discoverypath'], {timeout: 5000}).catch(() => null);
    const advertised = response?.stdout.trim().split(/\r?\n/)[0];
    const directory = join(homedir(), 'Library/Caches/TemporaryItems/avd/running');
    const candidates = advertised && isAbsolute(advertised) ? [advertised] :
        ['pid_' + pid + '.ini', 'pid_' + pid + '_info.ini'].map(file => join(directory, file));
    let discovery;
    for (const path of candidates) {
        if (!ownedDiscoveryPath(path, pid)) throw Error('Unexpected owned AVD discovery path');
        const info = await lstat(path).catch(error => { if (error.code !== 'ENOENT') throw error; });
        if (!info) continue;
        if (!info.isFile() || info.uid !== process.getuid()) throw Error('Unexpected AVD discovery file owner or type');
        discovery = await readFile(path, 'utf8');
        break;
    }
    if (!discovery) throw Error('Owned AVD discovery file unavailable');
    const port = /^grpc\.port=(\d+)\s*$/m.exec(discovery)?.[1];
    const token = /^grpc\.token=(\S+)[ \t]*$/m.exec(discovery)?.[1];
    if (!port || !token || Number(port) > 65535 || Number(port) < 1) throw Error('AVD authenticated gRPC discovery unavailable');
    const sockets = (await exec('lsof', ['-nP', '-a', '-p', pid, '-iTCP:' + port, '-sTCP:LISTEN', '-Fn'])).stdout
        .split('\n').filter(line => line.startsWith('n'));
    if (!sockets.length || sockets.some(line => !['n127.0.0.1:' + port, 'n[::1]:' + port].includes(line))) {
        throw Error('Expected localhost gRPC listener');
    }
    const address = sockets.includes('n127.0.0.1:' + port) ? '127.0.0.1:' + port : '[::1]:' + port;
    const sdk = env.ANDROID_HOME || join(homedir(), 'Library/Android/sdk');
    const requested = Date.now();
    const child = spawn('grpcurl', ['-plaintext', '-connect-timeout', '4', '-max-time', '180', '-expand-headers',
        '-rpc-header', 'authorization: Bearer ${FSN_AVD_AUDIO_TOKEN}', '-import-path', join(sdk, 'emulator/lib'),
        '-proto', 'emulator_controller.proto', '-d', '{"samplingRate":8000,"channels":"Mono","format":"AUD_FMT_S16"}',
        address, 'android.emulation.control.EmulatorController/streamAudio'],
        { env: {...env, FSN_AVD_AUDIO_TOKEN: token}, stdio: ['ignore', 'pipe', 'pipe'] });
    const packets = [];
    const boundary = packetBoundary();
    let clean = true, stopping = false, text = '', failure = null;
    child.stderr.on('data', data => {
        const code = /\b(Unauthenticated|PermissionDenied|Unavailable|Unimplemented|InvalidArgument|DeadlineExceeded)\b/i.exec(data.toString());
        if (code) failure = code[1];
    });
    const done = new Promise(resolve => {
        child.once('error', () => { clean = false; failure = 'process-start'; boundary.close(); resolve(); });
        child.once('close', () => { if (!stopping) clean = false; boundary.close(); resolve(); });
    });
    const lines = createInterface({input: child.stdout});
    lines.on('line', line => {
        if (!clean) return;
        text += line;
        try {
            if (text.length > 12000 || packets.length >= 18000) throw Error();
            if (line.trimEnd() !== '}') return;
            const row = JSON.parse(text);
            text = '';
            const at = Number(row.timestamp) / 1000;
            const pcm = Buffer.from(row.audio, 'base64');
            if (Number(row.format.samplingRate) !== rate || (row.format.channels ?? 'Mono') !== 'Mono' ||
                row.format.format !== 'AUD_FMT_S16' || !Number.isSafeInteger(Number(row.timestamp)) ||
                at < requested - 100 || at > Date.now() + 100 || !pcm.length || pcm.length > 480 || pcm.length % 2) throw Error();
            packets.push({at, pcm});
            boundary.observe(at);
        } catch { clean = false; failure = 'invalid-packet'; child.kill(); }
    });
    // Calibration itself starts AudioTrack: an idle output need not send PCM.
    const firstPacketReady = calibration ? null : await boundary.wait(requested - 100, 500);
    return async (cut, restored, end) => {
        // A packet timestamp follows its 20–30 ms read. Let an in-flight
        // packet cross the fixed window end; actual gaps remain uncovered.
        if (end > cut) await boundary.wait(end, 60);
        const stopped = Date.now();
        stopping = true;
        child.kill();
        const timeout = setTimeout(() => child.kill('SIGKILL'), 2000);
        try { await done; } finally { clearTimeout(timeout); lines.close(); }
        const result = analysePackets(packets, requested, stopped, cut, restored, end, clean);
        return { ...result, firstPacketReady, stoppedAfterWindowMs: stopped - end, failure: failure ?? (clean && packets.length ? null : 'stream-unavailable') };
    };
}
