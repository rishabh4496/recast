# Recast v0.4.5 — Windows Release Guide

Recast swaps faces in pictures and videos. The Windows app runs on your computer and does not upload the pictures or videos you process. Choose the model-light setup installer for a normal install with in-app updates, or the full portable archive when you need a self-contained offline copy.

For personal use. Only swap faces of people who agree to it.

## System requirements

- **Windows 10 or 11, 64-bit.**
- **An NVIDIA RTX graphics card** with a recent Game Ready or Studio driver. Without a suitable NVIDIA GPU, Recast will not run at a useful speed.
- **Free disk space** for the installed app, models, and your outputs. The portable bundle's pre-staged models take several gigabytes.
- **Not required:** Python, Node.js, FFmpeg, or Pinokio. The setup installer needs an internet connection to download models; the portable archive can run offline.

## Windows Setup Installer

The model-light installer is about 2.84 GiB across three files. It bundles the app and its Python, GPU, and media runtimes, but not the AI model weights. Setup lets you choose a persistent model folder and optional model packs; Recast downloads the standard models on first launch, and skipped packs remain available in **Settings → Models**. The installer is split because GitHub Releases limits each asset to under 2 GB.

1. Download `Recast-Setup-v0.4.5.exe`, `Recast-Setup-v0.4.5-1.bin`, and `Recast-Setup-v0.4.5-2.bin` into the same folder.
2. Use the matching entries in `SHA256SUMS.txt` to verify each downloaded release file. In PowerShell, run `Get-FileHash <file> -Algorithm SHA256` and compare the digest. The sums file lists release-asset hashes; it does not hash itself. Do not install if a listed digest does not match.
3. Run `Recast-Setup-v0.4.5.exe`. It installs for your Windows user into `%LOCALAPPDATA%\Programs\Recast` and does not need Administrator rights.
4. Choose the model folder and optional packs in setup, then start Recast from the Start menu or desktop shortcut.

Keep both `.bin` files next to the `.exe` until setup finishes. Recast keeps your results, projects, face sets, and settings in `%LOCALAPPDATA%\Recast\data`. With GitHub release access configured in **Settings → About**, the app checks for updates and can download an eligible quick patch, such as `Recast-Patch-v0.4.5-from-v0.4.4.exe`, or the full setup installer.

## Windows Portable Offline Archive

The portable archive is a full self-contained bundle with models already staged. It can run from a USB stick or external SSD without installing anything on the computer or downloading model weights.

1. Download `Recast-Portable-v0.4.5-win64.7z.001` through `Recast-Portable-v0.4.5-win64.7z.004` and `SHA256SUMS.txt`. Keep all four archive parts together in the same folder.
2. Verify the downloaded files against their matching SHA-256 entries as described above.
3. Extract the archive with **7-Zip** (free from 7-zip.org). Open `.7z.001` in 7-Zip; it reads the other parts automatically. Extract to the USB stick or external SSD.
4. Run `Recast.exe` from the extracted `Recast` folder.

The archive includes `portable.marker`, so settings, projects, jobs, outputs, and TensorRT caches stay in its `data` subfolder. Keep that `data` folder with the app. Portable updates use the complete portable archive: download and extract the newer release yourself, keeping your existing `data` folder.

## First launch: offline TensorRT optimization

The first time Recast runs on a new graphics card, it prepares its faster TensorRT engines on your own machine. This happens entirely offline and takes about 30 to 90 seconds. After that, each start is immediate. The engines are cached per graphics card, so a different card triggers the same one-time step again.

Keep the window open during the first launch. Recast shows its splash screen until the engines are ready.

## Android Companion

The release's Android companion app is `Recast-Android-1.0.10.apk`. Download that APK from the release and install it on your phone. Android may ask you to allow app installs from the source you used; the app is not distributed through the Play Store.

## Offline LAN phone pairing

You can use your Android phone with Recast over your own local network. No internet connection is needed.

1. Connect the PC and the phone to the **same Wi-Fi network or hotspot**.
2. In Recast on the PC, open **Settings → Phone** and turn on **Use Recast on my phone**.
3. If Windows asks whether Recast may use the network, allow it for **private networks**.
4. Install `Recast-Android-1.0.10.apk` on the phone. The pairing page on the PC also offers the companion app. Android may ask you to allow installing apps from this source; that is expected, because the app does not come from the Play Store.
5. Open the app on the phone and **scan the QR code** shown under **Settings → Phone → Connect a phone**.

A phone gets in only with a code from the PC. Press **Remove** in Settings → Phone at any time to lock a phone out.

The browser shows a certificate warning once on a phone that connects without the app, because Recast creates its own certificate. The Android app accepts only that certificate.

## Licence and third-party components

Recast's code is licensed under the GNU Affero General Public License v3.0 (`app/LICENSE`). The bundled third-party components and models are listed in `THIRD_PARTY_NOTICES.md`. Several face models are for non-commercial or research use only.
