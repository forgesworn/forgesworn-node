// Reduce the disposable emulator's virtual speaker mix to positive tone
// observations. Synthetic caller i transmits a triangle wave at 350+40*i Hz.
import { boundedFirstSound, observationsByThird } from './recovery-timing.mjs';
import { execFile, spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { randomUUID } from 'node:crypto';
import { promisify } from 'node:util';
import { copyFile, rm, writeFile } from 'node:fs/promises';

const exec = promisify(execFile);
const periodMs = 100;
const samples = 800;
const sampleRate = 8000;
const callers = ['keeper', 'desktop', 'guest-2', 'guest-3'];
const frequencies = [330, 350, 370, 390, 410, 430, 450, 470, 490];
const hann = Array.from({ length: samples }, (_, i) => 0.5 - 0.5 * Math.cos(2 * Math.PI * i / samples));
const coefficients = frequencies.map(f => 2 * Math.cos(2 * Math.PI * f / sampleRate));

export function toneWindows(pcm) {
    const detected = callers.map(() => []);
    for (let byte = 0; byte + samples * 2 <= pcm.length; byte += samples * 2) {
        const power = coefficients.map(coefficient => {
            let prev = 0, older = 0;
            for (let i = 0; i < samples; i++) {
                const value = pcm.readInt16LE(byte + 2 * i) / 32768 * hann[i] + coefficient * prev - older;
                older = prev;
                prev = value;
            }
            return (prev ** 2 + older ** 2 - coefficient * prev * older) * 8 / samples ** 2;
        });
        callers.forEach((_, i) => {
            const j = 2 * i + 1;
            if (power[j] >= 1e-5 && power[j] > 4 * Math.max(power[j - 1], power[j + 1])) {
                detected[i].push((byte / (2 * samples) + 1) * periodMs);
            }
        });
    }
    return detected;
}

// Each interval is the actual sample count of a decoded audio frame at its
// presentation timestamp. Video container duration and resampler padding are
// deliberately excluded. WAV ranges already have a fixed rate and no PTS.
export function speakerCoverage(intervals, windowStart, windowEnd, minCaptureWallMs, maxCaptureWallMs) {
    const merged = [];
    let decodedMs = 0;
    for (const [start, end] of intervals) {
        if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) throw Error('Invalid audio frame timing');
        decodedMs += end - start;
        const last = merged.at(-1);
        if (last && start < last[0]) throw Error('Audio presentation time moved backwards');
        if (last && start <= last[1]) last[1] = Math.max(last[1], end);
        else merged.push([start, end]);
    }
    const windowMs = windowEnd - windowStart;
    const coveredByThirdMs = [0, 1, 2].map(i => {
        const from = windowStart + i * windowMs / 3;
        const to = windowStart + (i + 1) * windowMs / 3;
        return merged.reduce((covered, [s, e]) => covered + Math.max(0, Math.min(to, e) - Math.max(from, s)), 0);
    });
    const coveredMs = coveredByThirdMs.reduce((sum, x) => sum + x, 0);
    const missingIntervalsUs = [];
    const offsetUs = point => Math.round((point - windowStart) * 1000);
    let cursor = windowStart;
    for (const [start, end] of merged) {
        if (end <= cursor) continue;
        if (start >= windowEnd) break;
        if (offsetUs(start) > offsetUs(cursor)) missingIntervalsUs.push([offsetUs(cursor), offsetUs(start)]);
        cursor = Math.max(cursor, end);
    }
    if (offsetUs(windowEnd) > offsetUs(cursor)) missingIntervalsUs.push([offsetUs(cursor), offsetUs(windowEnd)]);
    // Allow timestamp jitter and one FFT window at the capture command
    // boundary. Require real frame coverage throughout the actual trial.
    const passed = minCaptureWallMs > 0 && windowMs > 0 &&
        decodedMs + periodMs >= minCaptureWallMs * 0.95 && decodedMs <= maxCaptureWallMs * 1.05 + periodMs &&
        coveredByThirdMs.every(ms => ms >= 0.95 * windowMs / 3);
    return { passed, minCaptureWallMs, maxCaptureWallMs, requestedWindowMs: Math.round(windowMs),
        missingIntervalsUs, decodedSampleMs: Math.round(decodedMs), firstFrameMs: intervals[0]?.[0] ?? null,
        lastFrameEndMs: intervals.at(-1)?.[1] ?? null, coveredByThirdMs: coveredByThirdMs.map(Math.round),
        windowCoveragePercent: windowMs > 0 ? Math.round(10000 * coveredMs / windowMs) / 100 : 0 };
}

