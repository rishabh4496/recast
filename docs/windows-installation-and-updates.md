# Windows installation and updates

## Installer choices

Each release on GitHub ships the online installer, `Recast-Online-Setup-vX.Y.exe`. It is small and downloads the Python, GPU and media runtime while it installs, so setup needs an internet connection. The offline setup and the portable archive can still be built from the scripts below. None of them contain AI model weights. During setup, choose a persistent model folder and any optional packs to queue after the app starts. Recast downloads the standard models it needs on first launch; skipped optional models remain available in **Settings → Models**.

The model location is saved separately for the Windows account that installs Recast. The default is under `%LOCALAPPDATA%\Recast\data\models`, outside the application files. Choose a writable drive with room for the models you use. Changing the folder during an upgrade does not move weights from the old folder; use **Settings → Models** to download them to the new location. If you choose a folder inside the program folder, Windows setup may remove it when the app is uninstalled.

The optional packs are:

- **Extra swappers:** InSwapper and AlphaFace.
- **Extra enhancers:** GFPGAN, CodeFormer, RestoreFormer++, and DMDNet.
- **CLIP mask model:** the mask weights. CLIP may also fetch its separate base weights the first time the mask is used.

Every model that is skipped remains available later in **Settings → Models**.

## Updates

Recast reads the releases of the public `rishabh4496/recast` repository. No GitHub account or token is needed, and a token saved by an older version is deleted.

The app checks when it starts, every five minutes while it runs, and when you come back to its window. GitHub allows 60 such requests an hour without an account. When a newer release exists, a notice offers **Update now** and **Later**. **Later** dismisses the notice; you can still start the update in **Settings → About**.

**Update now** downloads the update and checks it against the SHA-256 digest GitHub publishes. With the online installer, Recast then closes, installs the update and opens again; this needs an internet connection, and no swap may be running. The selected model folder is kept. An offline setup or patch opens its normal setup wizard instead.

An exact-base patch is offered only when a release has one whose complete installer set is at most 65% of the full setup. Model downloads are not part of app patches.

**Settings → About** also lists every version with what it added and fixed. The list comes from `CHANGELOG.md`, which is shipped with the app, plus the notes of newer releases. Each release needs its own section there before it is published.

Builds older than v1.2 do not update themselves this way: install v1.2 once by hand.

## Update paths by edition

- **Pinokio:** use Pinokio's **Update** action. It pulls the repository and runs setup; when an existing Python 3.10 environment needs migration, Pinokio rebuilds it with Python 3.12 automatically. The standalone app's update notice does not manage Pinokio installs.
- **Standalone Windows setup:** use the in-app notice or **Settings → About**.
- **Portable Offline:** updates are manual and use the complete `Recast-Portable-v<version>-win64.7z.001` through the final volume. Extract the newer archive and keep the existing portable `data` folder with the app; the standalone setup installer and Pinokio update action do not update a portable copy.
- **Android Companion:** the Windows update does not update Android, and releases do not currently include the APK. The phone app's own update check looks for a release asset named `Recast-Android-<version>.apk` and asks for a GitHub token.

## Release build

Build a model-light installer and portable offline archive from a verified staged app:

```powershell
.\packaging\windows\build_release_artifacts.ps1 `
  -StageDir F:\Recast-stage-verified-0.4.5 `
  -MyAppVersion 0.4.5
```

To create an exact-base patch, use both verified stage folders:

```powershell
.\packaging\windows\build_patch_artifacts.ps1 `
  -BaseStageDir F:\Recast-stage-verified-0.4.4 `
  -TargetStageDir F:\Recast\packaging\out `
  -BaseVersion 0.4.4 `
  -TargetVersion 0.4.5
```

The patch builder refuses updates that remove runtime files and excludes model weights, user data, bytecode, and TensorRT cache files. Old content-hashed web assets are harmlessly retained so a patch does not need an uninstall manifest. GitHub release assets must stay below 2,000,000,000 bytes each; Inno setup and the portable archive are split to fit that limit.
