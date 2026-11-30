// Installed in each disposable renderer. Store state transitions without SDP,
// ICE credentials, candidates, URLs or chat contents in the evidence log.
export function installRecoveryEvents() {
    const events = [];
    const identities = new Map();
    window.qaRecoveryEvents = events;
    window.qaRecoveryIdentities = identities;
    const origin = description => /^o=\S+ (\S+)/m.exec(description?.sdp ?? '')?.[1];
    window.qaWatchConnection = (pc, instance) => {
        function record(event) {
            const ids = identities.get(instance) ?? {};
            ids.local = origin(pc.localDescription) ?? ids.local;
            ids.remote = origin(pc.remoteDescription) ?? ids.remote;
            identities.set(instance, ids);
            events.push({ at: Date.now(), instance, event, signalling: pc.signalingState,
                ice: pc.iceConnectionState, connection: pc.connectionState, gathering: pc.iceGatheringState });
        }
        record('created');
        for (const event of ['signalingstatechange', 'icegatheringstatechange', 'iceconnectionstatechange',
            'connectionstatechange', 'negotiationneeded']) pc.addEventListener(event, () => record(event));
    };
}

// The renderer clock can differ from the coordinator or Docker VM clock.
// Measure the offset before the cut and retain its round-trip uncertainty.
export async function recoveryClocks(pages) {
    return Promise.all(pages.map(async page => {
        const before = Date.now();
        const clock = await page.evaluate(() => Date.now());
        const after = Date.now();
        return { offset: Math.round((before + after) / 2 - clock), roundTripMs: after - before };
    }));
}

export class RecoveryTiming {
    constructor(restoredAt) {
        this.restoredAt = restoredAt;
        this.first = new Map();
        this.gaps = [];
    }

    observe(snapshot, at) {
        this.firstAt ??= at;
        if (this.last) {
            this.gaps.push(at - this.last.at);
            for (const [receiver, peers] of snapshot.entries()) {
                for (const b of peers) {
                    const a = this.last.snapshot[receiver].find(row => row.local === b.local && row.peer === b.peer);
                    if (!a?.route || !b.route || !b.local || !b.peer) continue;
                    const id = receiver + '/' + b.local;
                    const evidence = this.first.get(id) ?? { receiver, local: b.local, remote: b.peer };
                    const elapsed = at - this.restoredAt;
                    if (b.incomingAudio > a.incomingAudio && b.energy > a.energy) evidence.audioMs ??= elapsed;
                    if (Object.entries(b.inboundVideo).some(([mid, count]) => count > (a.inboundVideo[mid] ?? 0))) evidence.decodedVideoMs ??= elapsed;
                    if (b.outgoingAudio > a.outgoingAudio) evidence.sentAudioMs ??= elapsed;
                    if (b.sentVideo > a.sentVideo) evidence.encodedVideoMs ??= elapsed;
                    this.first.set(id, evidence);
                }
            }
        }
        this.last = { snapshot, at };
    }

    async report(pages, clocks, since) {
        const registries = await Promise.all(pages.map(page => page.evaluate(() => ({
            ids: [...window.qaRecoveryIdentities], events: window.qaRecoveryEvents,
        }))));
        const owners = new Map();
        const instances = new Map();
        registries.forEach(({ ids }, index) => {
            for (const [instance, identity] of ids) {
                if (!identity.local) continue;
                owners.set(identity.local, index);
                instances.set(identity.local, instance);
            }
        });
        const paths = new Map();
        const sentToAndroid = {};
        const mediaEvents = [];
        for (const row of this.first.values()) {
            const sender = owners.get(row.remote) ?? 'android';
            const key = row.receiver + '<-' + sender;
            const path = paths.get(key) ?? {};
            for (const kind of ['audioMs', 'decodedVideoMs']) {
                if (row[kind] === undefined) continue;
                path[kind] = Math.min(row[kind], path[kind] ?? Infinity);
                mediaEvents.push({ index: row.receiver, peer: sender, instance: instances.get(row.local),
                    ms: row[kind], event: kind === 'audioMs' ? 'first-inbound-audio' : 'first-decoded-video' });
            }
            paths.set(key, path);
            if (sender === 'android') {
                const outbound = sentToAndroid[row.receiver] ??= {};
                for (const kind of ['sentAudioMs', 'encodedVideoMs']) {
                    if (row[kind] !== undefined) outbound[kind] = Math.min(row[kind], outbound[kind] ?? Infinity);
                }
            }
        }
        const events = registries.flatMap((registry, index) => {
            const ids = new Map(registry.ids);
            return registry.events.flatMap(({ at, ...event }) => {
                const coordinatorTime = at + clocks[index].offset;
                if (coordinatorTime < since) return [];
                const remote = ids.get(event.instance)?.remote;
                return [{ index, peer: remote ? owners.get(remote) ?? 'android' : null,
                    ms: coordinatorTime - this.restoredAt, ...event }];
            });
        });
        return { firstObservedInboundMs: Object.fromEntries(paths), firstSenderAdvancesToAndroidMs: sentToAndroid,
            events: [...events, ...mediaEvents].sort((a, b) => a.ms - b.ms),
            firstSnapshotMs: this.firstAt === undefined ? null : this.firstAt - this.restoredAt,
            samples: this.gaps.length + Number(!!this.last), longestSnapshotGapMs: this.gaps.length ? Math.max(...this.gaps) : null,
            clockRoundTripsMs: clocks.map(clock => clock.roundTripMs) };
    }
}


// One short burst after unmuting can precede minutes of silence. Count
// observations across the entire listening interval at each receiver.
export function observationsByThird(times, start, end) {
    const counts = [0, 0, 0];
    if (end <= start) return counts;
    for (const time of times) {
        if (time >= start && time <= end) {
            const third = Math.min(2, Math.floor(3 * (time - start) / (end - start)));
            counts[third]++;
        }
    }
    return counts;
}

// A positive window close to the reference can include only pre-return audio.
// Use the measured clock uncertainty and the full detector window for timing.
export function boundedFirstSound(times, faultAt, restoredAt, clockUncertaintyMs, detectorWindowMs) {
    if (!times.some(at => at + clockUncertaintyMs < faultAt)) return null;
    const observed = times.find(at => at - detectorWindowMs - clockUncertaintyMs >= restoredAt);
    return observed === undefined ? null : Math.round(observed - restoredAt);
}
