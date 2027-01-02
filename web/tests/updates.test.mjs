import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const sessionData = new Map();
globalThis.window = {
  clearInterval,
  clearTimeout,
  setInterval,
  setTimeout,
};
globalThis.localStorage = {
  getItem: () => null,
  setItem: () => {},
};
globalThis.sessionStorage = {
  getItem: (key) => sessionData.get(key) ?? null,
  setItem: (key, value) => sessionData.set(key, String(value)),
  removeItem: (key) => sessionData.delete(key),
};
globalThis.location = new URL("http://localhost/");
globalThis.matchMedia = () => ({ matches: false });
globalThis.document = {
  addEventListener: () => {},
  hidden: false,
  removeEventListener: () => {},
};

const React = await import("react");
const { useStore } = await import("../src/store.ts");
const { api, ApiError } = await import("../src/api/client.ts");
const { UpdateNotice } = await import("../src/UpdateNotice.tsx");
const { AboutSection } = await import("../src/settings/AboutSection.tsx");
const { ModelsSection } = await import("../src/settings/ModelsSection.tsx");
const { FilesSection } = await import("../src/settings/FilesSection.tsx");
const {
  canInstallInApp,
  effectiveInstallMode,
  firstNoteLine,
  formatUpdateSummary,
  shouldShowUpdateNotice,
} = await import("../src/updates/helpers.ts");

function makeStatus(overrides = {}) {
  return {
    current_version: "0.5.0",
    install_mode: "standalone",
    can_install_in_app: true,
    checked_at: "2027-01-01T00:00:00Z",
    update: {
      version: "0.6.0",
      tag: "v0.6.0",
      method: "patch",
      size: 4.8 * 1024 * 1024,
      release_url: "https://github.com/rishabh4496/recast/releases/tag/v0.6.0",
      notes: "## Highlights\n- Faster previews",
      published_at: "2027-01-01T00:00:00Z",
    },
    download: { state: "idle", done: 0, total: 0, filename: null, message: null },
    ...overrides,
  };
}

function resetUpdateState() {
  sessionData.clear();
  useStore.setState({
    page: "studio",
    settingsSection: "look",
    updateStatus: null,
    updateError: null,
    updateBusy: false,
    updateLoading: false,
    dismissedUpdateVersion: null,
    toasts: [],
  });
}

function withDispatcher(fn) {
  const reactInternals = React.__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE;
  const prevDispatcher = reactInternals.H;
  reactInternals.H = {
    useSyncExternalStore: (_sub, getSnap) => getSnap(),
    useState: (init) => [typeof init === "function" ? init() : init, () => {}],
    useEffect: () => {},
    useLayoutEffect: () => {},
    useCallback: (cb) => cb,
    useMemo: (cb) => cb(),
    useRef: (init) => ({ current: init }),
    useId: () => "test-id",
    useDebugValue: () => {},
  };
  try {
    return fn();
  } finally {
    reactInternals.H = prevDispatcher;
  }
}

function renderWithLiveStore(Component, props = {}) {
  const tree = withDispatcher(() => Component(props));
  return tree ? renderToStaticMarkup(tree) : "";
}

function findElements(node, predicate, out = []) {
  if (!node || typeof node !== "object") return out;
  if (Array.isArray(node)) {
    for (const child of node) findElements(child, predicate, out);
    return out;
  }
  if (predicate(node)) out.push(node);
  if (node.props?.children) findElements(node.props.children, predicate, out);
  return out;
}

