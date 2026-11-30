import assert from 'node:assert/strict';
import test from 'node:test';
import { calibrationReceipt, nativeFrameReport, speakerCoverage, speakerSource, toneWindows } from './mixed-call/android-output.mjs';
import { observationsByThird } from './mixed-call/recovery-timing.mjs';
import { receiverReport, waveformCompleteness } from './mixed-call/receiver-sampling.mjs';

test('measures the interrupted track across replacement and keeps known silence or missing baselines visible', () => {
    const make = (at, rows) => ({ at: at - 10, rows: rows.map(([instance, signal, frames]) =>
        [instance, signal, at - 10, frames, at - 10]) });
    const records = [
        { ids: [[0, { local: 'a', remote: 'd' }], [1, { local: 'a2', remote: 'd2' }],
                [2, { local: 'g', remote: 'native' }]],
            samples: [make(100, [[0, true, 3], [2, true, 5]]), make(200, [[0, true, 4], [2, true, 6]]),
                make(300, [[0, false, 4], [2, true, 7]]), make(400, [[1, false, 8], [2, true, 8]]),
                make(500, [[1, true, 9], [2, true, 9]])] },
        { ids: [[0, { local: 'd' }], [1, { local: 'd2' }]], samples: [] },
    ];
    const result = receiverReport(records, [{ offset: 10, roundTripMs: 4 }, { offset: 0, roundTripMs: 3 }], 250, 350, 520);
    assert.deepEqual(result.paths['keeper<-desktop'].audio, { beforeCutMs: -50, firstAfterReturnMs: 150,
        gapAcrossReturnMs: 300, longestObservationGapMs: 300, positiveSamples: 1, positivePerThird: [0, 0, 1], quietSamples: 2, missingSamples: 0,
        peakWindowDbfs: null, longestQuietSampleSpanMs: 100 });
    assert.equal(result.paths['keeper<-desktop'].video.firstAfterReturnMs, 150);
    assert.equal(result.paths['keeper<-android'].audio.longestObservationGapMs, 100);
    assert.equal(result.paths['keeper<-guest-2'].audio.longestObservationGapMs, null);
    assert.equal(result.sampling[0].longestIntervalMs, 100);
});


test('detects each fixture tone at the Android output and rejects silence or a neighbouring tone', () => {
    const pcm = Buffer.alloc(5 * 800 * 2);
    for (let i = 800; i < 4000; i++) {
        const hz = [0, 350, 390, 370, 470][Math.floor(i / 800)];
        pcm.writeInt16LE(Math.round(1500 * Math.sin(i * hz * Math.PI / 4000)), 2 * i);
    }
    assert.deepEqual(toneWindows(pcm), [[200], [300], [], [500]]);
});

test('Android decoded time requires advancing counters from the same named sender in two post-return readings', () => {
    const observations = [{ at: 10, frames: { Keeper: 87 } }, { at: 45, frames: { Keeper: 80 } },
        { at: 70, frames: { Keeper: 1 } }, { at: 75, frames: {} }, { at: 90, frames: { Keeper: 2 } }];
    const result = nativeFrameReport(observations, 20, 42, 95);
    assert.deepEqual(result['android<-keeper'], { baselineSamples: 1, visibleSamples: 4, firstAfterReturnMs: 48,
        longestReadingGapMs: 35 });
    assert.equal(result['android<-desktop'].firstAfterReturnMs, null);
});


test('distinguishes a short unmute burst from sustained speech across the listening interval', () => {
    assert.deepEqual(observationsByThird([19, 20, 22, 25, 28, 83], 20, 80), [4, 0, 0]);
    assert.deepEqual(observationsByThird([20, 40, 60, 80], 20, 80), [1, 1, 2]);
    assert.deepEqual(observationsByThird([20], 20, 20), [0, 0, 0]);
});

