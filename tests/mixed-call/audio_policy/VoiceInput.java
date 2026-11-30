import android.content.Context;
import android.media.AudioAttributes;
import android.media.AudioDeviceInfo;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecordingConfiguration;
import android.media.AudioRecord;
import android.media.AudioTrack;
import android.media.MediaRecorder;
import android.media.audiopolicy.AudioMix;
import android.media.audiopolicy.AudioMixingRule;
import android.media.audiopolicy.AudioPolicy;
import android.os.Looper;
import android.os.Process;
import android.os.SystemClock;
import org.json.JSONArray;
import org.json.JSONObject;
import java.util.Base64;
import java.nio.file.Files;
import java.nio.file.Path;

/** Runs as com.android.shell on the disposable emulator, in its own process. */
public final class VoiceInput {
    private static final int PRESET = MediaRecorder.AudioSource.VOICE_COMMUNICATION;
    private static final int RATE = 48000;

    public static void main(String[] args) throws Exception {
        if (Process.myUid() != 2000 || args.length < 2) throw new IllegalArgumentException("Expected shell UID, command and target package");
        Looper.prepareMainLooper();
        // app_process has no Activity. Obtain a shell-attributed framework context.
        Class<?> thread = Class.forName("android.app.ActivityThread");
        Context system = (Context) thread.getMethod("getSystemContext").invoke(thread.getMethod("systemMain").invoke(null));
        Context shell = system.createPackageContext("com.android.shell", 0);
        AudioManager audio = shell.getSystemService(AudioManager.class);
        int uid = shell.getPackageManager().getApplicationInfo(args[1], 0).uid;
        boolean calibration = ("calibrate".equals(args[0]) || "tone".equals(args[0])) && "com.android.shell".equals(args[1]) && uid == Process.myUid();
        if (!calibration && uid < 10000) throw new IllegalArgumentException("Target must be an installed test client");
        JSONObject receipt = new JSONObject().put("source", "framework-audiopolicy-remote-submix")
                .put("applicationId", args[1]).put("uid", uid).put("capturePreset", "VOICE_COMMUNICATION");
        if ("status".equals(args[0]) && args.length == 2) {
            JSONArray recordings = new JSONArray();
            boolean routed = true;
            for (AudioRecordingConfiguration config : audio.getActiveRecordingConfigurations()) {
                if (config.getClientUid() != uid || config.getClientAudioSource() != PRESET) continue;
                AudioDeviceInfo device = config.getAudioDevice();
                int type = device == null ? AudioDeviceInfo.TYPE_UNKNOWN : device.getType();
                boolean silenced = config.isClientSilenced();
                recordings.put(new JSONObject().put("deviceType", type).put("sessionId", config.getClientAudioSessionId())
                        .put("rateHz", config.getClientFormat().getSampleRate()).put("silenced", silenced));
                if (type != AudioDeviceInfo.TYPE_REMOTE_SUBMIX || silenced) routed = false;
            }
            receipt.put("recordings", recordings).put("passed", routed && recordings.length() > 0);
            System.out.println(receipt);
        } else if (calibration && "tone".equals(args[0]) && args.length == 2) {
            playCalibration();
        } else if (("playback".equals(args[0]) || calibration) && args.length == 3) {
            capturePlayback(shell, audio, uid, Path.of(args[2]));
        } else if ("start".equals(args[0]) && args.length == 4) {
            byte[] speech = Files.readAllBytes(Path.of(args[2]));
            if (speech.length < RATE * 2 || speech.length % 2 != 0) throw new IllegalArgumentException("Expected mono 48 kHz signed 16-bit little-endian speech");
            inject(shell, audio, uid, speech, Path.of(args[3]), receipt);
        } else {
            throw new IllegalArgumentException("Expected status package or start package pcm stop-file");
        }
        System.exit(0);
    }

