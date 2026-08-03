#!/usr/bin/env python3
"""
Decode a Hismith funscript recording from an Android Bluetooth HCI snoop log.

Why this exists: the Hismith mobile app talks straight to the device over Bluetooth LE -
it never goes through a local Buttplug/WebSocket server, so buttplug_recorder_proxy.py
(which taps WebSocket traffic) can't see any of it. This instead reads the raw BLE
"HCI snoop log" Android can record, finds every write of the Hismith speed command, and
turns that into a .funscript - mirroring what buttplug_recorder_proxy.py does, just fed
from a phone-side Bluetooth capture instead of a WebSocket tap.

The Hismith protocol (documented at https://github.com/buttplugio/stpihkal/issues/139):
each speed command is a 4-byte BLE GATT write: [0xAA, 0x04, value, checksum], where
value is 0-100 (0x00-0x64) and checksum = (0x04 + value) & 0xFF. That exact byte pattern
is what this script looks for - it doesn't need to know which BLE handle/UUID it arrived
on, since the pattern itself is distinctive enough on its own.

Setup (one-time, on your phone):
  1. Settings > About phone > tap "Build number" 7 times to unlock Developer Options.
  2. Settings > Developer options > enable "USB debugging".
  3. Settings > Developer options > enable "Enable Bluetooth HCI snoop log".
     (Toggling this usually requires turning Bluetooth off and back on to take effect.)
  4. Plug your phone into this PC via USB, allow the "Allow USB debugging?" prompt.

Recording a session:
  1. Connect your Hismith device via the Hismith app as usual and play something.
  2. When done, pull the log:
       python hismith_ble_decode.py --pull-only
     This runs `adb bugreport` and saves it next to this script as bugreport.zip.
  3. Decode it into a funscript:
       python hismith_ble_decode.py bugreport.zip --out session.funscript
     (You can pass a raw btsnoop_hci.log directly too, if you pulled one manually.)

Notes:
  - Timestamps are relative to the first captured command, not the video's own timeline -
    same as buttplug_recorder_proxy.py, expect to nudge the whole result by a constant
    offset afterward (select-all + move in OFS) to line it up with the video.
  - "Enable Bluetooth HCI snoop log" logs ALL Bluetooth traffic on the phone while it's on,
    including other devices/apps. That's fine - the byte pattern filter below only matches
    genuine Hismith speed commands.
"""
import argparse
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
import json

# ---- locating adb / tshark -------------------------------------------------

def _find_exe(names, extra_dirs):
    for d in extra_dirs:
        for name in names:
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def find_adb():
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools"),
        r"C:\platform-tools",
    ]
    return _find_exe(["adb.exe", "adb"], candidates)


def find_tshark():
    candidates = [
        r"C:\Program Files\Wireshark",
        r"C:\Program Files (x86)\Wireshark",
    ]
    return _find_exe(["tshark.exe", "tshark"], candidates)


# ---- pulling the log from the phone ----------------------------------------

def pull_bugreport(adb_path: str, out_path: str) -> str:
    print("Requesting a bugreport from the device (this can take a minute or two)...")
    result = subprocess.run([adb_path, "bugreport", out_path], capture_output=True, text=True)
    print(result.stdout)
    if result.returncode != 0:
        print(result.stderr, file=sys.stderr)
        raise SystemExit("adb bugreport failed - is the phone connected with USB debugging allowed?")
    # `adb bugreport <path>` writes <path>.zip if <path> doesn't already end in .zip
    if not os.path.isfile(out_path) and os.path.isfile(out_path + ".zip"):
        out_path = out_path + ".zip"
    if not os.path.isfile(out_path):
        # older adb versions name it themselves; find the newest zip in the cwd
        candidates = sorted(glob.glob("bugreport-*.zip"), key=os.path.getmtime, reverse=True)
        if not candidates:
            raise SystemExit("Could not locate the generated bugreport zip.")
        out_path = candidates[0]
    print(f"Saved bugreport to {out_path}")
    return out_path


def extract_snoop_log(input_path: str, workdir: str) -> str:
    if input_path.lower().endswith(".log"):
        return input_path

    if input_path.lower().endswith(".zip"):
        with zipfile.ZipFile(input_path) as z:
            snoop_names = [n for n in z.namelist() if n.endswith("btsnoop_hci.log")]
            if not snoop_names:
                raise SystemExit(
                    "No btsnoop_hci.log found inside that zip. Make sure 'Enable Bluetooth "
                    "HCI snoop log' was turned on (and Bluetooth restarted) before recording."
                )
            member = snoop_names[0]
            z.extract(member, workdir)
            return os.path.join(workdir, member)

    raise SystemExit(f"Don't know how to read {input_path!r} - expected a .log or .zip file.")


# ---- decoding ---------------------------------------------------------------

HISMITH_PATTERN = re.compile(r"^aa04([0-9a-f]{2})([0-9a-f]{2})$")


