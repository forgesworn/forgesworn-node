// Record only fixed event types from the owned emulator and signed call process.
import { execFile, spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { promisify } from 'node:util';

const run = promisify(execFile);
const hal = 'android.hardware.audio@7.1-impl.ranchu';
const recorder = 'WebRtcAudioRecordExternal';

export function parseAudioEvent(line, pid) {
    const row = /^\s*(\d{10})\.(\d{3,6})\s+(\d+)\s+\d+\s+[VDIWEF]\s+(\S+?)\s*:\s*(.*)$/.exec(line);
    if (!row) return;
    const [, seconds, fraction, caller, tag, text] = row;
    let type, micros = 0;
    if (tag === hal) {
        const silence = /TinyalsaSource.*pcm_readi was late delivering frames, inserting (\d+) us of silence/.exec(text);
        if (silence) { type = 'lateNotices'; micros = Number(silence[1]); }
        else if (text.includes('pcm_readi failed')) type = text.includes('I/O error') ? 'pcmIoErrors' : 'otherPcmErrors';
        else if (/creating a tone source|failed to create alsa source/i.test(text)) type = 'sourceFallbacks';
    } else if (caller === pid && (tag === recorder || (tag === 'org.webrtc.Logging' && text.startsWith(recorder + ':')))) {
        const message = tag === recorder ? text : text.slice(recorder.length + 1).trimStart();
        if (message === 'startRecording') type = 'recorderStarts';
        else if (message === 'stopRecording') type = 'recorderStops';
        else if (/^stopRecordingIfNeeded\b/.test(message)) type = 'recorderStopRequests';
        else if (/^stopThread\b/.test(message)) type = 'recorderThreadStops';
        else if (/\bread\b.*(?:fail|error|invalid)/i.test(message)) type = 'recorderReadErrors';
        else type = 'otherRecorderRows';
    }
    if (type) return { guestMs: Number(seconds) * 1000 + Number(fraction.slice(0, 3)), type, micros };
}

export function audioCounts(events, from, to) {
    const counts = { durationMs: Math.max(0, Math.round(to - from)), pcmIoErrors: 0, lateNotices: 0, insertedSilenceMs: 0 };
    let micros = 0;
    for (const { at, type, micros: inserted } of events) {
        if (at < from || at >= to) continue;
        counts[type] = (counts[type] ?? 0) + 1;
        micros += inserted;
    }
    counts.insertedSilenceMs = micros / 1000;
    return counts;
}

export async function openAndroidAudioObserver({ CALL_LAB, CALL_AVD, CALL_SERIAL }) {
    if (!/^fsn-mixed-[0-9a-f]{12}$/.test(CALL_AVD) || !/^emulator-\d+$/.test(CALL_SERIAL))
        throw new Error('Expected a fixture emulator');
    const bridge = CALL_LAB + '/remote-adb';
    const args = ['-s', CALL_SERIAL];
    const adb = async (...cmd) => (await run(bridge, [...args, ...cmd], { timeout: 6000 })).stdout.trim();
    const calibrate = async () => {
        if ((await adb('emu', 'avd', 'name')).split(/\r?\n/)[0] !== CALL_AVD) throw new Error('Wrong audio observer AVD');
        const start = Date.now();
        const output = await adb('shell', 'p=$(pidof dev.forgesworn.kithmoot) || exit 1; ' +
            'case "$p" in ""|*[!0-9]*) exit 1;; esac; echo "$p"; awk \'{print $22}\' /proc/"$p"/stat; ' +
            'date +%s%3N; getprop ro.hardware.audio.tinyalsa.period_size_multiplier');
        const end = Date.now();
        if (!/^\d+\s+\d+\s+\d{13}\s+[1-9]\d*$/.test(output)) throw new Error('Missing process, ring setting or guest clock');
        const [pid, ticks, guest, ring] = output.split(/\s+/);
        return { pid, ticks, guest: Number(guest), ring: Number(ring), host: (start + end) / 2, rtt: end - start };
    };
    const first = await calibrate();
    const filter = 'Tinyalsa|pcm_readi|tone source|alsa source|WebRtcAudioRecordExternal|startRecording|stopRecording|stopThread|read failed';
    const child = spawn(bridge, [...args, 'shell', `exec timeout 480 logcat -b main -T 1 -v epoch -e '${filter}' ` +
        `-s '${hal}:D' '${recorder}:V' 'org.webrtc.Logging:I'`], { stdio: ['ignore', 'pipe', 'ignore'] });
    const events = [];
    let discarded = 0, stopped = false;
    child.on('error', () => { stopped = true; });
    child.on('close', () => { stopped = true; });
    const reader = createInterface({ input: child.stdout });
    reader.on('line', line => {
        const event = parseAudioEvent(line, first.pid);
        if (!event || event.guestMs < first.guest) return;
        if (events.length < 65536) events.push(event);
        else discarded++;
    });
    return {
        async report(cutAt, restoredAt, endAt) {
            const last = await calibrate().catch(() => null);
            const same = last?.pid === first.pid && last.ticks === first.ticks && last.ring === first.ring;
            const calibrated = same && last.guest > first.guest;
            const offset = first.host - first.guest;
            const drift = calibrated ? last.host - last.guest - offset : 0;
            const mapped = events.map(event => ({ ...event, at: event.guestMs + offset +
                (calibrated ? drift * (event.guestMs - first.guest) / (last.guest - first.guest) : 0) }));
            const third = (endAt - cutAt) / 3;
            const boundaries = [cutAt, cutAt + third, cutAt + 2 * third, endAt];
            return { complete: Boolean(calibrated && !stopped && !discarded && first.host < cutAt - 10000 && last.host >= endAt),
                readerStopped: stopped, discarded, sameProcessAndRing: same, ringMultiplier: first.ring,
                observedRecorderStart: events.some(event => event.type === 'recorderStarts'),
                clockRoundTripMs: [first.rtt, last?.rtt ?? null], clockOffsetChangeMs: calibrated ? Math.round(drift) : null,
                restorationMsFromCut: restoredAt - cutAt, setup: audioCounts(mapped, first.host, cutAt - 10000),
                beforeCut10s: audioCounts(mapped, cutAt - 10000, cutAt),
                thirds: [0, 1, 2].map(i => audioCounts(mapped, boundaries[i], boundaries[i + 1])),
                afterWindow: audioCounts(mapped, endAt, Math.max(endAt, Math.min(endAt + 10000, last?.host ?? endAt))) };
        },
        close() { reader.close(); child.kill(); },
    };
}
