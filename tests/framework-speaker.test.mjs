import assert from 'node:assert/strict';
import { test } from 'node:test';
import { calibrationReceipt, recordFrameworkOutput } from './mixed-call/android-output.mjs';

const mix = { source: 'android-framework-playback-loopback', transport: { passed: true } };
const raw = { source: 'emulator-grpc-stream-audio', transport: { passed: true } };
const startMix = async () => async () => mix;
const startRaw = async () => async () => raw;
const consoleFailed = async () => { throw Error('console unavailable'); };
const consoleFailures = {
    'start-failed': consoleFailed,
    'finish-failed': async () => consoleFailed,
};

test('console failures remain diagnostics when gRPC supplies the virtual speaker', async () => {
    for (const [failure, startConsole] of Object.entries(consoleFailures)) {
        const finish = await recordFrameworkOutput(startMix, startConsole, startRaw);
        const result = await finish(1000, 2000, 5000);
        assert.equal(result.source, mix.source);
        assert.equal(result.virtualSpeaker, raw);
        assert.equal(result.consoleSpeaker.source, 'emulator-screenrecord');
        assert.equal(result.consoleSpeaker.failure, failure);
        assert.equal(result.consoleSpeaker.transport.passed, false);
        assert.equal(result.consoleSpeaker.paths['android<-keeper'].firstAfterReturnMs, null);
        assert.equal(calibrationReceipt(result.consoleSpeaker).failure, failure);
        assert.equal(calibrationReceipt(result.consoleSpeaker).passed, false);
    }
});

test('console recording remains required when no gRPC recorder was selected', async () => {
    await assert.rejects(recordFrameworkOutput(startMix, consoleFailures['start-failed']), /console unavailable/);
    const finish = await recordFrameworkOutput(startMix, consoleFailures['finish-failed']);
    await assert.rejects(finish(1000, 2000, 5000), /console unavailable/);
});

test('skipping the console keeps the guest tap and selected gRPC capture with an explicit omission', async () => {
    await assert.rejects(recordFrameworkOutput(startMix, undefined), /only be omitted in gRPC mode/);
    const finish = await recordFrameworkOutput(startMix, undefined, startRaw);
    const result = await finish(1000, 2000, 5000);
    assert.equal(result.source, mix.source);
    assert.equal(result.transport, mix.transport);
    assert.equal(result.virtualSpeaker, raw);
    assert.deepEqual(result.consoleSpeaker, { source: 'emulator-screenrecord', status: 'skipped-by-option' });
    assert.equal(calibrationReceipt(result.consoleSpeaker), result.consoleSpeaker);
});