test("update helpers handle modes, dismissal, summaries, and note lines", () => {
  assert.equal(effectiveInstallMode(null), "standalone");
  assert.equal(effectiveInstallMode({}), "standalone");
  assert.equal(effectiveInstallMode({ install_mode: "portable" }), "portable");
  assert.equal(effectiveInstallMode({ install_mode: "pinokio" }), "pinokio");

  assert.equal(canInstallInApp({ install_mode: "standalone" }), true);
  assert.equal(canInstallInApp({ install_mode: "standalone", can_install_in_app: false }), false);
  assert.equal(canInstallInApp({ install_mode: "portable" }), false);
  assert.equal(canInstallInApp({ install_mode: "pinokio" }), false);

  const standalone = makeStatus();
  assert.equal(shouldShowUpdateNotice(standalone, null), true);
  assert.equal(shouldShowUpdateNotice(standalone, "0.6.0"), false);
  assert.equal(shouldShowUpdateNotice(standalone, "0.5.9"), true);
  assert.equal(shouldShowUpdateNotice(makeStatus({ install_mode: "portable", can_install_in_app: false }), null), true);
  assert.equal(shouldShowUpdateNotice(makeStatus({ install_mode: "pinokio", can_install_in_app: false }), null), false);
  assert.equal(shouldShowUpdateNotice(makeStatus({ download: { state: "downloading", done: 1, total: 10, filename: "p.bin", message: null } }), null), false);

  assert.equal(formatUpdateSummary(standalone.update), "Quick patch · 4.8 MB");
  assert.equal(formatUpdateSummary({ ...standalone.update, method: "full", size: 2.8 * 1024 ** 3 }), "Full update · 2.8 GB");
  assert.equal(formatUpdateSummary({ ...standalone.update, method: "portable", size: 0 }), "Portable release");
  assert.equal(
    formatUpdateSummary({ ...standalone.update, method: "full", size: 7 * 1024 ** 2, executable: "Recast-Online-Setup-v1.1.exe" }),
    "Online installer · 7.0 MB",
  );
  assert.equal(firstNoteLine("\n# Title line\nDetails"), "Title line");
  assert.equal(firstNoteLine("  - Fixed crash on exit\nMore"), "Fixed crash on exit");
});

test("UpdateNotice renders for standalone and portable updates and hides for pinokio or dismissed versions", () => {
  resetUpdateState();
  assert.equal(renderWithLiveStore(UpdateNotice), "");

  useStore.setState({ updateStatus: makeStatus({ install_mode: "pinokio", can_install_in_app: false }) });
  assert.equal(renderWithLiveStore(UpdateNotice), "");

  useStore.setState({ updateStatus: makeStatus() });
  const html = renderWithLiveStore(UpdateNotice);
  assert.match(html, /role="region"[^>]*aria-label="Update available"/);
  assert.match(html, /Recast 0\.6\.0 is available/);
  assert.match(html, /Quick patch · 4\.8 MB/);
  assert.match(html, /Highlights/);
  assert.match(html, />Update now</);
  assert.match(html, />Later</);

  useStore.setState({ dismissedUpdateVersion: "0.6.0" });
  assert.equal(renderWithLiveStore(UpdateNotice), "");

  useStore.setState({
    dismissedUpdateVersion: null,
    updateStatus: makeStatus({
      install_mode: "portable",
      can_install_in_app: false,
      update: { ...makeStatus().update, method: "portable", size: 0 },
    }),
  });
  const portableHtml = renderWithLiveStore(UpdateNotice);
  assert.match(portableHtml, /Portable release/);
  assert.match(portableHtml, />Update now</);
});

