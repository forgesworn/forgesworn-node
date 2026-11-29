import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseRepair } from './mixed-call/android-repair.mjs';

test('recognises only the observed process, debug tag and exact event vocabulary', () => {
    const line = '1795987779.000123   182   195 D KithMootRepair: link=-909 reason=health rebuild';
    assert.deepEqual(parseRepair(line, '182'), { guestMs: 1795987779000, link: '-909', event: 'reason', value: 'health rebuild' });
    for (const other of [
        line.replace('182', '183'), line.replace('D KithMootRepair', 'I KithMootMedia'),
        line.replace('health rebuild', 'health rebuild peer=deadbeef'), line.replace('reason', 'remote'),
        line.replace('link=-909', 'link=wss://private.invalid'), line.replace('health rebuild', 'private room name'),
    ]) assert.equal(parseRepair(other, '182'), undefined);
});

test('collector retains bounded redacted events from the named AVD and detects process replacement', async () => {
    const { mkdtemp, writeFile, rm } = await import('node:fs/promises');
    const { tmpdir } = await import('node:os');
    const { join } = await import('node:path');
    const { openAndroidRepair } = await import('./mixed-call/android-repair.mjs');
    const dir = await mkdtemp(join(tmpdir(), 'fsn-repair-'));
    let trace;
    try {
        await writeFile(join(dir, 'remote-adb'), `#!/bin/sh
test "$1" = -s && test "$2" = emulator-test || exit 1
case "$3 $4" in
  "emu avd") echo fixture-test;;
  *"date +%s%N"*) echo '182 700 1795987779000000000 1000.0 100';;
  *"timeout 900 logcat"*)
    case "$4" in *"--pid=182 KithMootRepair:D '*:S'") ;; *) exit 1;; esac
    awk 'BEGIN {for(i=0;i<4098;i++) print "1795987779.100 182 9 D KithMootRepair: link=987654321 reason=health rebuild"}'
    ;;
  *) echo '183 801';;
esac
`, { mode: 0o700 });
        const fields = { CALL_LAB: dir, CALL_SERIAL: 'emulator-test', CALL_AVD: 'fixture-test' };
        await assert.rejects(openAndroidRepair({ ...fields, CALL_AVD: 'other' }), /Wrong diagnostic AVD/);
        const started = Date.now();
        trace = await openAndroidRepair(fields);
        let report;
        for (let i = 0; i < 20; i++) {
            report = await trace.report(started, started + 1000);
            if (report.readerStopped) break;
        }
        assert.equal(report.readerStopped, true);
        assert.equal(report.clockResolutionMs, 1);
        assert.equal(report.discarded, 2);
        assert.equal(report.events.length, 4096);
        assert.equal(report.processUnchanged, false);
        assert.equal(report.events[0].nativeLink, 1);
        assert.equal(report.events[0].value, 'health rebuild');
        assert(report.events[0].ms < 0);
        assert(!JSON.stringify(report).includes('987654321'));
    } finally {
        trace?.close();
        await rm(dir, { recursive: true, force: true });
    }
});
