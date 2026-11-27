# Hismith Funscript Capture

A small Windows tool that recovers a `.funscript` from a Hismith device session recorded
through the **Hismith mobile app** â€” no root, no companion export feature needed.

> **Want all your saved modes at once, no machine needed?** See [hismith-mode-exporter](https://github.com/ZuperTheGod/hismith-mode-exporter): it exports every mode in your Hismith account as funscripts and auto-pairs them with your videos.

## Why this exists

Most funscript-driven tools (like [Buttplug](https://buttplug.io) / Intiface Central) talk
to devices over a local WebSocket server, which makes their live command stream easy to tap.
The Hismith mobile app doesn't do that â€” it talks straight to the device over Bluetooth LE
with its own protocol, so there's nothing at the WebSocket layer to intercept.

This tool instead reads Android's **Bluetooth HCI snoop log** (a full capture of raw
Bluetooth traffic the phone can record), finds every Hismith "set speed" command in it, and
turns that into a `.funscript` with correct relative timestamps.

## Credit

The Hismith BLE protocol used here isn't reverse-engineered from scratch â€” it's already
documented by the [Buttplug](https://buttplug.io) community in
[buttplugio/stpihkal#139](https://github.com/buttplugio/stpihkal/issues/139). All this tool
does is capture + decode that already-public protocol. Buttplug/Intiface is the reference
project for open sex toy protocol support â€” if your device is Buttplug-compatible already,
that's very likely the better tool for live control.

## What this is *not*

This does not pull content from Hismith's app library, does not bypass any subscription or
paywall, and does not talk to Hismith's servers at all. It only decodes the Bluetooth commands
your own phone already sent to your own device during a session you played. It's an unofficial,
personal-use interoperability tool and isn't affiliated with or endorsed by Hismith.

## Requirements

- Windows, Python 3.10+
- [Android platform-tools](https://developer.android.com/tools/releases/platform-tools) (`adb`)
- [Wireshark](https://www.wireshark.org/) (for `tshark`)
- An Android phone with a Hismith device paired to the Hismith app

Neither `adb` nor `tshark` need to be on your `PATH` â€” both the GUI and CLI look in the
standard install locations automatically.

## Usage (GUI)

Double-click **`Hismith Capture.bat`**. The wizard walks you through phone setup, pulling the
capture, and decoding it â€” nothing to type.

## Usage (CLI)

```bash
python hismith_ble_decode.py --pull-only
python hismith_ble_decode.py bugreport.zip --out session.funscript
```

Run `python hismith_ble_decode.py --help` for the one-time phone setup steps
(Developer Options â†’ USB debugging â†’ Bluetooth HCI snoop log).

## Notes

- Timestamps in the output are relative to the *first captured command*, not the video's own
  timeline â€” you'll need to select-all and nudge the result by a constant offset in your
  funscript editor to line it up with the actual video.
- "Enable Bluetooth HCI snoop log" logs *all* Bluetooth traffic on the phone while it's on, not
  just the Hismith app. That's fine â€” the decoder only matches the exact byte pattern for a
  genuine Hismith speed command, so unrelated traffic (headphones, other BLE devices, etc.)
  gets ignored automatically.
- If your funscript ends up shorter than the video it's for, the decoder checks for this and
  will warn you: it compares when the device actually stopped receiving commands against how
  long your phone kept the Bluetooth log running afterward. A big gap there means the Hismith
  app's connection to the device was interrupted partway through your session (screen
  lock/timeout, battery optimization backgrounding the app, or a dropped BLE connection) - the
  capture itself is working correctly, the phone just stopped sending anything to record. Keep
  the screen on and disable battery optimization for the Hismith app if this keeps happening.

## License

MIT - see [LICENSE](LICENSE).
