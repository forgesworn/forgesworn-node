import assert from 'node:assert/strict';
import { test } from 'node:test';
import { analysePackets, ownedDiscoveryPath, packetBoundary } from './mixed-call/grpc-speaker.mjs';

function packet(start, samples = 240) {
    const pcm = Buffer.alloc(samples * 2);
    for (let i = 0; i < samples; i++) {
        pcm.writeInt16LE(Math.round(3500 * Math.sin(2 * Math.PI * 350 * (start / 1000 + i / 8000))), 2 * i);
    }
    return {at: start + samples / 8, pcm};
}

test('qualifies unpadded streamAudio PCM at its read-end stamp', () => {
    const packets = Array.from({length: 100}, (_, i) => packet(i * 30));
    const result = analysePackets(packets, 0, 3000, 300, 1400, 2700, true);
    assert.equal(result.transport.passed, true);
    assert.equal(result.transport.windowCoveragePercent, 100);
    assert.equal(result.totalSamples, 24000);
    assert.equal(result.paths['android<-keeper'].firstAfterReturnMs, 0);
    assert(result.paths['android<-keeper'].positivePerThird.every(n => n > 0));
    assert.equal(result.paths['android<-desktop'].detectedWindows, 0);
});

test('preserves duplicate delivery and holes even when total sample duration equals wall time', () => {
    const packets = Array.from({length: 100}, (_, i) => packet(i < 25 ? i * 30 : i < 50 ? 720 : i * 30));
    const result = analysePackets(packets, 0, 3000, 0, 0, 3000, true);
    assert.equal(result.totalSamples, 24000);
    assert.equal(result.transport.passed, false);
    assert.deepEqual(result.transport.coveredByThirdMs, [750, 500, 1000]);
    assert.equal(result.maxGapMs, 750);
    assert.equal(result.maxOverlapMs, 30);
    assert(result.rejectedWindows > 0);
    assert.equal(analysePackets([], 0, 1000, 0, 0, 1000, false).transport.passed, false);
});

test('discovery must identify only the running owned AVD process', () => {
    for (const file of ['pid_42.ini', 'pid_42_info.ini']) assert(ownedDiscoveryPath('/tmp/avd/running/' + file, '42'));
    for (const path of ['/tmp/avd/running/pid_41.ini', '/tmp/pid_42.ini', 'avd/running/pid_42.ini']) {
        assert.equal(ownedDiscoveryPath(path, '42'), false);
    }
});

test('bounded capture waits for observed packets and terminates with silent output', async () => {
    const edge = packetBoundary();
    const start = edge.wait(100, 500);
    edge.observe(110);
    assert.equal(await start, true);
    assert.equal(await edge.wait(110, 0), true);
    const end = edge.wait(125, 500);
    edge.observe(120);
    edge.observe(144);
    assert.equal(await end, true);
    assert.equal(await edge.wait(150, 1), false);
    const closing = edge.wait(160, 500);
    edge.close();
    assert.equal(await closing, false);
});

test('counts only real samples inside the original window when the last packet arrives later', () => {
    const packets = [packet(0), packet(30), packet(90), packet(120)];
    const result = analysePackets(packets, 0, 150, 10, 10, 130, true);
    assert.equal(result.transport.requestedWindowMs, 120);
    assert.deepEqual(result.transport.coveredByThirdMs, [40, 10, 40]);
    assert.deepEqual(result.transport.missingIntervalsUs, [[50000, 80000]]);
    assert.equal(result.transport.maxCaptureWallMs, 150);
    assert.equal(result.transport.passed, false);
});
