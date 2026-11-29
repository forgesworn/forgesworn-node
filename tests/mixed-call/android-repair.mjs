// The disposable AVD's opt-in KithMootRepair tag contains local object numbers
// and fixed states only. Never persist raw logcat, app PIDs or object numbers.
import { execFile, spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { promisify } from 'node:util';

const run = promisify(execFile);
const values = {
    signalling: ['STABLE', 'HAVE_LOCAL_OFFER', 'HAVE_LOCAL_PRANSWER', 'HAVE_REMOTE_OFFER', 'HAVE_REMOTE_PRANSWER', 'CLOSED'],
    transport: ['NEW', 'CONNECTING', 'CONNECTED', 'DISCONNECTED', 'FAILED', 'CLOSED'],
    reason: ['health restart', 'health rebuild', 'legacy restart', 'legacy rebuild', 'route', 'disconnected', 'failed'],
};

export function parseRepair(line, pid) {
    const match = /^\s*(\d{10})\.(\d{3,6})\s+(\d+)\s+\d+\s+D\s+KithMootRepair\s*:\s+link=(-?\d{1,10}) (signalling|transport|reason)=([A-Za-z ]+)$/.exec(line);
    if (!match || match[3] !== pid || !values[match[5]].includes(match[6])) return;
    return { guestMs: Number(match[1]) * 1000 + Number(match[2].slice(0, 3)), link: match[4],
        event: match[5], value: match[6] };
}

export async function openAndroidRepair({ CALL_LAB, CALL_SERIAL, CALL_AVD }) {
    const bridge = CALL_LAB + '/remote-adb';
    const args = ['-s', CALL_SERIAL];
    const adb = async (...command) => (await run(bridge, [...args, ...command], { timeout: 7000 })).stdout.trim();
    // Keep the serial and process boundary explicit even if a fixture is interrupted.
    if ((await adb('emu', 'avd', 'name')).split(/\r?\n/)[0] !== CALL_AVD) throw new Error('Wrong diagnostic AVD');
    const identity = 'p=$(pidof dev.forgesworn.kithmoot) || exit 1; case "$p" in ""|*[!0-9]*) exit 1;; esac; ' +
        'printf "%s " "$p"; awk \'{print $22}\' /proc/"$p"/stat';
    const before = Date.now();
    const calibration = await adb('shell', identity +
        '; n=$(date +%s%N); case "$n" in *[!0-9]*) date +%s;; *) echo "$n";; esac; ' +
        'cut -d" " -f1 /proc/uptime; getconf CLK_TCK 2>/dev/null || true');
    const after = Date.now();
    const [pid, startTicks, nanos, uptime, tickRate] = calibration.split(/\s+/);
    if (!/^\d+$/.test(pid) || !/^\d+$/.test(startTicks) || !/^\d{10}(?:\d{9})?$/.test(nanos)) throw new Error('Android clock unavailable');
    const wall = Number(nanos.slice(0, 13).padEnd(13, '0'));
    const offset = Math.round((before + after) / 2 - wall);
    const ageAtCalibration = Number.isFinite(Number(uptime)) && Number(tickRate) > 0
        ? Math.round((Number(uptime) - Number(startTicks) / Number(tickRate)) * 1000) : null;
    // A device-side deadline also bounds the child if the SSH control socket disappears.
    const child = spawn(bridge, [...args, 'shell',
        `exec timeout 900 logcat -b main -v epoch -T 1 --pid=${pid} KithMootRepair:D '*:S'`],
        { stdio: ['ignore', 'pipe', 'ignore'] });
    const events = [];
    let discarded = 0;
    let stopped = false;
    child.once('error', () => { stopped = true; });
    child.once('close', () => { stopped = true; });
    const lines = createInterface({ input: child.stdout });
    const links = new Map();
    lines.on('line', line => {
        const row = parseRepair(line.trimEnd(), pid);
        if (!row || row.guestMs < wall) return;
        if (events.length >= 4096) { discarded++; return; }
        if (!links.has(row.link)) links.set(row.link, links.size + 1);
        events.push({ at: row.guestMs + offset, nativeLink: links.get(row.link), event: row.event, value: row.value });
    });
    return {
        async report(faultAt, restoredAt) {
            const current = await adb('shell', identity).catch(() => '');
            const processUnchanged = current.split(/\s+/).join(' ') === pid + ' ' + startTicks;
            return { processUnchanged, readerStopped: stopped, discarded, clockRoundTripMs: after - before,
                clockResolutionMs: nanos.length === 10 ? 1000 : 1,
                processAgeAtFaultMs: ageAtCalibration === null ? null : ageAtCalibration + faultAt - (wall + offset),
                events: events.filter(row => row.at >= faultAt - 2000).map(({ at, ...row }) => ({ ms: at - restoredAt, ...row })) };
        },
        close() { lines.close(); child.kill(); },
    };
}