async function audioFrameIntervals(file) {
    const { stdout } = await exec('ffprobe', ['-v', 'error', '-select_streams', 'a:0', '-show_frames', '-show_streams',
        '-show_entries', 'stream=sample_rate:frame=pts_time,nb_samples', '-of', 'json', file],
        { timeout: 25000, maxBuffer: 5_000_000 });
    const { streams, frames } = JSON.parse(stdout);
    if (!streams?.length) return [];
    const rate = Number(streams[0].sample_rate);
    if (!(rate > 0)) throw Error('Invalid Android speaker sample rate');
    return (frames ?? []).map(frame => {
        const start = Number(frame.pts_time) * 1000;
        return [start, start + Number(frame.nb_samples) * 1000 / rate];
    });
}

export function speakerSource(input, waveBytes) {
    if (input === 'framework' && waveBytes < 0) return 'emulator-screenrecord';
    if (input === 'wav' && waveBytes >= 44) return 'virtual-speaker-wav';
    throw Error(`Unexpected Android speaker capture for ${input} input (output.wav bytes: ${waveBytes})`);
}

async function recordVirtualSpeaker(env) {
    const { CALL_LAB: lab, CALL_AVD: name, CALL_SERIAL: serial, CALL_M4_HOST: host } = env;
    if (!/^fsn-mixed-[0-9a-f]{12}$/.test(name)) throw Error('Invalid disposable emulator name');
    const remote = '/tmp/' + name + '/receiver-output-' + randomUUID() + '.webm';
    const consoleCommand = async (...args) => {
        const { stdout } = await exec(lab + '/remote-adb', ['-s', serial, 'emu', ...args], { timeout: 10000 });
        if (!stdout.trim().endsWith('OK')) throw Error('Emulator recorder command failed');
    };
    const wave = '/tmp/' + name + '/output.wav';
    const local = env.CALL_LOCAL_EMULATOR === '1';
    const onEmulatorHost = (command, args, options = {}) => {
        const settings = { timeout: 20000, ...options };
        if (local) return exec('python3', ['-c', command, wave, ...args.map(String)], settings);
        return exec('ssh', ['-o', 'BatchMode=yes', '-S', lab + '/ssh', host,
            "python3 -c '" + command + "' " + [wave, ...args].join(' ')], settings);
    };
    const waveSize = async () => Number((await onEmulatorHost(
        'import os,sys;p=sys.argv[1];print(os.stat(p).st_size if os.path.isfile(p) else -1)', [])).stdout.trim());
    // QEMU redirects output away from screen recording when its WAV driver is
    // active. Read only the interval of the already running virtual speaker.
    const waveRequested = Date.now();
    const offset = await waveSize();
    const source = speakerSource(env.CALL_ANDROID_INPUT, offset);
    const startRequested = offset < 0 ? Date.now() : waveRequested;
    if (offset < 0) {
        try {
            await consoleCommand('screenrecord', 'start', '--size', '120x80', '--fps', '1', '--time-limit', '180', remote);
        } catch (error) {
            // The command may have started the recorder before losing its acknowledgement.
            await consoleCommand('screenrecord', 'stop').catch(() => {});
            throw error;
        }
    }
    const started = Date.now();
    return async function finish(cutAt, restoredAt, endAt) {
        const stopRequested = Date.now();
        let end;
        if (offset >= 0) {
            end = await waveSize();
            if (offset < 44 || end <= offset || end - offset > 35_000_000) throw Error('Unexpected virtual speaker WAV interval');
        } else {
            await consoleCommand('screenrecord', 'stop');
        }
        const stopped = Date.now();
        const file = lab + '/receiver-output.webm';
        try {
            const format = [];
            if (offset >= 0) {
                const { stdout } = await onEmulatorHost('import sys;f=open(sys.argv[1],"rb");f.seek(int(sys.argv[2]));sys.stdout.buffer.write(f.read(int(sys.argv[3])))',
                    [offset, end - offset], { encoding: 'buffer', maxBuffer: 35_000_000 });
                if (stdout.length !== end - offset) throw Error('Incomplete emulator WAV interval');
                await writeFile(file, stdout, { mode: 0o600 });
                format.push('-f', 's16le', '-ar', '44100', '-ac', '2');
            } else if (local) {
                await copyFile(remote, file);
            } else {
                await exec('scp', ['-q', '-B', '-o', 'ControlPath=' + lab + '/ssh', host + ':' + remote, file], { timeout: 25000 });
            }
            const intervals = offset >= 0 ? [[0, (end - offset) * 1000 / (44100 * 4)]] : await audioFrameIntervals(file);
            const { stdout } = intervals.length ? await exec('ffmpeg', ['-nostdin', '-v', 'error', ...format, '-i', file, '-map', '0:a:0',
                '-af', 'aresample=8000:async=1:first_pts=0', '-ac', '1', '-f', 's16le', 'pipe:1'],
                { timeout: 25000, encoding: 'buffer', maxBuffer: 5_000_000 }) : { stdout: Buffer.alloc(0) };
            const durationMs = stdout.length / (2 * sampleRate) * 1000;
            const origin = (startRequested + started) / 2;
            const expectedEnd = origin + durationMs;
            const transport = speakerCoverage(intervals, cutAt - origin, endAt - origin,
                stopRequested - started, stopped - startRequested);
            const endSkew = expectedEnd - (stopRequested + stopped) / 2;
            const uncertainty = Math.ceil(Math.max((started - startRequested) / 2,
                Math.abs(endSkew) + (stopped - stopRequested) / 2) + 1);
            const count = Math.max(0, Math.floor((Math.min(endAt, expectedEnd) - origin) / periodMs)
                - Math.max(0, Math.ceil((cutAt - origin) / periodMs)) + 1);
            const paths = reportTones(toneWindows(stdout).map(times => times.map(t => t + origin)), count, cutAt, restoredAt, endAt, uncertainty);
            return { paths, source, transport, periodMs, durationMs, startRoundTripMs: started - startRequested,
                stopRoundTripMs: stopped - stopRequested, audioEndMinusStopMs: Math.round(endSkew) };
        } finally {
            await rm(file, { force: true });
        }
    };
}

