import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { mkdir, mkdtemp, rm, writeFile, appendFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { test } from 'node:test';
import { recordAndroidOutput } from './mixed-call/android-output.mjs';

test('reads a bounded local virtual speaker interval and decodes the caller tone', async t => {
    if (spawnSync('ffmpeg', ['-version']).status !== 0) return t.skip('ffmpeg required');
    const name = 'fsn-mixed-' + randomBytes(6).toString('hex');
    const root = '/tmp/' + name;
    const lab = await mkdtemp(join(tmpdir(), 'fsn-local-speaker-'));
    await mkdir(root, {mode: 0o700});
    try {
        const wave = join(root, 'output.wav');
        await writeFile(wave, Buffer.alloc(44));
        const finish = await recordAndroidOutput({ CALL_LOCAL_EMULATOR: '1', CALL_AVD: name,
            CALL_LAB: lab, CALL_SERIAL: 'emulator-test', CALL_ANDROID_INPUT: 'wav' });
        const pcm = Buffer.alloc(44100 * 4);
        for (let i = 0; i < 44100; i++) {
            const value = Math.round(2000 * Math.sin(2 * Math.PI * 350 * i / 44100));
            pcm.writeInt16LE(value, i * 4);
            pcm.writeInt16LE(value, i * 4 + 2);
        }
        const at = Date.now();
        await appendFile(wave, pcm);
        const result = await finish(at, at, at + 1100);
        assert.equal(result.source, 'virtual-speaker-wav');
        assert.equal(result.durationMs, 1000);
        assert(result.paths['android<-keeper'].detectedWindows > 0);
        assert.equal(result.transport.passed, false, 'instantaneous writes cannot qualify for wall-clock timing');
    } finally {
        await rm(root, {recursive: true});
        await rm(lab, {recursive: true});
    }
});
