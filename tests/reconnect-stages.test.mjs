import assert from 'node:assert/strict';
import test from 'node:test';
import { boundedFirstSound } from './mixed-call/recovery-timing.mjs';
import { reconnectStages } from './mixed-call/reconnect-stages.mjs';

test('keeps first observed sound separate from clock-qualified recovery and peer state changes', () => {
    const clocks = Array.from({length: 4}, () => ({ offset: 0, roundTripMs: 10 }));
    const after = [...clocks];
    after[1] = { offset: 15, roundTripMs: 10 };
    const detected = { beforeCutMs: -20, firstAfterReturnMs: 30, boundedFirstSoundMs: 50, clockUncertaintyMs: 5, positivePerThird: [2, 0, 0] };
    const result = reconnectStages({
        affected: 'desktop', reference: 'desktop-listener-return', faultAt: 1000, restoredAt: 2000, endAt: 3000,
        beforeClocks: clocks, afterClocks: after, confirmedAt: 2800, deadline: 2900,
        receivers: { sampling: [], paths: { 'desktop<-keeper': { audio: detected }, 'keeper<-desktop': { audio: detected },
            'guest-2<-desktop': { audio: { ...detected, beforeCutMs: null } } } },
        speaker: { transport: { passed: false }, paths: { 'android<-desktop': detected } },
        recovery: { sessionResponsesMs: [{ index: 0, access: -100, credentials: 1200 }], events: [
            { index: 0, peer: null, ms: -100, event: 'room-socket-open' },
            { index: 0, peer: 1, ms: -10, event: 'signalingstatechange', signalling: 'have-remote-offer' },
            { index: 0, peer: 1, ms: 20, event: 'connectionstatechange', connection: 'connected' },
            { index: 2, peer: 1, ms: 1200, event: 'connectionstatechange', connection: 'connected' },
        ] },
    });
    assert.equal(Object.keys(result.paths).length, 20);
    assert.equal(result.paths['keeper<-desktop'].qualifiedFirstSoundMs, 50);
    assert.equal(result.paths['keeper<-desktop'].firstNegotiationTransitionMs, -10);
    assert.equal(result.paths['keeper<-desktop'].firstConnectedTransitionMs, 20);
    assert.equal(result.paths['keeper<-desktop'].positiveInFinalThird, false);
    assert.equal(result.paths['guest-2<-desktop'].firstConnectedTransitionMs, null);
    for (const key of ['desktop<-keeper', 'android<-desktop', 'guest-2<-desktop']) {
        assert.equal(result.paths[key].qualifiedFirstSoundMs, null);
        assert.equal(result.paths[key].firstObservedSoundMs, 30);
    }
    assert.equal(result.paths['guest-3<-android'].affected, false);
    assert.equal(result.signalling.keeper.firstRoomSocketOpenMs, -100);
    assert.equal(result.signalling.keeper.firstSignedAccessMs, -100);
    assert.equal(result.signalling.keeper.firstTurnCredentialsMs, null);
    assert.equal(result.twoFullWindowsMs, 800);
    assert.equal(result.allSoundCoverage.expected, 20);
    assert.equal(result.allSoundCoverage.qualified, 1);
    assert.equal(result.allSoundCoverage.complete, false);
    assert.equal(result.affectedSoundCoverage.expected, 8);
    assert.equal(result.affectedSoundCoverage.qualified, 1);
    assert.equal(result.affectedSoundCoverage.complete, false);
});

test('rejects sound straddling a clock boundary and keeps the first unambiguous sample', () => {
    assert.equal(boundedFirstSound([80, 100, 111, 130], 100, 105, 5, 20), 25);
    assert.equal(boundedFirstSound([97, 130], 100, 105, 5, 20), null);
    assert.equal(boundedFirstSound([80, 110], 100, 105, 5, 20), null);
    assert.equal(boundedFirstSound([80, 135.25], 100, 105, 5, 20), 31);
});