test("UpdateNotice Later dismisses and Update now triggers downloadUpdate and navigates to Settings About", async () => {
  resetUpdateState();
  const priorDownload = api.downloadUpdate;
  let downloaded = 0;
  api.downloadUpdate = async () => {
    downloaded += 1;
    return makeStatus({
      download: { state: "downloading", done: 100, total: 1000, filename: "patch.bin", message: null },
    });
  };
  try {
    useStore.setState({ updateStatus: makeStatus() });
    // Render UpdateNotice directly via store-backed tree inspection using a minimal hook stub.
    const priorPage = useStore.getState().page;
    assert.equal(priorPage, "studio");

    // Verify Later via store action persisted to sessionStorage.
    useStore.getState().dismissUpdateNotice("0.6.0");
    assert.equal(useStore.getState().dismissedUpdateVersion, "0.6.0");
    assert.equal(sessionData.get("recast.dismissedUpdateVersion"), "0.6.0");
    assert.equal(renderWithLiveStore(UpdateNotice), "");

    // Reset dismissal and exercise UpdateNotice buttons directly with a React dispatcher shim.
    sessionData.clear();
    useStore.setState({ dismissedUpdateVersion: null, page: "studio", settingsSection: "look" });
    const tree = withDispatcher(() => UpdateNotice());
    const buttons = findElements(tree, (el) => el.props?.children === "Update now" || el.props?.children === "Later");
    const updateNow = buttons.find((el) => el.props.children === "Update now");
    const later = buttons.find((el) => el.props.children === "Later");
    assert.ok(updateNow, "Update now button found");
    assert.ok(later, "Later button found");

    later.props.onClick();
    assert.equal(useStore.getState().dismissedUpdateVersion, "0.6.0");
    assert.equal(sessionData.get("recast.dismissedUpdateVersion"), "0.6.0");
    assert.equal(useStore.getState().page, "studio");

    // Re-run Update now in standalone mode.
    useStore.setState({ dismissedUpdateVersion: null });
    updateNow.props.onClick();
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(downloaded, 1);
    assert.equal(useStore.getState().dismissedUpdateVersion, "0.6.0");
    assert.equal(useStore.getState().page, "settings");
    assert.equal(useStore.getState().settingsSection, "about");
    assert.equal(useStore.getState().updateStatus?.download.state, "downloading");

    // Re-run Update now in portable mode (must NOT call downloadUpdate).
    useStore.setState({
      dismissedUpdateVersion: null,
      page: "studio",
      settingsSection: "look",
      updateStatus: makeStatus({ install_mode: "portable", can_install_in_app: false }),
    });
    const portableTree = withDispatcher(() => UpdateNotice());
    const portableUpdateNow = findElements(portableTree, (el) => el.props?.children === "Update now")[0];
    assert.ok(portableUpdateNow);
    portableUpdateNow.props.onClick();
    await Promise.resolve();
    assert.equal(downloaded, 1);
    assert.equal(useStore.getState().page, "settings");
    assert.equal(useStore.getState().settingsSection, "about");
  } finally {
    // Let the download that "Update now" started come to its end, so it cannot act in a later test.
    const priorStatus = api.updates;
    api.updates = async () => makeStatus();
    while (useStore.getState().updateRunning) await new Promise((resolve) => setTimeout(resolve, 50));
    api.updates = priorStatus;
    api.downloadUpdate = priorDownload;
  }
});

test("store loadUpdates deduplicates concurrent checkUpdates calls and surfaces HTTP 400 details", async () => {
  resetUpdateState();
  const priorCheck = api.checkUpdates;
  let calls = 0;
  let finish;
  api.checkUpdates = () => {
    calls += 1;
    return new Promise((resolve) => { finish = resolve; });
  };
  try {
    const first = useStore.getState().loadUpdates(true);
    const second = useStore.getState().loadUpdates(true);
    assert.equal(calls, 1);
    finish(makeStatus());
    const [a, b] = await Promise.all([first, second]);
    assert.equal(a?.update?.version, "0.6.0");
    assert.equal(b?.update?.version, "0.6.0");

    api.checkUpdates = async () => { throw new ApiError("GitHub rate limit reached.", 400); };
    const failed = await useStore.getState().loadUpdates(true);
    assert.equal(failed, null);
    assert.equal(useStore.getState().updateError, "GitHub rate limit reached.");

    // A non-silent caller joining a silent in-flight request still surfaces errors and clears updateLoading.
    let rejectSilent;
    api.checkUpdates = () => new Promise((_, reject) => { rejectSilent = reject; });
    const silentReq = useStore.getState().loadUpdates(true, true);
    const loudReq = useStore.getState().loadUpdates(true, false);
    assert.equal(useStore.getState().updateLoading, true);
    rejectSilent(new ApiError("Token rejected.", 400));
    await Promise.all([silentReq, loudReq]);
    assert.equal(useStore.getState().updateError, "Token rejected.");
    assert.equal(useStore.getState().updateLoading, false);
    assert.equal(firstNoteLine("**Bold** fix for `updates`"), "Bold fix for updates");
  } finally {
    api.checkUpdates = priorCheck;
  }
});