export function reportTones(detections, analysedWindows, cutAt, restoredAt, endAt, clockUncertaintyMs) {
    const paths = {};
    detections.forEach((times, i) => {
        const hits = times.filter(t => t <= endAt).sort((a, b) => a - b);
        const baseline = hits.filter(t => t < cutAt).at(-1);
        const previous = hits.filter(t => t < restoredAt).at(-1);
        const first = hits.find(t => t >= restoredAt);
        const bracket = [baseline, ...hits.filter(t => t >= cutAt), endAt].filter(Number.isFinite);
        paths['android<-' + callers[i]] = {
            positivePerThird: observationsByThird(hits, cutAt, endAt),
            clockUncertaintyMs, boundedFirstSoundMs: boundedFirstSound(hits, cutAt, restoredAt, clockUncertaintyMs, periodMs),
            analysedWindows,
            detectedWindows: hits.filter(t => t >= cutAt).length,
            beforeCutMs: baseline === undefined ? null : Math.round(baseline - cutAt),
            firstAfterReturnMs: first === undefined ? null : Math.round(first - restoredAt),
            gapAcrossReturnMs: first === undefined || previous === undefined ? null : Math.round(first - previous),
            longestObservationGapMs: baseline === undefined ? null : Math.round(bracket.reduce((max, t, j) =>
                j ? Math.max(max, t - bracket[j - 1]) : max, 0)),
        };
    });
    return paths;
}

