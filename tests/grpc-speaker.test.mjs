import assert from 'node:assert/strict';
import { test } from 'node:test';
import { analysePackets, ownedDiscoveryPath } from './mixed-call/grpc-speaker.mjs';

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
