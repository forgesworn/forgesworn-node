// Reduce the disposable emulator's virtual speaker mix to positive tone
// observations. Synthetic caller i transmits a triangle wave at 350+40*i Hz.
import { observationsByThird } from './recovery-timing.mjs';
import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { promisify } from 'node:util';
import { rm, writeFile } from 'node:fs/promises';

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
    // Allow timestamp jitter and one FFT window at the capture command
    // boundary. Require real frame coverage throughout the actual trial.
    const passed = minCaptureWallMs > 0 && windowMs > 0 &&
        decodedMs + periodMs >= minCaptureWallMs * 0.95 && decodedMs <= maxCaptureWallMs * 1.05 + periodMs &&
        coveredByThirdMs.every(ms => ms >= 0.95 * windowMs / 3);
    return { passed, minCaptureWallMs, maxCaptureWallMs, requestedWindowMs: Math.round(windowMs),
        decodedSampleMs: Math.round(decodedMs), firstFrameMs: intervals[0]?.[0] ?? null,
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

export async function recordAndroidOutput(env) {
    const { CALL_LAB: lab, CALL_AVD: name, CALL_SERIAL: serial, CALL_M4_HOST: host } = env;
    if (!/^fsn-mixed-[0-9a-f]{12}$/.test(name)) throw Error('Invalid disposable emulator name');
    const remote = '/tmp/' + name + '/receiver-output-' + randomUUID() + '.webm';
    const consoleCommand = async (...args) => {
        const { stdout } = await exec(lab + '/remote-adb', ['-s', serial, 'emu', ...args], { timeout: 10000 });
        if (!stdout.trim().endsWith('OK')) throw Error('Emulator recorder command failed');
    };
    const wave = '/tmp/' + name + '/output.wav';
    const remotePython = async (command, args, options = {}) => exec('ssh', ['-o', 'BatchMode=yes', '-S', lab + '/ssh', host,
        'python3 -c ' + "'" + command + "' " + [wave, ...args].join(' ')], { timeout: 20000, ...options });
    const waveSize = async () => Number((await remotePython(
        'import os,sys;p=sys.argv[1];print(os.stat(p).st_size if os.path.isfile(p) else -1)', [])).stdout.trim());
    const startRequested = Date.now();
    // QEMU redirects output away from screen recording when its WAV driver is
    // active. Read only the interval of the already running virtual speaker.
    const offset = await waveSize();
    const source = speakerSource(env.CALL_ANDROID_INPUT, offset);
    if (offset < 0) await consoleCommand('screenrecord', 'start', '--size', '120x80', '--fps', '1', '--time-limit', '180', remote);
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
                const { stdout } = await remotePython('import sys;f=open(sys.argv[1],"rb");f.seek(int(sys.argv[2]));sys.stdout.buffer.write(f.read(int(sys.argv[3])))',
                    [offset, end - offset], { encoding: 'buffer', maxBuffer: 35_000_000 });
                if (stdout.length !== end - offset) throw Error('Incomplete emulator WAV interval');
                await writeFile(file, stdout, { mode: 0o600 });
                format.push('-f', 's16le', '-ar', '44100', '-ac', '2');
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
            const paths = {};
            toneWindows(stdout).forEach((times, i) => {
                const hits = times.map(t => t + origin).filter(t => t <= endAt);
                const baseline = hits.filter(t => t < cutAt).at(-1);
                const previous = hits.filter(t => t < restoredAt).at(-1);
                const first = hits.find(t => t >= restoredAt);
                const bracket = [baseline, ...hits.filter(t => t >= cutAt), endAt].filter(Number.isFinite);
                paths['android<-' + callers[i]] = {
                    positivePerThird: observationsByThird(hits, cutAt, endAt),
                    analysedWindows: Math.max(0, Math.floor((Math.min(endAt, expectedEnd) - origin) / periodMs)
                        - Math.max(0, Math.ceil((cutAt - origin) / periodMs)) + 1),
                    detectedWindows: hits.filter(t => t >= cutAt).length,
                    beforeCutMs: baseline === undefined ? null : Math.round(baseline - cutAt),
                    firstAfterReturnMs: first === undefined ? null : Math.round(first - restoredAt),
                    gapAcrossReturnMs: first === undefined || previous === undefined ? null : Math.round(first - previous),
                    longestObservationGapMs: baseline === undefined ? null : Math.round(bracket.reduce((max, t, j) =>
                        j ? Math.max(max, t - bracket[j - 1]) : max, 0)),
                };
            });
            return { paths, source, transport, periodMs, durationMs, startRoundTripMs: started - startRequested,
                stopRoundTripMs: stopped - stopRequested, audioEndMinusStopMs: Math.round(expectedEnd - (stopRequested + stopped) / 2) };
        } finally {
            await rm(file, { force: true });
        }
    };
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
