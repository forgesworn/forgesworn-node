"""Write comparable, identity-free media observations from ordinary five-caller logs."""
import argparse
import json
import re
from pathlib import Path


def summary(path):
    events = []
    text = path.read_text()
    speech = re.search(r"^Virtual Android speech input SHA-256: ([a-f0-9]{64})$", text, re.MULTILINE)
    for line in text.splitlines():
        if line.startswith("{"):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
    stages = {event["stage"]: event for event in events if "stage" in event}
    media = stages.get("first-cut/receiver-media", {})
    output = media.get("androidOutput", {})
    paths = dict(media.get("paths", {}))
    for name, audio in output.get("paths", {}).items():
        paths[name] = {"audio": audio, "video": media.get("androidVideo", {}).get(name, {})}
    checkpoint = next((r for r in events if "androidDecodedFrameAdvances" in r), {})
    native_names = {"keeper": "Keeper", "desktop": "Caller 1", "guest-2": "Caller 2", "guest-3": "Caller 3"}
    rows = {}
    for name, measurements in sorted(paths.items()):
        receiver, sender = name.split("<-")
        audio, video = measurements["audio"], measurements["video"]
        checkpoint_ms = (checkpoint.get("firstObservedAtNativeCheckpointMs", {}).get(native_names[sender])
                         if receiver == "android" else None)
        rows[name] = [audio.get("beforeCutMs"), audio.get("firstAfterReturnMs"),
                      audio.get("longestObservationGapMs"), video.get("firstAfterReturnMs"), checkpoint_ms,
                      video.get("longestObservationGapMs"), audio.get("peakWindowDbfs")]
    first = stages.get("first-cut/first-media", {})
    timeline = first.get("events", [])
    desktop_session = next((row for row in first.get("sessionResponsesMs", []) if row["index"] == 1), {})
    connected = {}
    for event in timeline:
        if (event.get("index") == 1 and event.get("event") == "connectionstatechange"
                and event.get("connection") == "connected" and event["ms"] >= 0):
            peer = {"0": "keeper", "2": "guest-2", "3": "guest-3", "android": "android"}.get(str(event.get("peer")))
            if peer:
                connected.setdefault(peer, event["ms"])
    return {
        "log": path.name,
        "desktopWeb": stages.get("shipped-desktop", {}).get("version"),
        "android": stages.get("android-package", {}).get("version"),
        "sha256": {
            "desktopZip": stages.get("shipped-desktop", {}).get("archiveSha256"),
            "webTree": stages.get("shipped-web", {}).get("sha256"),
            "androidApk": stages.get("android-package", {}).get("sha256"),
            "nodeAdapter": stages.get("adapter-package", {}).get("sha256"),
            "linkRelay": stages.get("link-relay-executable", {}).get("sha256"),
            "emulatorMicrophoneWav": speech[1] if speech else None,
        },
        "interruptionMs": stages.get("first-cut/restored", {}).get("interruptionMs"),
        "completeRoomMs": stages.get("first-cut/timing", {}).get("recoveryMs"),
        "roomCheck": stages.get("done", {}).get("result"),
        "failure": stages.get("fixture-failed", {}).get("reason"),
        "positiveAndroidFrameCheckpoint": stages.get("first-cut/android-receive", {}).get("result"),
        "browserDesktopChat": stages.get("first-cut/chat", {}).get("result"),
        "androidChatMessages": next((r["received"] for r in events if r.get("androidRecoveryChat") == "first-cut"), None),
        "unaffectedRoomSocketCloses": sum(event.get("event") == "room-socket-close" and event.get("index") in (0, 2, 3)
                                          for event in timeline) if first else None,
        "desktopSignedAccessMs": desktop_session.get("access"),
        "desktopCredentialsMs": desktop_session.get("credentials"),
        "desktopFirstConnectedMs": connected,
        "rendererSampling": media.get("sampling"),
        "nativeSpeaker": {k: output[k] for k in ("source", "periodMs", "startRoundTripMs", "stopRoundTripMs",
                                                  "durationMs", "audioEndMinusStopMs") if k in output},
        "nativeFrameReadingGapsMs": {k: v.get("longestReadingGapMs") for k, v in media.get("androidVideo", {}).items()},
        "paths": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", nargs="+", type=Path)
    args = parser.parse_args()
    result = {
        "pathColumns": ["lastPositiveAudioBeforeCutMs", "firstPositiveAudioAfterReturnMs",
                        "longestPositiveAudioObservationGapMs", "firstDecodedVideoAfterReturnMs",
                        "firstLaterNativeFrameCheckpointAfterReturnMs", "longestVideoObservationGapMs",
                        "peakRendererWindowDbfs"],
        "runs": [summary(path) for path in args.log],
    }
    print(json.dumps(result, indent=2))
