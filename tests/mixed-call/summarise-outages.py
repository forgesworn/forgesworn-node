"""Write comparable, identity-free media and chat observations from ordinary five-caller logs."""
import argparse
import json
import math
import re
from pathlib import Path


def last_positive_bounds(audio, window, outage):
    """Bracket the last observed signal relative to restoration from retained samples."""
    positives = [i for i, count in enumerate(audio.get("positivePerThird") or []) if count]
    if not positives:
        return None
    i = positives[-1]
    lower = i * window / 3 - outage
    upper = (i + 1) * window / 3 - outage
    # The trailing interval from the last signal to the end cannot be longer
    # than the maximum interval reported across this path.
    if audio.get("longestObservationGapMs") is not None:
        lower = max(lower, window - outage - audio["longestObservationGapMs"])
    if audio.get("firstAfterReturnMs") is not None:
        lower = max(lower, audio["firstAfterReturnMs"])
    else:
        upper = min(upper, 0)
    return [math.floor(lower), math.ceil(upper)]


def direction_counts(rows, thirds, transport):
    audible = {name for name, row in rows.items() if row[0] is not None and row[1] is not None}
    android_sends = {name for name in rows if name.endswith("<-android")}
    android_receives = {name for name in rows if name.startswith("android<-")}
    healthy_android = android_sends - {"desktop<-android"}
    return {
        "decodedFrameAdvance": sum(row[3] is not None for row in rows.values()),
        "audioBeforeCutAndAfterReturn": len(audible),
        "audioWithPassingSpeakerTransportWhereRelevant": len(audible if transport["passed"] else audible - android_receives),
        "androidUplinkWithPreAndPostAudio": len(audible & android_sends),
        "androidUplinkWithSignalInFinalThird": sum(bool(thirds[k] and thirds[k][-1]) for k in android_sends),
        "unaffectedAndroidUplinkWithSignalEveryThird": sum(bool(thirds[k] and all(thirds[k])) for k in healthy_android),
        "nativeSpeakerWithPreAndPostTone": len(audible & android_receives),
    }