def decode_hismith_value(hex_str: str):
    """Returns 0-100 speed if hex_str is a valid Hismith 'Set Speed' write, else None."""
    hex_str = hex_str.replace(":", "").lower()
    m = HISMITH_PATTERN.match(hex_str)
    if not m:
        return None
    value = int(m.group(1), 16)
    checksum = int(m.group(2), 16)
    if value > 0x64:
        return None
    if checksum != (0x04 + value) & 0xFF:
        return None
    return value


def run_tshark_extract(tshark_path: str, snoop_log_path: str):
    """Yields (epoch_time: float, hex_value: str) for every BLE ATT write in the capture."""
    args = [
        tshark_path,
        "-r", snoop_log_path,
        "-Y", "btatt.opcode == 0x52 || btatt.opcode == 0x12",
        "-T", "fields",
        "-e", "frame.time_epoch",
        "-e", "btatt.value",
    ]
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stderr, file=sys.stderr)
        raise SystemExit("tshark failed to read the capture.")
    for line in proc.stdout.splitlines():
        parts = line.strip().split("\t")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            continue
        try:
            yield float(parts[0]), parts[1]
        except ValueError:
            continue


def get_capture_time_range(tshark_path: str, snoop_log_path: str):
    """Returns (first_epoch, last_epoch) across every packet in the capture, Hismith or not -
    used to tell "the phone stopped talking to the device" apart from "this tool missed data
    that was really there"."""
    args = [tshark_path, "-r", snoop_log_path, "-T", "fields", "-e", "frame.time_epoch"]
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode != 0:
        return None, None
    times = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            times.append(float(line))
        except ValueError:
            continue
    if not times:
        return None, None
    return times[0], times[-1]


def build_funscript(snoop_log_path: str, tshark_path: str, out_path: str):
    """Returns (action_count, warning_message_or_None)."""
    actions = []
    start_time = None
    last_pos = None

    for epoch_time, hex_value in run_tshark_extract(tshark_path, snoop_log_path):
        pos = decode_hismith_value(hex_value)
        if pos is None:
            continue
        if start_time is None:
            start_time = epoch_time
        at_ms = int((epoch_time - start_time) * 1000)
        if pos == last_pos:
            continue  # skip redundant repeats, keep the file smaller
        actions.append({"at": at_ms, "pos": pos})
        last_pos = pos
        print(f"[{at_ms:>8d}ms] pos={pos}")

    if not actions:
        print(
            "\nNo Hismith speed commands found in that capture.\n"
            "Double-check: HCI snoop log was enabled (with Bluetooth restarted after) BEFORE "
            "you played the scene, and the device was actually connected/moving during capture."
        )
        return 0, None

    data = {
        "version": "1.0",
        "metadata": {"creator": "hismith_ble_decode"},
        "actions": actions,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"\nSaved {len(actions)} actions to {out_path}")

    # Diagnose "the funscript is shorter than my session" without having to be asked - compare
    # when Hismith commands actually stopped against how long the phone kept logging Bluetooth
    # activity for. A big gap there means the connection/app was interrupted on the phone during
    # the session (screen lock, battery optimization, a dropped BLE connection) - not something
    # this tool lost. A small gap just means the session really did end there.
    warning = None
    cap_start, cap_end = get_capture_time_range(tshark_path, snoop_log_path)
    if cap_start is not None:
        last_action_epoch = start_time + (actions[-1]["at"] / 1000.0)
        trailing_silence = cap_end - last_action_epoch
        if trailing_silence > 15.0:
            warning = (
                f"The device stopped receiving commands at {actions[-1]['at']/1000:.1f}s, "
                f"but your phone kept logging Bluetooth activity for another {trailing_silence:.1f}s "
                f"after that before you pulled the capture.\n\n"
                f"That gap means the Hismith app's connection to the device was likely interrupted "
                f"partway through your session - not something this tool failed to record. Common "
                f"causes: the phone's screen locked/timed out, battery optimization paused the "
                f"Hismith app in the background, or the BLE connection dropped.\n\n"
                f"If this keeps happening, try keeping the screen on and disabling battery "
                f"optimization for the Hismith app during capture."
            )
            print(f"\nWARNING: {warning}")

    return len(actions), warning


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", nargs="?", help="bugreport .zip or raw btsnoop_hci.log to decode")
    parser.add_argument("--out", default="hismith_recorded.funscript", help="Output .funscript path")
    parser.add_argument("--pull-only", action="store_true", help="Just pull a bugreport from the phone and exit")
    parser.add_argument("--bugreport-out", default="bugreport", help="Base path to save the pulled bugreport as")
    args = parser.parse_args()

    adb_path = find_adb()
    tshark_path = find_tshark()

    if args.pull_only:
        if not adb_path:
            raise SystemExit("Could not find adb.exe. Is Android platform-tools installed?")
        pull_bugreport(adb_path, args.bugreport_out)
        return

    if not args.input:
        parser.error("input is required unless --pull-only is given")

    if not tshark_path:
        raise SystemExit("Could not find tshark.exe. Is Wireshark installed?")

    with tempfile.TemporaryDirectory() as workdir:
        snoop_log_path = extract_snoop_log(args.input, workdir)
        build_funscript(snoop_log_path, tshark_path, args.out)


if __name__ == "__main__":
    main()
