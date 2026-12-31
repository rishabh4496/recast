# Recast v0.4.4 — Offline Windows Guide

Recast swaps faces in pictures and videos. The standalone Windows release runs entirely on your own computer. It needs no internet connection, no Pinokio, and no separate Python, Node.js, or FFmpeg installation. Nothing you process is uploaded anywhere.

For personal use. Only swap faces of people who agree to it.

## System requirements

- **Windows 10 or 11, 64-bit.**
- **An NVIDIA RTX graphics card** with a recent Game Ready or Studio driver. Without a suitable NVIDIA GPU, Recast will not run at a useful speed.
- **Free disk space** for the installed app, the bundled models, and your outputs. The bundled models alone take several gigabytes.
- **Not required:** Python, Node.js, FFmpeg, Pinokio, or an internet connection.

## Installing from the spanned offline installer

The installer is split into several files because GitHub Releases limits each file to under 2 GB.

1. Download **all** of these into the **same folder**:
   - `Recast-Setup-v0.4.4.exe`
   - every `Recast-Setup-v0.4.4-*.bin` file
   - `SHA256SUMS.txt`
2. Check the downloads. In PowerShell, run `Get-FileHash <file> -Algorithm SHA256` on each file and compare the result with the matching line in `SHA256SUMS.txt`. Do not install if a hash does not match.
3. Run `Recast-Setup-v0.4.4.exe`. The installer does not need Administrator rights: it installs for your Windows user only, into `%LOCALAPPDATA%\Programs\Recast`.
4. Start Recast from the Start menu or the desktop shortcut.

Keep the `.bin` files next to the `.exe` until the installation has finished. Recast keeps your data (results, projects, face sets, and settings) in `%LOCALAPPDATA%\Recast\data` when installed.

## Running the portable "On-the-Go" edition

The portable edition runs from a USB stick or an external SSD without installing anything on the computer.

1. Download every part of the archive, `Recast-Portable-v0.4.4-win64.7z.001`, `.002`, and so on, together with `SHA256SUMS.txt`. All parts must sit in the **same folder**.
2. Check the hashes as described above.
3. Extract the archive with **7-Zip** (free from 7-zip.org). Open the `.7z.001` file in 7-Zip, or right-click it and choose **Extract Here** or **Extract to**. 7-Zip reads the other parts automatically. Extract to the USB stick or external SSD.
4. Run `Recast.exe` from the extracted `Recast` folder.

The folder contains a file named `portable.marker`. It tells Recast to keep everything inside the folder's own `data` subfolder: settings, projects, jobs, outputs, and the TensorRT caches. Nothing is written to the host computer's profile, so you can unplug the drive and take your work with you. Keep the `data` folder with the rest of the app.

## First launch: offline TensorRT optimization

The first time Recast runs on a new graphics card, it prepares its faster TensorRT engines on your own machine. This happens entirely offline and takes about 30 to 90 seconds. After that, each start is immediate. The engines are cached per graphics card, so a different card triggers the same one-time step again.

Keep the window open during the first launch. Recast shows its splash screen until the engines are ready.

## Offline LAN phone pairing

You can use your Android phone with Recast over your own local network. No internet connection is needed.

1. Connect the PC and the phone to the **same Wi-Fi network or hotspot**.
2. In Recast on the PC, open **Settings → Phone** and turn on **Use Recast on my phone**.
3. If Windows asks whether Recast may use the network, allow it for **private networks**.
4. Install `recast.apk` on the phone. It ships with the release, and the pairing page on the PC also offers it for download. Android may ask you to allow installing apps from this source; that is expected, because the app does not come from the Play Store.
5. Open the app on the phone and **scan the QR code** shown under **Settings → Phone → Connect a phone**.

A phone gets in only with a code from the PC. Press **Remove** in Settings → Phone at any time to lock a phone out.

The browser shows a certificate warning once on a phone that connects without the app, because Recast creates its own certificate. The Android app accepts only that certificate.

## Licence and third-party components

Recast's code is licensed under the GNU Affero General Public License v3.0 (`app/LICENSE`). The bundled third-party components and models are listed in `THIRD_PARTY_NOTICES.md`. Several face models are for non-commercial or research use only.
