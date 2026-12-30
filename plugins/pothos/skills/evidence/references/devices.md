# Capturing on a running simulator or emulator

Only on one that is already running with the branch's code. Never start one, and never start the bundler: that kills the developer's. When a person is using the device, ask them for the screenshot instead of opening anything.

1. **Sign in.** The app must be signed in, or the link lands on the login.
2. **Open the screen** with a deep link:
   ```bash
   adb shell am start -W -a android.intent.action.VIEW -d "<scheme>://<path>" <package>
   xcrun simctl openurl booted "<scheme>://<path>"
   ```
   A link opens a screen, never a sheet, dialog or menu. For those tap once, `adb shell input tap <x> <y>` at a coordinate you read off a capture (fragile, say so), or ask the person.
3. **Language.** Switch it the way the repository's run doc says. An app that follows the account's language needs the account changed, not the device.
4. **Capture:** `evidence.py emu <name>` or `evidence.py sim <name>`.
5. **Font scale,** emulator only: `adb shell settings put system font_scale 1.3` and capture; then the largest value the device accepts (read it back with `settings get system font_scale`) and capture; then put `1.0` back.
6. **The pair.** Capture the same screen first with the base branch's code on the device, from a worktree: same link, same language, same scale. If that is not possible, say why and capture the new state only.