test("AboutSection does not flash the token box while loading or on initial load error", () => {
  resetUpdateState();
  const loadingHtml = renderWithLiveStore(AboutSection);
  assert.match(loadingHtml, /Checking update status…/);
  assert.doesNotMatch(loadingHtml, /Connect this device to private GitHub releases/);
  assert.doesNotMatch(loadingHtml, /id="recast-github-token"/);

  useStore.setState({ updateError: "Cannot reach update service." });
  const errorHtml = renderWithLiveStore(AboutSection);
  assert.match(errorHtml, /Cannot reach update service\./);
  assert.match(errorHtml, />Try again</);
  assert.doesNotMatch(errorHtml, /Connect this device to private GitHub releases/);
});

test("AboutSection renders pinokio, portable, and standalone modes cleanly", () => {
  resetUpdateState();
  useStore.setState({
    updateStatus: makeStatus({ install_mode: "pinokio", can_install_in_app: false, update: null }),
  });
  const pinokioHtml = renderWithLiveStore(AboutSection);
  assert.match(pinokioHtml, /runs in Pinokio or from a source checkout/);
  assert.match(pinokioHtml, /<strong>Update<\/strong>/);
  assert.doesNotMatch(pinokioHtml, /Check for updates/);
  assert.doesNotMatch(pinokioHtml, /id="recast-github-token"/);
  assert.doesNotMatch(pinokioHtml, /Windows setup wizard/);

  useStore.setState({
    updateStatus: makeStatus({
      install_mode: "portable",
      can_install_in_app: false,
      update: { ...makeStatus().update, method: "portable", size: 0 },
    }),
  });
  const portableHtml = renderWithLiveStore(AboutSection);
  assert.match(portableHtml, /Portable release/);
  assert.match(portableHtml, /Open GitHub Releases/);
  assert.match(portableHtml, /extracting the new Portable archive/);
  assert.doesNotMatch(portableHtml, /Windows setup wizard/);
  assert.doesNotMatch(portableHtml, /Download update/);
  assert.doesNotMatch(portableHtml, /Install verified update/);

  // Nothing to set up: checking is available straight away, also when the install mode is omitted (standalone).
  for (const install_mode of ["portable", undefined]) {
    useStore.setState({
      updateStatus: makeStatus({ install_mode, can_install_in_app: undefined, update: null }),
    });
    const freshHtml = renderWithLiveStore(AboutSection);
    assert.match(freshHtml, /Check for updates/);
    assert.doesNotMatch(freshHtml, /disabled=""[^>]*>(?:<[^>]*>[^<]*<\/[^>]*>)?Check for updates/);
    assert.doesNotMatch(freshHtml, /<form|GitHub token/);
    assert.match(freshHtml, /checks for updates when it starts/);
  }

  useStore.setState({ updateStatus: makeStatus() });
  const standaloneUpdateHtml = renderWithLiveStore(AboutSection);
  assert.match(standaloneUpdateHtml, /Recast 0\.6\.0 is available/);
  assert.match(standaloneUpdateHtml, /Quick patch · 4\.8 MB/);
  assert.match(standaloneUpdateHtml, /Download update/);
  assert.match(standaloneUpdateHtml, /Windows setup wizard/);

  useStore.setState({
    updateStatus: makeStatus({
      download: { state: "downloading", done: 1024 * 1024, total: 4 * 1024 * 1024, filename: "patch.zip", message: null },
    }),
  });
  const downloadingHtml = renderWithLiveStore(AboutSection);
  assert.match(downloadingHtml, /Downloading patch\.zip/);
  assert.match(downloadingHtml, /<progress /);

  useStore.setState({
    updateStatus: makeStatus({
      download: { state: "ready", done: 4 * 1024 * 1024, total: 4 * 1024 * 1024, filename: "patch.zip", message: null },
    }),
  });
  const readyHtml = renderWithLiveStore(AboutSection);
  assert.match(readyHtml, /Install verified update/);

  useStore.setState({ updateStatus: makeStatus({ can_install_in_app: false }) });
  const noInAppHtml = renderWithLiveStore(AboutSection);
  assert.match(noInAppHtml, /Open GitHub Releases/);
  assert.doesNotMatch(noInAppHtml, /Windows setup wizard/);
  assert.doesNotMatch(noInAppHtml, /Download update/);
});

