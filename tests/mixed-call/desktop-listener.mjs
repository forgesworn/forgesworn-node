import { setTimeout as delay } from 'node:timers/promises';

export function countDesktopTlsSockets(table, state) {
    const [header, ...rows] = table.trim().split('\n');
    if (!/^sl\s+local_address\s+rem_address\s+st\b/.test(header)) throw Error('Invalid Linux TCP table');
    return rows.filter(line => {
        const fields = line.trim().split(/\s+/);
        return fields[1]?.endsWith(':01BB') && fields[3] === state;
    }).length;
}

export async function observeDesktopListener(startRequestedAt, readTable, { now = Date.now, wait = delay, budgetMs = 8000 } = {}) {
    const deadline = now() + budgetMs;
    let earliestPossibleReadyAt = startRequestedAt;
    let probes = 0;
    let failedProbes = 0;
    while (now() < deadline) {
        const probeStartedAt = now();
        let listening;
        probes++;
        try {
            listening = countDesktopTlsSockets(await readTable(Math.min(1500, deadline - probeStartedAt)), '0A') > 0;
        } catch {
            failedProbes++;
        }
        const observedAt = now();
        if (listening && observedAt <= deadline) {
            return { earliestPossibleReadyAt, readyProbeStartedAt: probeStartedAt, observedReadyAt: observedAt,
                readinessBoundMs: observedAt - earliestPossibleReadyAt, probes, failedProbes };
        }
        // The socket may have started listening after the negative read but
        // before the Docker command returned. Only use the probe start.
        if (listening === false) earliestPossibleReadyAt = probeStartedAt;
        if (observedAt < deadline) await wait(Math.min(100, deadline - observedAt));
    }
    return { earliestPossibleReadyAt, readyProbeStartedAt: null, observedReadyAt: null,
        readinessBoundMs: null, probes, failedProbes };
}