test('speaker coverage rejects truncated audio and timestamp holes in the listening window', () => {
    const cut = speakerCoverage([[0, 1718.375]], 2500, 26300, 26304, 26432);
    assert.equal(cut.passed, false);
    assert.equal(cut.decodedSampleMs, 1718);
    assert.equal(cut.windowCoveragePercent, 0);
    assert.deepEqual(cut.missingIntervalsUs, [[0, 23800000]]);
    const missing = speakerCoverage([[0, 12000], [14500, 30000]], 0, 30000, 28000, 30100);
    assert.deepEqual(missing.coveredByThirdMs, [10000, 7500, 10000]);
    assert.equal(missing.passed, false);
    assert.deepEqual(missing.missingIntervalsUs, [[12000000, 14500000]]);
    const overlap = speakerCoverage([[0, 10], [8, 16], [17, 20], [32, 45]], 5, 30, 25, 50);
    assert.deepEqual(overlap.missingIntervalsUs, [[11000, 12000], [15000, 25000]]);
    assert.equal(speakerCoverage([[25, 29990]], 120, 29800, 29900, 30200).passed, true);
});

test('known calibration sequence rejects silence, stale tones and timestamps with missing PCM', () => {
    const counts = [[12, 0, 0], [0, 10, 0], [0, 0, 16], [0, 0, 15]];
    const output = { source: 'android-framework-playback-loopback', transport: { passed: true },
        paths: Object.fromEntries(['keeper', 'desktop', 'guest-2', 'guest-3'].map((caller, i) =>
            ['android<-' + caller, { positivePerThird: counts[i] }])) };
    assert.equal(calibrationReceipt(output).passed, true);
    counts[2][0] = 5;
    assert.equal(calibrationReceipt(output).passed, false);
    counts[2][0] = 0;
    counts[1][1] = 0;
    assert.equal(calibrationReceipt(output).passed, false);
    counts[1][1] = 10;
    output.transport.passed = false;
    assert.equal(calibrationReceipt(output).passed, false);
});

test('requires the selected virtual speaker transport for each Android input', () => {
    assert.equal(speakerSource('framework', -1), 'emulator-screenrecord');
    assert.equal(speakerSource('wav', 44), 'virtual-speaker-wav');
    for (const [mode, bytes] of [['framework', 44], ['wav', -1], ['wav', 0], [undefined, -1]]) {
        assert.throws(() => speakerSource(mode, bytes), /Unexpected Android speaker capture/);
    }
});

test('the ordinary waveform gate requires pre-cut and post-return sound on all twenty named paths', () => {
    const participants = ['keeper', 'desktop', 'guest-2', 'guest-3', 'android'];
    const renderers = {}, speaker = {};
    for (const receiver of participants) {
        for (const sender of participants.filter(name => name !== receiver)) {
            const path = receiver + '<-' + sender;
            const audio = { beforeCutMs: -5, firstAfterReturnMs: 0, positivePerThird: [0, 1, 1] };
            if (receiver === 'android') speaker[path] = audio;
            else renderers[path] = { audio };
        }
    }
    // The desktop can have zero observations in the first third while offline.
    assert.equal(waveformCompleteness(renderers, speaker).passed, true);
    for (const receiver of participants.slice(0, 4)) renderers[receiver + '<-android'].audio.firstAfterReturnMs = null;
    const silent = waveformCompleteness(renderers, speaker);
    assert.equal(silent.passed, false);
    assert.equal(silent.measured, 16);
    assert.deepEqual(silent.missingAfterReturn, participants.slice(0, 4).map(name => name + '<-android'));
    delete speaker['android<-keeper'];
    renderers['desktop<-guest-2'].audio.positivePerThird[2] = 0;
    const partial = waveformCompleteness(renderers, speaker);
    assert.equal(partial.measured, 15);
    assert.deepEqual(partial.missingBeforeCut, ['android<-keeper']);
    assert(partial.missingInFinalThird.includes('desktop<-guest-2'));
});