test("AboutSection displays Authenticode signature verification statuses", () => {
  resetUpdateState();

  // Valid signature with publisher and thumbprint.
  useStore.setState({
    updateStatus: makeStatus({
      download: {
        state: "ready",
        done: 4 * 1024 * 1024,
        total: 4 * 1024 * 1024,
        filename: "Recast-Setup.exe",
        message: null,
        signature: {
          status: "valid",
          signed: true,
          trusted: true,
          publisher: "Recast Studio LLC",
          thumbprint: "AABBCCDD11223344",
          message: "Authenticode signature verified.",
        },
      },
    }),
  });
  const validHtml = renderWithLiveStore(AboutSection);
  assert.match(validHtml, /Verified signature · Recast Studio LLC/);
  assert.match(validHtml, /title="Certificate SHA-256 fingerprint: AABBCCDD11223344"/);
  assert.match(validHtml, /Install verified update/);

  // Valid signature without publisher falls back to Trusted publisher.
  useStore.setState({
    updateStatus: makeStatus({
      download: {
        state: "ready",
        done: 4 * 1024 * 1024,
        total: 4 * 1024 * 1024,
        filename: "Recast-Setup.exe",
        message: null,
        signature: {
          status: "valid",
          signed: true,
          trusted: true,
          publisher: null,
          thumbprint: null,
          message: "Authenticode signature verified.",
        },
      },
    }),
  });
  const validFallbackHtml = renderWithLiveStore(AboutSection);
  assert.match(validFallbackHtml, /Verified signature · Trusted publisher/);
  assert.doesNotMatch(validFallbackHtml, /Certificate SHA-256 fingerprint:/);

  // Unsigned build shows SHA-256 verification and SmartScreen note.
  useStore.setState({
    updateStatus: makeStatus({
      download: {
        state: "ready",
        done: 4 * 1024 * 1024,
        total: 4 * 1024 * 1024,
        filename: "Recast-Setup.exe",
        message: null,
        signature: {
          status: "unsigned",
          signed: false,
          trusted: false,
          publisher: null,
          thumbprint: null,
          message: "Installer is unsigned.",
        },
      },
    }),
  });
  const unsignedHtml = renderWithLiveStore(AboutSection);
  assert.match(unsignedHtml, /Verified by GitHub SHA-256 \(unsigned build\)/);
  assert.match(unsignedHtml, /Windows SmartScreen may ask you to confirm running an unsigned installer\./);
  assert.match(unsignedHtml, /Install verified update/);

  // Blocked mismatch signature avoids duplicating identical download.message.
  const mismatchMsg = "Signer thumbprint does not match the expected publisher.";
  useStore.setState({
    updateStatus: makeStatus({
      download: {
        state: "error",
        done: 4 * 1024 * 1024,
        total: 4 * 1024 * 1024,
        filename: "Recast-Setup.exe",
        message: mismatchMsg,
        signature: {
          status: "mismatch",
          signed: true,
          trusted: true,
          publisher: "Other Corp",
          thumbprint: "DEADBEEF",
          message: mismatchMsg,
        },
      },
    }),
  });
  const mismatchHtml = renderWithLiveStore(AboutSection);
  assert.match(mismatchHtml, /role="alert"/);
  assert.match(mismatchHtml, /Signature verification failed/);
  assert.equal(mismatchHtml.split(mismatchMsg).length - 1, 1);

  // Blocked invalid signature shows signature.message and distinct download.message.
  useStore.setState({
    updateStatus: makeStatus({
      download: {
        state: "error",
        done: 4 * 1024 * 1024,
        total: 4 * 1024 * 1024,
        filename: "Recast-Setup.exe",
        message: "Update installation was blocked for safety.",
        signature: {
          status: "invalid",
          signed: true,
          trusted: false,
          publisher: null,
          thumbprint: null,
          message: "The Authenticode signature is invalid or tampered.",
        },
      },
    }),
  });
  const invalidHtml = renderWithLiveStore(AboutSection);
  assert.match(invalidHtml, /role="alert"/);
  assert.match(invalidHtml, /Signature verification failed/);
  assert.match(invalidHtml, /The Authenticode signature is invalid or tampered\./);
  assert.match(invalidHtml, /Update installation was blocked for safety\./);
});

