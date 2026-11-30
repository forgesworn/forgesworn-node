import assert from 'node:assert/strict';
import test from 'node:test';
import { audioCounts, parseAudioEvent } from './mixed-call/android-audio-observer.mjs';

const hal = 'android.hardware.audio@7.1-impl.ranchu';
const msg = (pid, tag, text) => `       1796006500.123456  ${pid}  456 I ${tag}: ${text}`;
const parse = (pid, tag, text) => parseAudioEvent(msg(pid, tag, text), '99');

test('only retain fixed HAL events and the signed process recorder class', () => {
    assert.deepEqual(parse('12', hal, 'TinyalsaSource::read:143 pcm_readi was late delivering frames, inserting 16000 us of silence'),
        { guestMs: 1796006500123, type: 'lateNotices', micros: 16000 });
    assert.equal(parse('12', hal, "TinyalsaSource::pcmRead:221 pcm_readi failed with 'cannot read/write stream data: I/O error' (-1)").type, 'pcmIoErrors');
    assert.equal(parse('99', 'org.webrtc.Logging', 'WebRtcAudioRecordExternal: startRecording').type, 'recorderStarts');
    assert.equal(parse('99', 'WebRtcAudioRecordExternal', 'stopRecordingIfNeeded').type, 'recorderStopRequests');
    assert.equal(parse('88', 'org.webrtc.Logging', 'WebRtcAudioRecordExternal: startRecording'), undefined);
    assert.equal(parse('99', 'org.webrtc.Logging', 'unrelated contents'), undefined);
    assert.equal(parse('99', hal, 'unrelated contents'), undefined);
});

test('sum reported silence and assign boundary events just once', () => {
    const rows = [
        { at: 100, type: 'lateNotices', micros: 16000 },
        { at: 120, type: 'lateNotices', micros: 8000 },
        { at: 150, type: 'recorderStops', micros: 0 },
    ];
    assert.deepEqual(audioCounts(rows, 100, 150), { durationMs: 50, pcmIoErrors: 0, lateNotices: 2, insertedSilenceMs: 24 });
    assert.deepEqual(audioCounts(rows, 150, 200),
        { durationMs: 50, pcmIoErrors: 0, lateNotices: 0, insertedSilenceMs: 0, recorderStops: 1 });
});

test('read only the expected emulator, align windows and discard incidental text', async t => {
    const { openAndroidAudioObserver } = await import('./mixed-call/android-audio-observer.mjs');
    const { mkdtemp, rm, writeFile } = await import('node:fs/promises');
    const { tmpdir } = await import('node:os');
    const { join } = await import('node:path');
    const lab = await mkdtemp(join(tmpdir(), 'fsn-observer-test-'));
    t.after(() => rm(lab, { recursive: true, force: true }));
    const avd = 'fsn-mixed-0123456789ab';
    const fixture = { CALL_LAB: lab, CALL_AVD: avd, CALL_SERIAL: 'emulator-5592' };
    const bridge = join(lab, 'remote-adb');
    await writeFile(bridge, `#!/bin/sh
test "$1 $2" = '-s emulator-5592' || exit 1
case "$3 $4" in
    "emu avd") cat "$0.name";;
    *"date +%s%3N"*) cat "$0.clock";;
    *"timeout 480 logcat"*)
        echo "1796006505.000 99 19 I org.webrtc.Logging: WebRtcAudioRecordExternal: startRecording"
        echo "1796006519.100 3 15 E android.hardware.audio@7.1-impl.ranchu: TinyalsaSource::pcmRead:221 pcm_readi failed: I/O error"
        echo "1796006524.100 3 15 I android.hardware.audio@7.1-impl.ranchu: TinyalsaSource::read:143 pcm_readi was late delivering frames, inserting 16000 us of silence"
        echo "1796006524.200 99 19 I org.webrtc.Logging: WebRtcAudioRecordExternal: incidental_private_text"
        exec tail -f /dev/null;;
    *) exit 1;;
esac
`, { mode: 0o700 });
    await writeFile(bridge + '.name', 'unrelated-device');
    await assert.rejects(openAndroidAudioObserver({ ...fixture, CALL_SERIAL: 'physical-device' }), /fixture emulator/);
    await assert.rejects(openAndroidAudioObserver(fixture), /Wrong audio observer AVD/);
    let now = 1796006500000;
    t.mock.method(Date, 'now', () => now);
    await writeFile(bridge + '.name', avd);
    await writeFile(bridge + '.clock', `99 390 ${now} 8`);
    const observer = await openAndroidAudioObserver(fixture);
    t.after(() => observer.close());
    now += 37000;
    await writeFile(bridge + '.clock', `99 390 ${now} 8`);
    let report;
    for (let n = 0; n < 10; n++) {
        report = await observer.report(now - 18000, now - 16000, now - 12000);
        if (report.observedRecorderStart) break;
    }
    assert.equal(report.complete, true);
    assert.equal(report.setup.recorderStarts, 1);
    assert.equal(report.thirds[0].pcmIoErrors, 1);
    assert.equal(report.thirds[2].insertedSilenceMs, 16);
    assert.equal(report.thirds[2].otherRecorderRows, 1);
    assert.equal(report.afterWindow.durationMs, 10000);
    assert(!JSON.stringify(report).includes('incidental_private_text'));
    await writeFile(bridge + '.clock', `70 555 ${now} 8`);
    assert.equal((await observer.report(now - 18000, now - 16000, now - 12000)).complete, false);
});
