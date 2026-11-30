import assert from 'node:assert/strict';
import { test } from 'node:test';
import { countDesktopTlsSockets, observeDesktopListener } from './mixed-call/desktop-listener.mjs';

const header = '  sl  local_address rem_address   st tx_queue rx_queue\n';
const connected = '   0: 05051CAC:01BB 06051CAC:E334 01 00000000:00000000\n';
const listening = '   1: 00000000:01BB 00000000:0000 0A 00000000:00000000\n';
const otherPort = '   2: 00000000:1F90 00000000:0000 0A 00000000:00000000\n';

test('only the owned ingress port in LISTEN qualifies as readiness', () => {
    assert.equal(countDesktopTlsSockets(header + connected + otherPort, '0A'), 0);
    assert.equal(countDesktopTlsSockets(header + connected + otherPort + listening, '0A'), 1);
    assert.equal(countDesktopTlsSockets(header + connected + listening, '01'), 1);
    assert.throws(() => countDesktopTlsSockets('', '0A'), /Invalid Linux TCP table/);
});

test('first positive read preserves the full Docker start-to-observation bracket', async () => {
    let now = 1050;
    const observation = await observeDesktopListener(1000, async () => {
        now += 10;
        return header + listening;
    }, { now: () => now });
    assert.deepEqual(observation, { earliestPossibleReadyAt: 1000, readyProbeStartedAt: 1050,
        observedReadyAt: 1060, readinessBoundMs: 60, probes: 1, failedProbes: 0 });
});

test('only a successful negative read narrows the bracket and a late positive stays unqualified', async () => {
    let now = 1050;
    let reads = 0;
    const clock = { now: () => now, wait: async ms => { now += ms; } };
    const observe = budgetMs => observeDesktopListener(1000, async () => {
        now += 10;
        switch (reads++) {
            case 0: return header + connected;
            case 1: throw Error('Docker exec failed');
            default: return header + listening;
        }
    }, { ...clock, budgetMs });
    assert.deepEqual(await observe(1000), { earliestPossibleReadyAt: 1050, readyProbeStartedAt: 1270,
        observedReadyAt: 1280, readinessBoundMs: 230, probes: 3, failedProbes: 1 });
    now = 1050;
    reads = 0;
    assert.deepEqual(await observe(225), { earliestPossibleReadyAt: 1050, readyProbeStartedAt: null,
        observedReadyAt: null, readinessBoundMs: null, probes: 3, failedProbes: 1 });
});
