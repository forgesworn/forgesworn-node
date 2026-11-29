// For a disposable Electron/Chromium field page instrumented with window.qaPeers.
// Pass this function directly to Playwright's page.evaluate(). Take a sample
// before stopping the fixture forwarder and during recovery on each screen.
export async function desktopPeerStates() {
    if (!Array.isArray(window.qaPeers)) throw new Error('Field peer registry is unavailable')
    const key = Symbol.for('forgesworn.field.desktopPeerStates')
    const state = window[key] ??= { generations: new WeakMap(), tracks: new WeakMap(), nextTrack: 1 }
    const describeTrack = track => {
        if (!track) return null
        if (!state.tracks.has(track)) state.tracks.set(track, state.nextTrack++)
        return { track: state.tracks.get(track), kind: track.kind, state: track.readyState, muted: track.muted, enabled: track.enabled }
    }
    const iceGeneration = description => description?.sdp.match(/^a=ice-ufrag:[^\r\n]+/gm)?.join('\n') ?? ''
    return Promise.all(window.qaPeers.map(async (peer, instance) => {
        let last = state.generations.get(peer)
        const local = iceGeneration(peer.currentLocalDescription)
        const remote = iceGeneration(peer.currentRemoteDescription)
        if (local && remote && (!last || last.local !== local || last.remote !== remote)) {
            last = { local, remote, number: (last?.number ?? 0) + 1 }
            state.generations.set(peer, last)
        }
        const result = {
            instance, iceGeneration: last?.number ?? 0, connection: peer.connectionState,
            ice: peer.iceConnectionState, signalling: peer.signalingState, gathering: peer.iceGatheringState,
            sctp: peer.sctp?.state ?? null, dataChannels: [], selected: [],
            media: peer.getTransceivers().map(t => ({
                direction: t.currentDirection, sender: describeTrack(t.sender.track), receiver: describeTrack(t.receiver.track),
            })),
        }
        if (peer.connectionState === 'closed') return result
        const stats = await peer.getStats().catch(() => null)
        if (!stats) return result
        for (const entry of stats.values()) {
            if (entry.type === 'data-channel') result.dataChannels.push({ state: entry.state, sent: entry.messagesSent, received: entry.messagesReceived })
            if (entry.type !== 'transport' || !entry.selectedCandidatePairId) continue
            const pair = stats.get(entry.selectedCandidatePairId)
            if (!pair) continue
            const local = stats.get(pair.localCandidateId)
            const remote = stats.get(pair.remoteCandidateId)
            result.selected.push({ state: pair.state, local: local?.candidateType, remote: remote?.candidateType,
                relayProtocol: local?.relayProtocol, sent: pair.bytesSent, received: pair.bytesReceived })
        }
        return result
    }))
}
