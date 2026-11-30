import assert from 'node:assert/strict';
import test from 'node:test';
import { chatProbe, nativeChatReport, submitRendererChat } from './mixed-call/recovery-chat.mjs';

const timeout = Object.assign(new Error('timed out'), { name: 'TimeoutError' });

function client(calls, { observe, fill, submit } = {}) {
    return {
        locator(selector) {
            calls.push(selector);
            return {
                async fill() { if (fill) throw fill; },
                async press() { if (submit) throw submit; },
                filter({ hasText }) {
                    calls.push(hasText);
                    return { first: () => ({
                        async waitFor() { if (observe) throw observe; },
                    }) };
                },
            };
        },
    };
}

test('a failed submit and each recipient observation remain visible independently', async () => {
    const calls = [];
    const pages = [
        client(calls, { observe: timeout }),
        client(calls, { submit: timeout }),
        client(calls, { observe: new Error('target closed') }),
        client(calls),
    ];
    const probe = chatProbe('desktop');
    assert.notEqual(probe.messageId, chatProbe('desktop').messageId);
    const sent = await submitRendererChat(pages, probe, Date.now());
    assert.deepEqual(sent.actions.map(({ action, result }) => [action, result]), [
        ['fill', 'pass'], ['submit', 'timeout'],
    ]);
    const receipts = await sent.receipts;
    assert.deepEqual(receipts.map(({ recipient, observation, result }) => [recipient, observation, result]), [
        ['keeper', 'remote-chat-log', 'not-observed'], ['desktop', 'local-chat-log', 'observed'],
        ['guest-2', 'remote-chat-log', 'unavailable'], ['guest-3', 'remote-chat-log', 'observed'],
    ]);
    assert.equal(receipts[0].firstObservedAfterReferenceMs, null);
    assert.ok(Number.isFinite(receipts[3].firstObservedAfterReferenceMs));
    assert.ok(calls.includes('#chatLog .msg.mine[data-message-id] .messageBody .text'));
    for (const re of calls.filter(value => value instanceof RegExp)) {
        assert.ok(re.test(probe.messageId));
        assert.ok(!re.test(probe.messageId + ' extra'));
    }
});

test('a failed fill leaves the submit and all receiver waits unattempted', async () => {
    const calls = [];
    const pages = [client(calls, { fill: timeout }), client(calls), client(calls), client(calls)];
    const sent = await submitRendererChat(pages, chatProbe('keeper'), Date.now());
    assert.deepEqual(sent.actions.map(({ result }) => result), ['timeout', 'not-attempted']);
    assert.ok((await sent.receipts).every(({ result }) => result === 'not-attempted'));
    assert.deepEqual(calls, ['#chatInput']);
});

test('Android report retains partial action and receipt events for the expected probes', () => {
    const desktop = chatProbe('desktop');
    const keeper = chatProbe('keeper');
    const stdout = [
        JSON.stringify({ androidRecoveryChatReceipt: 'first-cut', messageId: desktop.messageId,
            result: 'observed', firstObservedAfterReferenceMs: 400 }),
        JSON.stringify({ androidRecoveryChatReceipt: 'expiry-cut', messageId: keeper.messageId,
            result: 'observed', firstObservedAfterReferenceMs: 623 }),
        JSON.stringify({ androidRecoveryChatReceipt: 'first-cut', messageId: chatProbe('keeper').messageId,
            result: 'observed', firstObservedAfterReferenceMs: 777 }),
        JSON.stringify({ androidRecoveryChatAction: 'first-cut', action: 'read-receipts', result: 'failed' }),
        '{"androidRecoveryChatAction":',
    ].join('\n');
    const report = nativeChatReport(stdout, 'first-cut', [desktop, keeper]);
    assert.deepEqual(report.actions.map(({ action, result }) => [action, result]), [['read-receipts', 'failed']]);
    assert.deepEqual([...report.receipts], [
        [desktop.messageId, { result: 'observed', firstObservedAfterReferenceMs: 400 }],
    ]);
});
