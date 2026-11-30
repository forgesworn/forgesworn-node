import android.content.Context;
import android.media.AudioAttributes;
import android.media.AudioDeviceInfo;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecordingConfiguration;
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
        if (uid < 10000) throw new IllegalArgumentException("Target must be an installed test client");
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
        } else if ("start".equals(args[0]) && args.length == 4) {
            byte[] speech = Files.readAllBytes(Path.of(args[2]));
            if (speech.length < RATE * 2 || speech.length % 2 != 0) throw new IllegalArgumentException("Expected mono 48 kHz signed 16-bit little-endian speech");
            inject(shell, audio, uid, speech, Path.of(args[3]), receipt);
        } else {
            throw new IllegalArgumentException("Expected status package or start package pcm stop-file");
        }
        System.exit(0);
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
