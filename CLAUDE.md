# Recast

## Version numbers

Releases continue from **v1.0**, one step at a time: v1.0, v1.1, v1.2, ... v1.9,
v1.10. Do not skip a number, reuse one, or go back to the old 0.x series. Start
v2.0 only when the owner asks for it.

Before picking the next number, check the latest release:
`gh release list --repo rishabh4496/recast --limit 1`

For release `vX.Y`:

| Where | Value |
| --- | --- |
| Git tag and GitHub release | `vX.Y` |
| Installer | `./packaging/bootstrapper/build.ps1 -Version X.Y` gives `Recast-Online-Setup-vX.Y.exe` |
| `server/__init__.py` | `X.Y.0` |
| `desktop/src-tauri/Cargo.toml` and its `recast-desktop` entry in `Cargo.lock` | `X.Y.0` |
| `desktop/src-tauri/tauri.conf.json` (`version` and `userAgent`) | `X.Y.0` |
| `packaging/windows/recast.iss` and `build_release_artifacts.ps1` | `X.Y.0` |
| `CHANGELOG.md` | a `## vX.Y — date` section, pointwise; paste it as the GitHub release notes |

The in-app updater looks for the installer by that name on the release, so keep
it. `server/tests/test_version.py` fails when the files disagree. The Android app has
its own numbering (`android/app/build.gradle`).
