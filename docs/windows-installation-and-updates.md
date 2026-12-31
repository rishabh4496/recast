# Windows installation and updates

## Installer choices

The Windows setup package contains the Recast app and its bundled Python, GPU, and media runtime. It omits AI model weights, but the v0.4.5 installer data totals about 2.84 GiB across the EXE and two `.bin` parts because it includes PyTorch, CUDA, and media dependencies. During setup, choose a persistent model folder and any optional packs to queue after the app starts. Recast downloads the standard models it needs on first launch; skipped optional models remain available in **Settings → Models**.

The model location is saved separately for the Windows account that installs Recast. The default is under `%LOCALAPPDATA%\Recast\data\models`, outside the application files. Choose a writable drive with room for the models you use. Changing the folder during an upgrade does not move weights from the old folder; use **Settings → Models** to download them to the new location. If you choose a folder inside the program folder, Windows setup may remove it when the app is uninstalled.

The optional packs are:

- **Extra swappers:** InSwapper and AlphaFace.
- **Extra enhancers:** GFPGAN, CodeFormer, RestoreFormer++, and DMDNet.
- **CLIP mask model:** the mask weights. CLIP may also fetch its separate base weights the first time the mask is used.

Every model that is skipped remains available later in **Settings → Models**.

## Private GitHub updates

The Recast GitHub repository is private. Each Windows account using the app therefore needs a fine-grained GitHub token with read-only **Contents** access to `rishabh4496/recast`. Recast verifies the credential by reading release metadata, then protects it with Windows DPAPI for the current Windows user and machine. The token is not bundled in the app or release.

After saving access in **Settings → About**, Recast checks for the latest stable release when it starts and every six hours while running. When an update is available, the notice offers **Update now** and **Later**. **Later** dismisses the notice for now; you can still check or start the update in **Settings → About**. **Update now** opens About and starts downloading the update. Downloads are checked against GitHub's published SHA-256 digest before setup can be launched.

An exact-base patch is offered only when its complete installer set is at most 65% of the full setup. For example, an eligible v0.4.4 install can use `Recast-Patch-v0.4.5-from-v0.4.4.exe`. If the installed version has no compatible patch, Recast downloads the full setup. The update starts the normal Windows setup wizard, which preserves the selected model folder. Model downloads are not part of app patches.

## Update paths by edition

- **Pinokio:** use Pinokio's **Update** action. It pulls the repository and runs setup; when an existing Python 3.10 environment needs migration, Pinokio rebuilds it with Python 3.12 automatically. The standalone app's update notice does not manage Pinokio installs.
- **Standalone Windows setup:** use the in-app notice or **Settings → About**. The verified quick patch or full setup installer updates the app, and the setup wizard retains the selected model folder.
- **Portable Offline:** updates are manual and use the complete `Recast-Portable-v<version>-win64.7z.001` through the final volume. Extract the newer archive and keep the existing portable `data` folder with the app; the standalone setup installer and Pinokio update action do not update a portable copy.
- **Android Companion:** the Windows app update path does not update Android. The release APK asset is named `Recast-Android-1.0.10.apk`; Android app updates are handled separately in the companion app.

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
