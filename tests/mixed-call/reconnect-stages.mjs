// All offsets in this report use the same coordinator reference. An offer or
// connection-state event belongs to one renderer-side peer connection. Native
// logcat links have no peer identity and are reported separately.
const renderers = ['keeper', 'desktop', 'guest-2', 'guest-3'];
const clients = [...renderers, 'android'];

export function reconnectStages({ affected, reference, faultAt, restoredAt, endAt,
    beforeClocks, afterClocks, recovery, receivers, speaker, confirmedAt, deadline }) {
    const clocks = beforeClocks.map((before, index) => {
        const after = afterClocks[index];
        const offsetChangeMs = after.offset - before.offset;
        return { receiver: renderers[index], preOffsetMs: before.offset, postOffsetMs: after.offset,
            preRoundTripMs: before.roundTripMs, postRoundTripMs: after.roundTripMs, offsetChangeMs,
            offsetsConsistent: Math.abs(offsetChangeMs) <= (before.roundTripMs + after.roundTripMs) / 2 + 1 };
    });
    const endMs = endAt - restoredAt;
    const events = recovery.events.filter(row => row.ms >= faultAt - restoredAt && row.ms <= endMs);
    const signalling = Object.fromEntries(renderers.map((name, index) => {
        const local = events.filter(event => event.index === index);
        const session = recovery.sessionResponsesMs.find(row => row.index === index);
        return [name, {
            firstRoomSocketCloseMs: local.find(e => e.event === 'room-socket-close')?.ms ?? null,
            firstRoomSocketOpenMs: local.find(e => e.event === 'room-socket-open')?.ms ?? null,
            firstSignedAccessMs: session?.access <= endMs ? session.access : null,
            firstTurnCredentialsMs: session?.credentials <= endMs ? session.credentials : null,
        }];
    }));
    const paths = {};
    for (const receiver of clients) {
        for (const sender of clients) {
            if (sender === receiver) continue;
            const key = receiver + '<-' + sender;
            const native = receiver === 'android';
            const audio = native ? speaker.paths[key] : receivers.paths[key]?.audio;
            const hasBaseline = Number.isFinite(audio?.beforeCutMs);
            const raw = audio?.firstAfterReturnMs ?? null;
            const bounded = audio?.boundedFirstSoundMs ?? null;
            const inBudget = Number.isFinite(bounded) && bounded + audio.clockUncertaintyMs <= deadline - restoredAt;
            const clockQualified = native ? speaker.transport.passed : clocks[renderers.indexOf(receiver)].offsetsConsistent;
            const peerEvents = native ? [] : events.filter(event => event.index === renderers.indexOf(receiver) &&
                event.peer === (sender === 'android' ? sender : renderers.indexOf(sender)));
            const transition = peerEvents.find(e => e.event === 'signalingstatechange' && e.signalling !== 'closed');
            const connecting = peerEvents.find(e => e.event === 'connectionstatechange' && e.connection === 'connecting');
            const connected = peerEvents.find(e => e.event === 'connectionstatechange' && e.connection === 'connected');
            paths[key] = {
                affected: [receiver, sender].includes(affected),
                firstNegotiationTransitionMs: transition?.ms ?? null,
                firstNegotiationState: transition?.signalling ?? null, negotiationInstance: transition?.instance ?? null,
                firstConnectingTransitionMs: connecting?.ms ?? null,
                firstConnectedTransitionMs: connected?.ms ?? null, connectedInstance: connected?.instance ?? null,
                lastSoundBeforeFaultMs: audio?.beforeCutMs ?? null,
                firstObservedSoundMs: raw,
                qualifiedFirstSoundMs: hasBaseline && clockQualified && inBudget ? bounded : null,
                clockUncertaintyMs: audio?.clockUncertaintyMs ?? null,
                clockQualified, positivePerThird: audio?.positivePerThird ?? null, positiveInFinalThird: Boolean(audio?.positivePerThird[2]),
            };
        }
    }
    function soundCoverage(directions) {
        const missing = directions.filter(([, path]) => path.qualifiedFirstSoundMs === null).map(([direction]) => direction);
        return { complete: !missing.length, qualified: directions.length - missing.length, expected: directions.length, missing };
    }
    const directions = Object.entries(paths);
    return { reference, timingBudgetMs: deadline - restoredAt,
        allSoundCoverage: soundCoverage(directions),
        affectedSoundCoverage: soundCoverage(directions.filter(([, path]) => path.affected)), faultMs: faultAt - restoredAt, observationEndMs: endMs,
        twoFullWindowsMs: confirmedAt === undefined ? null : confirmedAt - restoredAt,
        clocks, signalling, sampling: receivers.sampling, speaker: { source: speaker.source, periodMs: speaker.periodMs,
            startRoundTripMs: speaker.startRoundTripMs, stopRoundTripMs: speaker.stopRoundTripMs,
            audioEndMinusStopMs: speaker.audioEndMinusStopMs, transport: speaker.transport }, paths };
}
