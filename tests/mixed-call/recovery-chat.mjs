import { randomUUID } from 'node:crypto';

const renderers = ['keeper', 'desktop', 'guest-2', 'guest-3'];
const waitMs = 24000;

export function chatProbe(sender) {
    return { sender, messageId: 'qa-chat-' + randomUUID() };
}

async function recordAction(actions, action, reference, operation) {
    const startedAfterReferenceMs = Date.now() - reference;
    let result = 'pass';
    try {
        await operation();
    } catch (error) {
        result = error.name === 'TimeoutError' ? 'timeout' : 'failed';
    }
    actions.push({ action, result, startedAfterReferenceMs, finishedAfterReferenceMs: Date.now() - reference });
    return result === 'pass';
}

export async function rendererReceipts(pages, probe, reference, attempted = true) {
    return Promise.all(pages.map(async (page, index) => {
        const recipient = renderers[index];
        const ownMessage = recipient === probe.sender;
        const receipt = { recipient, observation: ownMessage ? 'local-chat-log' : 'remote-chat-log',
            result: 'not-attempted', firstObservedAfterReferenceMs: null };
        if (!attempted) return receipt;

        try {
            const ownership = ownMessage ? 'mine' : 'theirs';
            const body = page.locator(`#chatLog .msg.${ownership}[data-message-id] .messageBody .text`)
                .filter({ hasText: new RegExp('^' + probe.messageId + '$') }).first();
            await body.waitFor({ state: 'attached', timeout: waitMs });
            receipt.result = 'observed';
            receipt.firstObservedAfterReferenceMs = Date.now() - reference;
        } catch (error) {
            receipt.result = error.name === 'TimeoutError' ? 'not-observed' : 'unavailable';
        }
        return receipt;
    }));
}

export async function submitRendererChat(pages, probe, reference) {
    const input = pages[renderers.indexOf(probe.sender)].locator('#chatInput');
    const actions = [];
    const filled = await recordAction(actions, 'fill', reference, () => input.fill(probe.messageId, { timeout: waitMs }));
    const receipts = rendererReceipts(pages, probe, reference, filled);
    if (filled) {
        await recordAction(actions, 'submit', reference, () => input.press('Enter', { timeout: waitMs }));
    } else {
        actions.push({ action: 'submit', result: 'not-attempted' });
    }
    return { ...probe, actions, receipts };
}

export function nativeChatReport(stdout, stage, probes) {
    const actions = [];
    const receipts = new Map();
    const expected = new Set(probes.map(probe => probe.messageId));
    for (const line of stdout.split('\n')) {
        if (!line.startsWith('{"androidRecoveryChat')) continue;
        try {
            const { androidRecoveryChatAction, androidRecoveryChatReceipt, messageId, ...details } = JSON.parse(line);
            if (androidRecoveryChatAction === stage) actions.push({ messageId, ...details });
            if (androidRecoveryChatReceipt === stage && expected.has(messageId)) receipts.set(messageId, details);
        } catch (error) {
            if (!(error instanceof SyntaxError)) throw error;
        }
    }
    return { actions, receipts };
}

export function chatPassed(probe) {
    return probe.actions.every(action => action.result === 'pass') &&
        probe.recipients.every(receipt => receipt.result === 'observed');
}