function androidBridge(env) {
    if (!/^fsn-mixed-[0-9a-f]{12}$/.test(env.CALL_AVD) || !/^emulator-\d+$/.test(env.CALL_SERIAL))
        throw Error('Expected a disposable Android audio fixture');
    const file = env.CALL_LAB + '/remote-adb';
    const args = ['-s', env.CALL_SERIAL];
    const command = async (...cmd) => (await exec(file, [...args, ...cmd], { timeout: 20000 })).stdout.trim();
    const helper = ['shell', 'su', '2000', 'env', 'CLASSPATH=/data/local/tmp/fsn-qa/voice-input.jar', 'app_process', '/', 'VoiceInput'];
    return { file, args, command, helper };
}

async function guestClock(command) {
    const before = Date.now();
    const guest = Number(await command('shell', 'date', '+%s%3N'));
    const after = Date.now();
    if (!Number.isSafeInteger(guest) || guest < 1e12) throw Error('Missing guest playback clock');
    return { offset: (before + after) / 2 - guest, roundTripMs: after - before };
}

async function recordPlayback(env, calibration) {
    const { file, args, command, helper } = androidBridge(env);
    if ((await command('emu', 'avd', 'name')).split(/\r?\n/)[0] !== env.CALL_AVD) throw Error('Wrong playback capture AVD');
    const firstClock = await guestClock(command);
    const stopFile = '/data/local/tmp/fsn-qa/stop-playback-' + randomUUID();
    const process = spawn(file, [...args, ...helper, calibration ? 'calibrate' : 'playback',
        calibration ? 'com.android.shell' : 'dev.forgesworn.kithmoot', stopFile], { stdio: ['ignore', 'pipe', 'pipe'] });
    const ready = Promise.withResolvers();
    const frames = [];
    const detections = callers.map(() => []);
    let readyGuest, targetUid, done = false, malformed = false, errors = '';
    process.stderr.on('data', data => { errors = (errors + data).slice(-1500); });
    const lines = createInterface({ input: process.stdout });
    lines.on('line', line => {
        const receipt = /^READY (\d{13}) (\d+)$/.exec(line);
        if (receipt && readyGuest === undefined) {
            readyGuest = Number(receipt[1]);
            targetUid = Number(receipt[2]);
            ready.resolve();
        } else if (line.startsWith('PCM ')) {
            const block = /^PCM (\d{13}) ([A-Za-z0-9+/=]+)$/.exec(line);
            const pcm = block && Buffer.from(block[2], 'base64');
            if (!pcm || pcm.length !== 6400 || frames.length >= 460) { malformed = true; return; }
            const end = Number(block[1]);
            const start = end - pcm.length / (2 * sampleRate) * 1000;
            frames.push([start, end]);
            toneWindows(pcm).forEach((times, i) => { for (const at of times) detections[i].push(start + at); });
        } else if (line === 'DONE') done = true;
        else if (line.trim()) errors = (errors + line.slice(0, 300)).slice(-1500);
    });
    // Resolve exit to a status, including failure before READY, so no background rejection escapes.
    const exit = new Promise(resolve => {
        process.once('error', error => { errors = error.message; ready.reject(error); resolve(false); });
        process.once('close', code => {
            if (readyGuest === undefined) ready.reject(Error('Playback capture did not register: ' + errors));
            resolve(code === 0 && done);
        });
    });
    const timer = setTimeout(() => ready.reject(Error('Playback registration timed out')), 10000);
    try { await ready.promise; }
    catch (error) {
        await command('shell', 'touch', stopFile).catch(() => {});
        process.kill();
        throw error;
    } finally { clearTimeout(timer); }
    return async (cut, restored, end) => {
        const stopRequested = Date.now();
        await command('shell', 'touch', stopFile);
        const timeout = setTimeout(() => process.kill(), 6000);
        let finished;
        try { finished = await exit; } finally { clearTimeout(timeout); }
        const stopped = Date.now();
        const lastClock = await guestClock(command);
        const offset = firstClock.offset;
        const origin = readyGuest + offset;
        // A 400 ms read delivered late leaves a hole. Back-to-back reads overlap
        // in wall time and contribute their union only. Never stretch the PCM.
        const intervals = frames.map(([s, e]) => [s - readyGuest, e - readyGuest]);
        const transport = speakerCoverage(intervals, cut - origin, end - origin, stopRequested - origin, stopped - origin);
        const clockOffsetChangeMs = Math.round(lastClock.offset - offset);
        const clockConsistent = Math.abs(clockOffsetChangeMs) <= (firstClock.roundTripMs + lastClock.roundTripMs) / 2 + 10;
        transport.passed &&= finished && !malformed && clockConsistent;
        const mapped = detections.map(times => times.map(t => t + offset));
        const analysedWindows = frames.reduce((total, [s]) => total + [100, 200, 300, 400]
            .filter(ms => s + ms + offset >= cut && s + ms + offset <= end).length, 0);
        const uncertainty = Math.ceil(Math.max(firstClock.roundTripMs / 2,
            Math.abs(clockOffsetChangeMs) + lastClock.roundTripMs / 2) + 1);
        return { paths: reportTones(mapped, analysedWindows, cut, restored, end, uncertainty), source: 'android-framework-playback-loopback',
            transport, periodMs, durationMs: transport.decodedSampleMs, startRoundTripMs: firstClock.roundTripMs,
            stopRoundTripMs: stopped - stopRequested, targetUid, finished, recorderError: !finished || malformed,
            clockOffsetChangeMs, clockConsistent, clockRoundTripMs: [firstClock.roundTripMs, lastClock.roundTripMs],
            audioEndMinusStopMs: frames.length ? Math.round(frames.at(-1)[1] + offset - (stopRequested + stopped) / 2) : null };
    };
}

