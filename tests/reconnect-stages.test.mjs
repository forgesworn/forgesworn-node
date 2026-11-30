import assert from 'node:assert/strict';
import test from 'node:test';
import { reconnectStages } from './mixed-call/reconnect-stages.mjs';

test('keeps first observed sound separate from clock-qualified recovery and peer state changes', () => {
    const clocks = Array.from({length: 4}, () => ({ offset: 0, roundTripMs: 10 }));
    const after = [...clocks];
    after[1] = { offset: 15, roundTripMs: 10 };
    const detected = { beforeCutMs: -20, firstAfterReturnMs: 30, positivePerThird: [2, 0, 0] };
    const result = reconnectStages({
        affected: 'desktop', reference: 'desktop-listener-return', faultAt: 1000, restoredAt: 2000, endAt: 3000,
        beforeClocks: clocks, afterClocks: after, confirmedAt: 2800,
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
    assert.equal(result.paths['keeper<-desktop'].qualifiedFirstSoundMs, 30);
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
});
