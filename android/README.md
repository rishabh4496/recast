# Recast for Android

A small companion app for your own phone that connects to Recast on your computer over your home Wi-Fi using a pinned self-signed HTTPS certificate.

## What it does

- Connects by scanning the pairing QR code in Recast's settings, or by typing the address and code by hand (you confirm the certificate fingerprint before anything is sent).
- Pins that exact certificate for both native requests and the WebView, stores the access token encrypted with the Android Keystore, blocks cleartext traffic, and disables backups.
- Opens Recast's mobile page edge to edge with uploads (gallery, documents, camera/video), full-screen video, back history, and external link handling.
- Supports `window.RecastApp` (`save`, `share`, `working`, `disconnected`) and **Share to Recast** from other apps (streams images and large videos straight to `/api/targets` without buffering them into memory).
- Monitors running swaps in the background and notifies you when they finish (respects Android 15's `dataSync` foreground service time limit).
- Checks the latest private GitHub release at launch. On first use, enter a fine-grained token restricted to `rishabh4496/recast` with only **Contents: read-only**; Android encrypts it with the Keystore. A new APK is downloaded, checked, and handed to Android's installer for an in-place update. Android still asks the user to approve sideload installs.

### Android update releases

Attach the signed APK to each published GitHub release with this exact name, using the APK's `versionName`:

```text
Recast-Android-1.0.10.apk
```

The updater picks the highest numeric Android APK version on the latest release and compares it with the installed app. Keep `applicationId` and the release signing key unchanged, and increase `versionCode` for every APK. The Android installer then updates the existing app and keeps its data.

## Build

Requirements: JDK 17 and the Android SDK (platforms 34–36, build-tools 36.0.0).

Run from the `android` folder:

```powershell
# Unit tests
.\gradlew.bat testDebugUnitTest

# Debug APK
.\gradlew.bat assembleDebug
# Output: app\build\outputs\apk\debug\app-debug.apk

# Release APK (shrunk with R8)
.\gradlew.bat assembleRelease
# Output: app\build\outputs\apk\release\app-release.apk (or app-release-unsigned.apk)
```

### Signing a release build

Create `android/keystore.properties` (ignored by git):

```properties
storeFile=my-release.jks
storePassword=your-store-password
keyAlias=your-key-alias
keyPassword=your-key-password
```

## Install

Connect your phone with USB debugging enabled and run:

```powershell
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

On the same Wi-Fi network as your computer, open Recast → Settings → Phone access, turn it on, and scan the QR code from the app. If Windows asks, allow Recast on your **private** network (port 8601).