export async function recordAndroidOutput(env, calibration = false) {
    if (env.CALL_ANDROID_INPUT !== 'framework') return recordVirtualSpeaker(env);
    const startRaw = env.CALL_GRPC_SPEAKER === '1' ? async () => {
        const { recordGrpcSpeaker } = await import('./grpc-speaker.mjs');
        return recordGrpcSpeaker(env, calibration);
    } : undefined;
    const startConsole = env.CALL_SKIP_CONSOLE_DIAGNOSTIC === '1' ? undefined : () => recordVirtualSpeaker(env);
    return recordFrameworkOutput(() => recordPlayback(env, calibration), startConsole, startRaw);
}

export async function recordFrameworkOutput(startMix, startConsole, startRaw) {
    if (!startConsole && !startRaw) throw Error('The console recorder can only be omitted in gRPC mode');
    const finishMix = await startMix();
    let finishConsole;
    let finishRaw;
    try {
        if (startRaw) {
            finishConsole = await startConsole?.().catch(() => undefined);
            finishRaw = await startRaw();
        } else {
            finishConsole = await startConsole();
        }
    } catch (error) {
        const now = Date.now();
        await Promise.allSettled([finishMix(now, now, now), finishConsole?.(now, now, now)]);
        throw error;
    }
    return async (cut, restored, end) => {
        const consoleShortfall = failure => ({ source: 'emulator-screenrecord', failure, periodMs,
            transport: { passed: false }, paths: reportTones(callers.map(() => []), 0, cut, restored, end, null) });
        let consoleCapture = finishConsole?.(cut, restored, end);
        if (!startConsole) {
            consoleCapture = { source: 'emulator-screenrecord', status: 'skipped-by-option' };
        } else if (finishRaw) {
            consoleCapture = consoleCapture?.catch(() => consoleShortfall('finish-failed')) ?? consoleShortfall('start-failed');
        }
        const [playback, consoleSpeaker, raw] = await Promise.all([finishMix(cut, restored, end),
            consoleCapture, finishRaw?.(cut, restored, end)]);
        return { ...playback, virtualSpeaker: raw ?? consoleSpeaker, ...(raw ? {consoleSpeaker} : {}) };
    };
}

