from pathlib import Path
from xml.etree import ElementTree as xml
from shlex import quote
from sys import argv
from time import monotonic, sleep, time_ns
import json
import os
import re
import subprocess
from urllib.parse import urlsplit

LAB = Path(os.environ["CALL_LAB"])
ADB = [str(LAB / "remote-adb"), "-s", os.environ["CALL_SERIAL"]]

def adb(*args: str, timeout=15):
    return subprocess.check_output(ADB + list(args), text=True, stderr=subprocess.STDOUT, timeout=timeout)

def fields():
    adb("shell", "uiautomator", "dump", "/data/local/tmp/fsn-qa/screen.xml")
    data = adb("exec-out", "cat", "/data/local/tmp/fsn-qa/screen.xml")
    return list(xml.fromstring(data).iter("node"))

def label(node):
    return node.get("text") or node.get("content-desc") or ""

def wait_for(predicate, seconds=22):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        try:
            last = fields()
        except (subprocess.SubprocessError, xml.ParseError):
            sleep(0.25)
            continue
        for node in last:
            if predicate(node):
                return node
    raise RuntimeError("Expected native control unavailable")

def tap(node):
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", node.get("bounds")))
    adb("shell", "input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))

def exact(name, seconds=22):
    return wait_for(lambda node: label(node) == name, seconds)

expected_senders = {"Keeper", "Caller 1", "Caller 2", "Caller 3"}

def open_connections():
    for attempt in range(7):
        nodes = fields()
        return_to_call = next((node for node in nodes if label(node) == "Return"), None)
        if return_to_call is not None:
            tap(return_to_call)
            continue
        more = next((node for node in nodes if label(node) == "More call options"), None)
        if more is not None:
            tap(more)
            break
        tap_x, tap_y = map(int, re.findall(r"(\d+)x(\d+)", adb("shell", "wm", "size"))[-1])
        adb("shell", "input", "tap", str(tap_x // 2), str(tap_y // 2))
    tap(wait_for(lambda node: label(node).startswith("Connection details"), seconds=12))


def read_visible():
    result = {}
    names = [label(node) for node in fields() if label(node)]
    for i, name in enumerate(names[:-1]):
        if name not in expected_senders or not names[i + 1].startswith("Device 1 · connected"):
            continue
        values = names[i + 2:i + 5]
        if not any(all(term in value for term in ("TURN relay", "TLS", "other end also uses a relay"))
                   for value in values):
            continue
        frames = next((re.search(r"(\d+) frames decoded", value) for value in values
                       if "frames decoded" in value), None)
        if frames:
            result[name] = int(frames[1])
    return result

def recovery_chat(stage, reference_arg, desktop, keeper, reply):
    if stage not in {"first-cut", "expiry-cut", "certificate-rotation", "handoff-mobile", "handoff-wifi", "handoff-wifi-only"}:
        raise ValueError("Unknown recovery checkpoint")
    messages = {desktop, keeper}
    if len(messages | {reply}) != 3 or not all(re.fullmatch(r"qa-chat-[a-f0-9-]{36}", m) for m in messages | {reply}):
        raise ValueError("Expected three distinct recovery chat probes")
    reference = int(reference_arg)

    def elapsed():
        return time_ns() // 1_000_000 - reference

    def report_action(action, operation, message_id=None, attempted=True):
        started = elapsed()
        result = "pass"
        if attempted:
            try:
                if operation() is False:
                    result = "no-control"
            except (subprocess.TimeoutExpired, TimeoutError):
                result = "timeout"
            except (subprocess.SubprocessError, xml.ParseError, OSError, RuntimeError):
                result = "failed"
        else:
            result = "not-attempted"
        event = {"androidRecoveryChatAction": stage, "action": action, "result": result,
                 "startedAfterReferenceMs": started, "finishedAfterReferenceMs": elapsed()}
        if message_id is not None:
            event["messageId"] = message_id
        print(json.dumps(event), flush=True)
        return result in {"pass", "no-control"}

    def text_field(node):
        return node.get("class") == "android.widget.EditText"

    def composer(node):
        return text_field(node) and node.get("enabled") == "true"

    observed = set()
    read_chat = False
    receipt_composer = None

    def receipt(message_id, result, observed_at=None):
        print(json.dumps({"androidRecoveryChatReceipt": stage, "messageId": message_id,
                          "result": result, "firstObservedAfterReferenceMs": observed_at}), flush=True)

    def read_recovery_chat():
        nonlocal read_chat, receipt_composer
        deadline = monotonic() + 36
        while monotonic() < deadline:
            try:
                nodes = fields()
            except (subprocess.SubprocessError, xml.ParseError):
                sleep(0.25)
                continue
            observed_at = elapsed()
            labels = {label(node) for node in nodes}
            if any(text_field(node) for node in nodes):
                read_chat = True
                bubbles = {label(node) for node in nodes if not text_field(node)}
                for message in sorted((messages & bubbles) - observed):
                    receipt(message, "observed", observed_at)
                    observed.add(message)
                if observed == messages:
                    receipt_composer = next((node for node in nodes if composer(node)), None)
                    return
                adb("shell", "input", "swipe", "530", "1580", "530", "1080", "300")
                continue
            chat = next((node for node in nodes if label(node) in {"Chat", "Show chat"}), None)
            room = next((node for node in nodes if label(node) == "Disposable call qualification"), None)
            if chat is not None:
                tap(chat)
            elif room is not None and "Chats" in labels:
                tap(room)
            else:
                adb("shell", "input", "tap", "530", "1050")
        raise TimeoutError("Android did not display both post-interruption chat messages")

    def focus_composer():
        # No UI action intervenes after the snapshot that contained both receipts.
        tap(receipt_composer if receipt_composer is not None else wait_for(composer, seconds=12))

    def return_to_call():
        # Avoid leaving or rejoining the active call.
        back = next((node for node in fields() if label(node) in {"Return", "Return to call"}), None)
        if back is None:
            return False
        tap(back)

    try:
        received = report_action("read-receipts", read_recovery_chat)
        for message in sorted(messages - observed):
            receipt(message, "not-observed" if read_chat else "unavailable")
        print(json.dumps({"androidRecoveryChat": stage, "received": len(observed)}), flush=True)

        # Probe the outbound path even when an inbound receipt was missing.
        focused = report_action("focus-input", focus_composer, reply)
        filled = report_action("fill", lambda: adb("shell", "input", "text", reply), reply, attempted=focused)
        sent = report_action("submit", lambda: tap(wait_for(
            lambda node: label(node) in {"Send", "Send message"} and node.get("enabled") == "true",
            seconds=12)), reply, attempted=filled)
    finally:
        returned = report_action("return-to-call", return_to_call)
    if not (received and sent and returned):
        raise RuntimeError("Android recovery chat checkpoint incomplete")


assert adb("emu", "avd", "name").splitlines()[0] == os.environ["CALL_AVD"]
operation = argv[1]
if operation == "framework-input-status":
    print(adb("shell", "su", "2000", "env", "CLASSPATH=/data/local/tmp/fsn-qa/voice-input.jar",
              "app_process", "/", "VoiceInput", "status", "dev.forgesworn.kithmoot").strip())
elif operation == "ask":
    fragment = urlsplit((LAB / "android-invite.txt").read_text()).fragment
    assert fragment
    address = "https://kithmoot.forgesworn.dev/j/#" + fragment
    adb("shell", "am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", quote(address),
        "-n", "dev.forgesworn.kithmoot/.MainActivity")
    # Compose may put the text on a child of the actual button.
    def button(nodes, caption):
        return next((n for n in nodes if n.get("clickable") == "true" and n.get("enabled") == "true"
                     and any(label(child) == caption for child in n.iter("node"))), None)

    deadline = monotonic() + 25
    attempts = {"Ask to join": 0, "Request to join": 0}
    known = {"Ask to join", "Request to join", "Cancel request", "Waiting to be let in",
             "Sending your request", "Review and retry", "Not now", "Send message", "Back to chats",
             "Your request reached a relay. Waiting for the host to approve this device.",
             "Your request reached a relay. Waiting for a member who can admit guests."}
    previous = None
    while monotonic() < deadline:
        nodes = fields()
        visible = known.intersection(label(n) for n in nodes)
        if previous != visible:
            print(json.dumps({"androidAdmissionControls": sorted(visible)}), flush=True)
            previous = visible
        if any(attempts.values()) and (visible - {"Ask to join", "Request to join", "Review and retry"}):
            print(json.dumps({"android": "admission interface advanced", "attempts": attempts}), flush=True)
            break
        caption = next((c for c in attempts if c in visible and attempts[c] < 2 and button(nodes, c) is not None), None)
        if caption:
            tap(button(nodes, caption))
            attempts[caption] += 1
            sleep(0.6)
    else:
        raise RuntimeError("Native admission interface did not confirm an enabled join action")
elif operation == "chat":
    target=wait_for(lambda n: label(n) in {"Keeper test message", "Not now"},seconds=35)
    if label(target) == "Not now":
        tap(target)
        exact("Keeper test message",seconds=22)
    target = wait_for(lambda node: node.get("class") == "android.widget.EditText" and node.get("enabled") == "true")
    tap(target)
    adb("shell", "input", "text", "Android%stest%sreply")
    tap(wait_for(lambda node: label(node) in {"Send", "Send message"}))
    print(json.dumps({"android": "received and sent chat"}))
elif operation == "call":
    acquired = False
    started = monotonic()
    last_action = 0
    known = {"Back to chats", "Chats", "Chat", "Open chat", "Call", "Return", "Ask to join",
             "Answer", "Join", "Join call", "Start call", "More call options", "Leave call",
             "Camera", "Mute", "Unmute", "Send message", "More for this room", "Done",
             "Not now", "Know when someone writes", "Message privacy"}
    previous_controls = set()
    while monotonic() < started + 80:
        nodes = fields()
        labels = [label(n) for n in nodes if label(n)]
        available = known.intersection(labels)
        if available != previous_controls:
            print(json.dumps({"androidCallControls": sorted(available)}), flush=True)
            previous_controls = available
        def choose(*values):
            return next((n for value in values for n in nodes if n.get("enabled")=="true" and label(n)==value), None)
        dismiss = choose("Not now","Done") if "Message privacy" in labels or "Know when someone writes" in labels else None
        if dismiss is not None:
            tap(dismiss)
            continue
        camera = choose("Camera","Turn camera on","Enable camera")
        if camera is not None and any("leave" in l.lower() or "mute" in l.lower() for l in labels):
            mic = choose("Unmute")
            if mic is not None: tap(mic)
            tap(exact("More call options",seconds=12))
            tap(wait_for(lambda n: label(n).startswith("Effects"),seconds=12))
            for _ in range(6):
                scene=next((n for n in fields() if n.get("checkable")=="true" and any(label(child)=="Plain dark" for child in n)),None)
                if scene is not None:
                    selected=scene.get("checked")=="true" or scene.get("selected")=="true"
                    assert selected, "Default Plain dark radio not selected"
                    print(json.dumps({"defaultBackground":"Plain dark","selected":True}),flush=True)
                    break
                adb("shell","input","swipe","530","1700","530","1050","330")
            else: raise RuntimeError("Plain dark control missing")
            adb("shell","input","keyevent","BACK")
            tap(exact("Camera",seconds=16))
            acquired = True
            break
        join = choose("Answer", "Join call", "Join", "Answer call", "Start a call in this room", "Start call", "Return", "Call")
        if join is not None and monotonic()-last_action > 3:
            tap(join)
            last_action = monotonic()
            continue
        if not labels or any(l in {"Chat","People","Call","Mute","Unmute","Leave call","Meeting","Camera"} for l in labels):
            size=adb("shell","wm","size")
            w,h=map(int,re.findall(r"(\d+)x(\d+)",size)[-1])
            if not any(l in {"Send message", "Start a call in this room"} for l in labels):
                adb("shell","input","tap",str(w//2),str(h//2))
        sleep(0.4)
    if not acquired:
        raise RuntimeError("Camera control unavailable")
    print(json.dumps({"android": "joined with camera"}))
elif operation == "sample-video":
    # The native app refreshes counters while the person keeps its connection
    # sheet open. Scroll between rows that do not fit on this emulator.
    open_connections()
    samples = []
    all_fit = False
    deadline = monotonic() + 175
    try:
        while monotonic() < deadline and not (LAB / "stop-native-video").exists():
            rows = read_visible()
            samples.append({"at": time_ns() // 1_000_000, "frames": rows})
            if rows:
                (LAB / "native-video-ready").touch()
            all_fit = all_fit or rows.keys() == expected_senders
            # A peer disappearing during the outage leaves an empty row. A
            # downward swipe on a sheet that already fits can dismiss it.
            if not all_fit and rows.keys() != expected_senders:
                y1, y2 = (1750, 1000) if len(samples) % 2 else (1000, 1750)
                adb("shell", "input", "swipe", "530", str(y1), "530", str(y2), "220")
            sleep(0.25)
    finally:
        adb("shell", "input", "keyevent", "BACK")
    print(json.dumps(samples), flush=True)
elif operation == "receive":
    # The fixture assigns each guest a unique synthetic display name. Scroll
    # the native sheet and correlate counters by name across both readings.
    open_connections()
    try:
        changes = {}
        first_observed = {}
        for _ in range(6):
            first = read_visible()
            sleep(2.1)
            second = read_visible()
            for name in first.keys() & second.keys():
                gain = second[name] - first[name]
                changes[name] = max(changes.get(name, 0), gain)
                if gain > 0 and len(argv) == 3:
                    first_observed.setdefault(name, time_ns() // 1_000_000 - int(argv[2]))
            if set(changes) == expected_senders and min(changes.values()) > 0:
                break
            adb("shell", "input", "swipe", "530", "1720", "530", "1230", "320")
        print(json.dumps({"androidDecodedFrameAdvances": changes,
                          "firstObservedAtNativeCheckpointMs": first_observed}), flush=True)
        if changes.keys() != expected_senders or min(changes.values()) <= 0:
            raise RuntimeError("Four native receivers did not report advancing decoded video")
    finally:
        adb("shell", "input", "keyevent", "BACK")
elif operation == "recovery-chat":
    recovery_chat(*argv[2:])
elif operation == "handoff-radios":
    from android_handoff import prepare_radios
    print(json.dumps({"androidHandoffInterfaces": prepare_radios(adb)}), flush=True)
elif operation == "handoff-egress":
    from android_handoff import egress_bytes
    print(json.dumps(egress_bytes(adb)), flush=True)
elif operation == "handoff":
    from android_handoff import handoff
    print(json.dumps(handoff(adb, argv[2])), flush=True)
elif operation == "handoff-check":
    from android_handoff import verify_handoff
    verify_handoff(adb, argv[2], argv[3], int(argv[4]))
elif operation == "handoff-withdraw-mobile":
    from android_handoff import withdraw_mobile
    print(json.dumps(withdraw_mobile(adb, argv[2], int(argv[3]))), flush=True)
else:
    raise ValueError(operation)