test("ModelsSection and FilesSection display models_dir when present", () => {
  const priorModels = useStore.getState().modelsState;
  try {
    useStore.setState({
      modelsState: {
        models: [],
        face_finder: { bytes: 0 },
        leftovers: { bytes: 0, count: 0 },
        disk: { models: 0, free: 10 * 1024 ** 3 },
        models_dir: "D:\\AI\\RecastModels",
      },
    });
    const modelsHtml = renderWithLiveStore(ModelsSection);
    assert.match(modelsHtml, /Models folder/);
    assert.match(modelsHtml, /D:\\AI\\RecastModels/);

    const filesHtml = renderWithLiveStore(FilesSection);
    assert.match(filesHtml, /Models folder/);
    assert.match(filesHtml, /D:\\AI\\RecastModels/);
  } finally {
    useStore.setState({ modelsState: priorModels });
  }
});

test("TopBar delegates update checks to the shared store and skips polling in pinokio mode", async () => {
  const topBarSource = await readFile(new URL("../src/TopBar.tsx", import.meta.url), "utf8");
  assert.match(topBarSource, /loadUpdates\(false, true\)/);
  assert.match(topBarSource, /effectiveInstallMode\(status\) === "pinokio"/);
  assert.doesNotMatch(topBarSource, /api\.checkUpdates/);
});

test("updateNow downloads, waits and installs without another click", async () => {
  resetUpdateState();
  const prior = { download: api.downloadUpdate, status: api.updates, install: api.installUpdate };
  const offer = { ...makeStatus().update, method: "full", executable: "Recast-Online-Setup-v0.6.exe" };
  const at = (state) => makeStatus({ update: offer, download: { state, done: 0, total: 1, filename: null, message: null } });
  let installs = 0;
  api.downloadUpdate = async () => at("downloading");
  let polls = 0;
  api.updates = async () => { // the first poll gets no answer; the update must go on
    if (++polls === 1) throw new ApiError("Recast did not answer", 500);
    return at("ready");
  };
  api.installUpdate = async () => { installs += 1; return { started: true, filename: offer.executable }; };
  try {
    useStore.setState({ updateStatus: at("idle"), updateRunning: null });
    await useStore.getState().updateNow();
    assert.equal(installs, 1);
    assert.equal(useStore.getState().updateRunning, "restarting");

    // Refused while a swap runs: say why and offer the button again.
    useStore.setState({ updateRunning: null, updateStatus: at("ready"), toasts: [] });
    api.installUpdate = async () => { throw new ApiError("Finish or cancel the current swap before installing a Recast update.", 409); };
    await useStore.getState().updateNow();
    assert.equal(useStore.getState().updateRunning, null);
    assert.match(useStore.getState().updateError, /current swap/);
  } finally {
    api.downloadUpdate = prior.download;
    api.updates = prior.status;
    api.installUpdate = prior.install;
  }
});

test("the version history marks what is installed and what is new", async () => {
  const { ReleaseHistory } = await import("../src/updates/ReleaseHistory.tsx");
  const html = renderToStaticMarkup(createElement(ReleaseHistory, {
    label: "Version history",
    versions: [
      { version: "1.2", date: "2027-01-02", newer: true, sections: [{ title: "New", items: ["One-click update"] }] },
      { version: "1.1", date: null, installed: true, sections: [] },
    ],
  }));
  assert.match(html, /<details[^>]*open=""[^>]*><summary><strong>Version 1\.2<\/strong>/);
  assert.match(html, /rel-new">New</);
  assert.match(html, /<h5>New<\/h5><ul><li>One-click update<\/li><\/ul>/);
  assert.match(html, />Installed</);
  assert.match(html, /No notes were published/);
});