export function calibrationReceipt(output) {
    if (output.status === 'skipped-by-option') return output;
    const expectedThird = [0, 1, 2, 2];
    const measurements = callers.map((caller, i) => {
        const counts = output.paths['android<-' + caller].positivePerThird;
        return { hz: 350 + 40 * i, counts, expectedThird: expectedThird[i],
            passed: counts.every((count, j) => j === expectedThird[i] ? count >= 3 : count === 0) };
    });
    return { source: output.source, transport: output.transport, measurements,
        ...(output.packets !== undefined ? {packets: output.packets, totalSamples: output.totalSamples} : {}),
        ...(output.failure !== undefined ? {failure: output.failure} : {}),
        passed: output.transport.passed && measurements.every(tone => tone.passed) };
}

export async function calibrateAndroidOutput(env) {
    const finish = await recordAndroidOutput(env, true);
    const { command, helper } = androidBridge(env);
    const clock = await guestClock(command);
    let start;
    try {
        const stamp = await command(...helper, 'tone', 'com.android.shell');
        if (!/^\d{13}$/.test(stamp)) throw Error('Missing calibration AudioTrack start');
        start = Number(stamp) + clock.offset;
    } finally {
        if (!Number.isFinite(start)) { const now = Date.now(); await finish(now, now, now); }
    }
    const output = await finish(start, start, start + 9000);
    return { ...calibrationReceipt(output), virtualSpeaker: calibrationReceipt(output.virtualSpeaker),
        ...(output.consoleSpeaker ? {consoleSpeaker: calibrationReceipt(output.consoleSpeaker)} : {}) };
}

export async function preflightAndroidOutput(env) {
    const finish = await recordAndroidOutput(env);
    const start = Date.now();
    await delay(12000);
    const output = await finish(start, start, Date.now());
    const assess = result => {
        if (result.status === 'skipped-by-option') return result;
        const positivePerThird = Object.fromEntries(Object.entries(result.paths).map(([path, value]) => [path, value.positivePerThird]));
        return { source: result.source, transport: result.transport, positivePerThird,
            ...(result.packets !== undefined ? {packets: result.packets, totalSamples: result.totalSamples} : {}),
            ...(result.failure !== undefined ? {failure: result.failure} : {}),
            passed: result.transport.passed && Object.values(positivePerThird).every(counts => counts.every(n => n > 0)) };
    };
    return { ...assess(output), virtualSpeaker: assess(output.virtualSpeaker),
        ...(output.consoleSpeaker ? {consoleSpeaker: assess(output.consoleSpeaker)} : {}) };
}

export function nativeFrameReport(samples, cutAt, restoredAt, endAt) {
    const paths = {};
    for (const [i, name] of ['Keeper', 'Caller 1', 'Caller 2', 'Caller 3'].entries()) {
        const visible = samples.filter(row => Number.isFinite(row.frames[name]) && row.at <= endAt);
        // A replacement has a new counter. Its first nonzero reading could
        // predate the previous sample, so wait for two post-return readings.
        const first = visible.find((row, j) => j && visible[j - 1].at >= restoredAt &&
            row.frames[name] > visible[j - 1].frames[name]);
        paths['android<-' + callers[i]] = {
            baselineSamples: visible.filter(row => row.at < cutAt).length, visibleSamples: visible.length,
            firstAfterReturnMs: first ? first.at - restoredAt : null,
            longestReadingGapMs: visible.length < 2 ? null : Math.max(...visible.slice(1).map((row, j) => row.at - visible[j].at)),
        };
    }
    return paths;
}
