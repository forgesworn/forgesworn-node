// Runs in each disposable renderer. Sample decoded remote audio tracks without
// recording the audio or changing the app's microphone, volume or output route.
export async function startReceiverSampling() {
    const context = new AudioContext({ sinkId: { type: 'none' } });
    await context.resume();
    const taps = new Map();
    const samples = [];
    let timer;
    let frameTimer;
    const decoded = new Map();
    let stopped = false;

    async function updateFrames() {
        await Promise.all((window.qaPeers ?? []).map(async (pc, instance) => {
            if (pc.connectionState === 'closed') return;
            const stats = await pc.getStats().catch(() => null);
            if (!stats) return;
            let frames = 0;
            for (const entry of stats.values()) {
                if (entry.type === 'inbound-rtp' && entry.kind === 'video') frames += entry.framesDecoded ?? 0;
            }
            decoded.set(instance, { frames, at: Date.now() });
        }));
    }
    function sample() {
        const rows = (window.qaPeers ?? []).map((pc, instance) => {
            if (pc.connectionState === 'closed') return null;
            const audio = pc.getReceivers().find(receiver => receiver.track?.kind === 'audio')?.track;
            if (!audio) return null;
            let tap = taps.get(instance);
            if (tap?.track !== audio) {
                tap?.source.disconnect();
                const analyser = context.createAnalyser();
                analyser.fftSize = 2048;
                const source = context.createMediaStreamSource(new MediaStream([audio]));
                source.connect(analyser);
                tap = { source, analyser, track: audio, wave: new Float32Array(analyser.fftSize) };
                taps.set(instance, tap);
            }
            tap.analyser.getFloatTimeDomainData(tap.wave);
            let squareSum = 0;
            for (const value of tap.wave) squareSum += value * value;
            const signal = context.state === 'running' && !audio.muted && audio.readyState === 'live' &&
                squareSum / tap.wave.length >= 1e-5; // RMS at least -50 dBFS.
            const audioAt = Date.now();
            const video = decoded.get(instance);
            return [instance, signal, audioAt, video?.frames ?? 0, video?.at ?? audioAt];
        });
        samples.push({ at: Date.now(), rows: rows.filter(Boolean) });
    }
    const tick = () => {
        sample();
        if (!stopped && samples.length < 2400) timer = setTimeout(tick, 120);
    };
    let pendingFrames;
    const tickFrames = () => {
        pendingFrames = updateFrames().finally(() => {
            if (!stopped && samples.length < 2400) frameTimer = setTimeout(tickFrames, 240);
        });
    };
    tick();
    tickFrames();
    window.qaStopReceiverSampling = async () => {
        stopped = true;
        clearTimeout(timer);
        clearTimeout(frameTimer);
        await pendingFrames;
        for (const tap of taps.values()) tap.source.disconnect();
        await context.close();
        return { samples, ids: [...window.qaRecoveryIdentities] };
    };
}

export function receiverReport(recordings, clocks, cutAt, restoredAt, endAt) {
    const labels = ['keeper', 'desktop', 'guest-2', 'guest-3'];
    const owners = new Map();
    recordings.forEach(({ ids }, i) => {
        for (const [, identity] of ids) if (identity.local) owners.set(identity.local, labels[i]);
    });
    const paths = {};
    const sampling = [];
    for (const [receiver, { samples, ids }] of recordings.entries()) {
        const offset = clocks[receiver].offset;
        const mapped = new Map(ids);
        const frames = new Map();
        const points = new Map();
        const observed = samples.filter(({ at }) => at + offset <= endAt);
        const ticks = observed.map(({ at }) => at + offset);
        const longestIntervalMs = ticks.reduce((max, t, i) => i ? Math.max(max, t - ticks[i - 1]) : max, 0);
        sampling.push({ receiver: labels[receiver], samples: ticks.length, longestIntervalMs,
            clockRoundTripMs: clocks[receiver].roundTripMs });
        for (const sender of [...labels, 'android']) {
            if (sender !== labels[receiver]) points.set(sender, []);
        }
        for (const { at, rows } of observed) {
            const active = new Map();
            for (const [instance, signal, audioAt, decoded, videoAt] of rows) {
                const remote = mapped.get(instance)?.remote;
                if (!remote) continue;
                const sender = owners.get(remote) ?? 'android';
                const previous = frames.get(instance);
                frames.set(instance, decoded);
                const media = active.get(sender) ?? {};
                media.checked = true;
                if (signal) media.audio = Math.min(media.audio ?? Infinity, audioAt + offset);
                if (decoded > (previous ?? decoded)) media.video = Math.min(media.video ?? Infinity, videoAt + offset);
                active.set(sender, media);
            }
            for (const [sender, list] of points) list.push({ at: at + offset, ...active.get(sender) });
        }
        for (const [sender, list] of points) {
            const path = {};
            for (const kind of ['audio', 'video']) {
                const positives = list.map(point => point[kind]).filter(Number.isFinite);
                const before = positives.filter(at => at < cutAt).at(-1);
                const first = positives.find(at => at >= restoredAt);
                const bracket = [before, ...positives.filter(at => at >= cutAt), endAt].filter(Number.isFinite);
                const longestGapMs = before === undefined ? null : bracket.reduce((max, t, i) =>
                    i ? Math.max(max, t - bracket[i - 1]) : max, 0);
                const previous = list.filter(p => p.at < restoredAt && p[kind] !== undefined).at(-1)?.[kind];
                path[kind] = { beforeCutMs: before === undefined ? null : before - cutAt,
                    firstAfterReturnMs: first === undefined ? null : first - restoredAt,
                    gapAcrossReturnMs: first === undefined || previous === undefined ? null : first - previous,
                    longestObservationGapMs: longestGapMs };
            }
            const during = list.filter(row => row.at >= cutAt);
            let quietSince = null;
            let longestQuietSampleSpanMs = 0;
            for (const row of during) {
                if (row.checked && row.audio === undefined) {
                    quietSince ??= row.at;
                    longestQuietSampleSpanMs = Math.max(longestQuietSampleSpanMs, row.at - quietSince);
                } else {
                    quietSince = null;
                }
            }
            path.audio.positiveSamples = during.filter(row => row.audio !== undefined).length;
            path.audio.quietSamples = during.filter(row => row.checked && row.audio === undefined).length;
            path.audio.missingSamples = during.filter(row => !row.checked).length;
            path.audio.longestQuietSampleSpanMs = longestQuietSampleSpanMs;
            paths[labels[receiver] + '<-' + sender] = path;
        }
    }
    return { paths, sampling };
}