    private static void playCalibration() throws Exception {
        short[] signal = new short[9 * 8000];
        // Leave 600 ms of silence at each boundary for AudioTrack and capture latency.
        for (int i = 0; i < signal.length; i++) {
            int third = i / 24000;
            int within = i % 24000;
            if (within < 4800 || within >= 19200) continue;
            double phase = 2 * Math.PI * i / 8000;
            signal[i] = (short) (5000 * (Math.sin(phase * (350 + 40 * third))
                    + (third == 2 ? Math.sin(phase * 470) : 0)));
        }
        AudioTrack track = new AudioTrack.Builder().setAudioAttributes(new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                .setAudioFormat(new AudioFormat.Builder().setSampleRate(8000).setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
                .setTransferMode(AudioTrack.MODE_STATIC).setBufferSizeInBytes(2 * signal.length).build();
        try {
            if (track.write(signal, 0, signal.length) != signal.length) throw new IllegalStateException("Calibration tone write failed");
            long start = System.currentTimeMillis();
            track.play();
            SystemClock.sleep(9200);
            if (track.getPlaybackHeadPosition() < signal.length) throw new IllegalStateException("Calibration playback incomplete");
            System.out.println(start);
        } finally {
            track.release();
        }
    }

    private static void capturePlayback(Context shell, AudioManager audio, int uid, Path stop) throws Exception {
        AudioMixingRule rules = new AudioMixingRule.Builder()
                .addRule(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION).build(),
                        AudioMixingRule.RULE_MATCH_ATTRIBUTE_USAGE)
                .addMixRule(AudioMixingRule.RULE_MATCH_UID, uid).build();
        AudioFormat format = new AudioFormat.Builder().setSampleRate(8000).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build();
        AudioMix mix = new AudioMix.Builder(rules).setFormat(format)
                .setRouteFlags(AudioMix.ROUTE_FLAG_LOOP_BACK | AudioMix.ROUTE_FLAG_RENDER).build();
        AudioPolicy policy = new AudioPolicy.Builder(shell).addMix(mix).build();
        if (audio.registerAudioPolicy(policy) != AudioManager.SUCCESS) throw new IllegalStateException("Playback mix registration failed");
        AudioRecord sink = null;
        try {
            sink = policy.createAudioRecordSink(mix);
            if (sink == null || sink.getState() != AudioRecord.STATE_INITIALIZED || sink.getSampleRate() != 8000
                    || sink.getChannelCount() != 1 || sink.getAudioFormat() != AudioFormat.ENCODING_PCM_16BIT)
                throw new IllegalStateException("Expected 8 kHz mono playback mix");
            sink.startRecording();
            if (sink.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) throw new IllegalStateException("Playback recorder failed");
            // Anchor read completions to a monotonic clock. Ship only the actual PCM returned.
            long start = SystemClock.elapsedRealtimeNanos();
            long wall = System.currentTimeMillis();
            System.out.println("READY " + wall + " " + uid);
            byte[] block = new byte[6400]; // Four independent 100 ms tone windows per blocking read.
            while (!Files.exists(stop)) {
                if (SystemClock.elapsedRealtimeNanos() - start > 180_000_000_000L) throw new IllegalStateException("Playback capture expired");
                int count = sink.read(block, 0, block.length, AudioRecord.READ_BLOCKING);
                long end = wall + (SystemClock.elapsedRealtimeNanos() - start) / 1_000_000;
                if (count != block.length) throw new IllegalStateException("Short playback block: " + count);
                System.out.println("PCM " + end + " " + Base64.getEncoder().encodeToString(block));
            }
        } finally {
            if (sink != null) sink.release();
            audio.unregisterAudioPolicy(policy);
        }
        System.out.println("DONE");
    }

    private static void inject(Context shell, AudioManager audio, int uid, byte[] speech, Path stop, JSONObject receipt) throws Exception {
        AudioMixingRule rules = new AudioMixingRule.Builder().setTargetMixRole(AudioMixingRule.MIX_ROLE_INJECTOR)
                .addRule(new AudioAttributes.Builder().setCapturePreset(PRESET).build(), AudioMixingRule.RULE_MATCH_ATTRIBUTE_CAPTURE_PRESET)
                .addMixRule(AudioMixingRule.RULE_MATCH_UID, uid).build();
        AudioFormat format = new AudioFormat.Builder().setSampleRate(RATE).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build();
        AudioMix mix = new AudioMix.Builder(rules).setRouteFlags(AudioMix.ROUTE_FLAG_LOOP_BACK).setFormat(format).build();
        AudioPolicy policy = new AudioPolicy.Builder(shell).addMix(mix).build();
        if (audio.registerAudioPolicy(policy) != AudioManager.SUCCESS) throw new IllegalStateException("Failed to register input policy");
        AudioTrack source = null;
        try {
            source = policy.createAudioTrackSource(mix);
            if (source == null || source.getState() != AudioTrack.STATE_INITIALIZED) throw new IllegalStateException("Uninitialised source");
            source.play();
            System.out.println(receipt.put("stage", "android-input-registered").put("rateHz", RATE));
            long expires = SystemClock.elapsedRealtime() + 25 * 60_000L;
            int offset = 0;
            while (!Files.exists(stop)) {
                if (SystemClock.elapsedRealtime() > expires) throw new IllegalStateException("Input fixture expired");
                int count = source.write(speech, offset, Math.min(1920, speech.length - offset), AudioTrack.WRITE_NON_BLOCKING);
                if (count < 0) throw new IllegalStateException("Input write failed: " + count);
                offset = (offset + count) % speech.length;
                if (count == 0) SystemClock.sleep(4);
            }
        } finally {
            if (source != null) source.release();
            audio.unregisterAudioPolicy(policy);
            System.out.println(receipt.put("stage", "android-input-unregistered"));
        }
    }
}