def summary(path):
    events = []
    text = path.read_text()
    multiplier = re.search(r"^Verified guest emulated audio HAL period multiplier ([0-9]+)$", text, re.MULTILINE)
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
    desktop = stages.get("shipped-desktop") or stages.get("candidate-desktop", {})
    web = stages.get("shipped-web") or stages.get("candidate-web", {})
    media = stages.get("first-cut/receiver-media", {})
    restored = stages.get("first-cut/restored", {})
    playback = media.get("androidOutput", {})
    output = playback.get("virtualSpeaker", playback)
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
                      video.get("longestObservationGapMs"), audio.get("peakWindowDbfs"),
                      audio.get("longestQuietSampleSpanMs"), audio.get("quietSamples"), audio.get("missingSamples")]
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
    speaker = {k: output[k] for k in ("source", "periodMs", "startRoundTripMs", "stopRoundTripMs",
                                        "durationMs", "readEndTimingMarginMs", "audioEndMinusStopMs") if k in output}
    if speaker.get("periodMs") is not None and "audioEndMinusStopMs" in speaker:
        uncertainty = speaker.get("readEndTimingMarginMs")
        if uncertainty is None:
            uncertainty = speaker["periodMs"] + (speaker.get("startRoundTripMs", 0) + speaker.get("stopRoundTripMs", 0)) / 2
        speaker["endpointToleranceMs"] = uncertainty
        delta = speaker["audioEndMinusStopMs"]
        speaker["endpointWithinTolerance"] = delta is not None and abs(delta) <= uncertainty
    window = (output.get("transport") or {}).get("requestedWindowMs")
    outage = restored.get("interruptionMs")
    last_android_signal = {}
    if window is not None and outage is not None:
        for name, data in paths.items():
            if name.endswith("<-android"):
                bounds = last_positive_bounds(data["audio"], window, outage)
                if bounds is not None:
                    last_android_signal[name] = bounds
    transport = output.get("transport")
    thirds = {name: path["audio"].get("positivePerThird") for name, path in sorted(paths.items())}
    manifest = stages.get("fixture-room", {})
    selection = manifest.get("androidInput") or media.get("androidInput")
    input_report = {}
    if selection:
        speech_source = stages.get("android-input-speech", {})
        routes = {}
        for stage, event in stages.items():
            if not stage.endswith("/android-input"):
                continue
            route = {k: event[k] for k in ("source", "applicationId", "capturePreset", "passed", "reason") if k in event}
            route["recordings"] = [{k: row[k] for k in ("deviceType", "rateHz", "silenced") if k in row}
                                   for row in event.get("recordings", [])]
            routes[stage.split("/")[0]] = route
        input_report = {"androidInput": {
            "selection": selection,
            "source": {k: speech_source[k] for k in ("source", "speakerSource", "virtualSpeakerSource", "consoleSpeakerDiagnostic",
                                                     "rateHz", "channels", "pcmSha256")
                       if k in speech_source},
            "routes": routes,
        }}
    if manifest.get("emulatorGpuRequested") is not None:
        input_report["emulatorGpuRequested"] = manifest["emulatorGpuRequested"]
    if "android-gpu" in stages:
        input_report["emulatorGpu"] = {k: v for k, v in stages["android-gpu"].items() if k != "stage"}
    if manifest.get("virtualSpeakerSource") is not None:
        input_report["virtualSpeakerSource"] = manifest["virtualSpeakerSource"]
    if "consoleSpeakerDiagnostic" in manifest:
        input_report["consoleSpeakerDiagnostic"] = manifest["consoleSpeakerDiagnostic"]
    if "first-cut/listener-readiness" in stages:
        input_report["desktopListenerReadiness"] = {k: v for k, v in stages["first-cut/listener-readiness"].items()
                                                    if k not in ("stage", "elapsedMs")}
    if "interruptionBoundsMs" in restored:
        input_report["interruptionBoundsMs"] = restored["interruptionBoundsMs"]
    stages_timed = {stage.removesuffix("/reconnect-stages"): {k: v for k, v in event.items()
                    if k not in ("stage", "elapsedMs")} for stage, event in stages.items()
                    if stage.endswith("/reconnect-stages")}
    if stages_timed:
        input_report["reconnectStages"] = stages_timed
    for stage, event in stages.items():
        if not stage.startswith("handoff-"):
            continue
        checkpoint, _, observation = stage.partition("/")
        if observation not in {"timing", "console-speaker", "android-speaker", "android-microphone", "app-egress", "android-chat", "android-receive"}:
            continue
        input_report.setdefault("handoffCheckpoints", {}).setdefault(checkpoint, {})[observation] = {
            k: v for k, v in event.items() if k not in ("stage", "elapsedMs")}
    if "virtualSpeaker" in playback:
        input_report["guestPlayback"] = {k: playback.get(k) for k in ("source", "transport", "paths")}
        endpoint = output
        input_report["virtualSpeaker"] = endpoint.copy()
        input_report["virtualSpeaker"]["passed"] = media.get("virtualSpeakerPassed")
    if "consoleSpeaker" in playback:
        input_report["consoleSpeaker"] = playback["consoleSpeaker"]
    for stage, key in (("android-speaker-calibration", "calibration"), ("healthy-five/android-speaker-preflight", "preflight")):
        if stage in stages:
            input_report[key] = {k: v for k, v in stages[stage].items() if k not in ("stage", "elapsedMs")}
    if "waveforms" in media:
        input_report["waveformCompleteness"] = media["waveforms"]
    observer = stages.get("first-cut/android-audio-input")
    if observer:
        input_report["androidAudioInputObserver"] = {k: v for k, v in observer.items() if k not in {"stage", "elapsedMs"}}
    return {
        **input_report,
        "log": path.name,
        "desktopWeb": desktop.get("version"),
        "clientSelection": desktop.get("stage", "").removesuffix("-desktop") or None,
        "driverRevision": stages.get("fixture-room", {}).get("driverRevision"),
        "android": stages.get("android-package", {}).get("version"),
        "sha256": {
            "desktopZip": desktop.get("archiveSha256"),
            "webTree": web.get("sha256"),
            "androidApk": stages.get("android-package", {}).get("sha256"),
            "nodeAdapter": stages.get("adapter-package", {}).get("sha256"),
            "linkRelay": stages.get("link-relay-executable", {}).get("sha256"),
            "emulatorMicrophoneWav": speech[1] if speech else None,
        },
        "interruptionMs": outage,
        "completeRoomMs": stages.get("first-cut/timing", {}).get("recoveryMs"),
        "twoRoomWindowsPassed": stages.get("first-cut/timing", {}).get("recovered"),
        "roomCheck": stages.get("done", {}).get("result"),
        "failure": stages.get("fixture-failed", {}).get("reason"),
        "positiveAndroidFrameCheckpoint": stages.get("first-cut/android-receive", {}).get("result"),
        "browserDesktopChat": stages.get("first-cut/chat", {}).get("result"),
        "chatSenderChecks": {k: stages["first-cut/chat"][k] for k in ("desktopChat", "keeperChat")
                             if k in stages.get("first-cut/chat", {})},
        "androidChatMessages": next((r["received"] for r in events if r.get("androidRecoveryChat") == "first-cut"), None),
        "recoveryChat": {stage.removesuffix("/chat-probes"): {k: event[k] for k in ("probes", "androidActions")}
                         for stage, event in stages.items() if stage.endswith("/chat-probes")},
        "unaffectedRoomSocketCloses": sum(event.get("event") == "room-socket-close" and event.get("index") in (0, 2, 3)
                                          for event in timeline) if first else None,
        "desktopSignedAccessMs": desktop_session.get("access"),
        "desktopCredentialsMs": desktop_session.get("credentials"),
        "desktopFirstConnectedMs": connected,
        "rendererSampling": media.get("sampling"),
        "nativeSpeaker": speaker,
        "nativeSpeakerTransport": transport,
        "measuredDirections": direction_counts(rows, thirds, transport) if transport is not None else None,
        "lastAndroidPositiveBoundsAfterReturnMs": last_android_signal,
        "androidTransportEvents": [{"ms": e["ms"], "state": e["value"], "link": e["nativeLink"]}
                                   for e in stages.get("first-cut/android-repair", {}).get("events", [])
                                   if e.get("event") == "transport"],
        "audioPositivesByThird": thirds,
        "androidHalPeriodMultiplier": int(multiplier[1]) if multiplier else None,
        "nativeToneWindows": {name: {"analysed": data["analysedWindows"], "detected": data["detectedWindows"]}
                              for name, data in output.get("paths", {}).items()},
        "nativeFrameReadingGapsMs": {k: v.get("longestReadingGapMs") for k, v in media.get("androidVideo", {}).items()},
        "paths": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", nargs="+", type=Path)
    parser.add_argument("--excluded-log", action="append", default=[], type=Path,
                        help="Retain a short record of a pilot or unsuccessful setup outside the counted series")
    args = parser.parse_args()
    result = {
        "pathColumns": ["lastPositiveAudioBeforeCutMs", "firstPositiveAudioAfterReturnMs",
                        "longestPositiveAudioObservationGapMs", "firstDecodedVideoAfterReturnMs",
                        "firstLaterNativeFrameCheckpointAfterReturnMs", "longestVideoObservationGapMs",
                        "peakRendererWindowDbfs", "longestRendererQuietSampleSpanMs", "rendererQuietSamples",
                        "rendererMissingSamples"],
        "runs": [summary(path) for path in args.log],
    }
    if args.excluded_log:
        result["excludedAttempts"] = []
        for path in args.excluded_log:
            run = summary(path)
            result["excludedAttempts"].append({
                "log": path.name, "desktopWeb": run["desktopWeb"], "webTree": run["sha256"]["webTree"],
                "interruptionMs": run["interruptionMs"], "completeRoomMs": run["completeRoomMs"],
                "roomCheck": run["roomCheck"], "failure": run["failure"],
                "directionsWithPreAndPostAudio": sum(v[0] is not None and v[1] is not None for v in run["paths"].values()),
            })
    print(json.dumps(result, indent=2))
