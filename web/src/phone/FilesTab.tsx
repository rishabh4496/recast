import { useCallback, useEffect, useRef, useState } from "react";
import { api, sharedFileUrl, sharedThumbUrl } from "../api/client";
import type { SharedFile, SharedFolder, Target } from "../api/types";
import { formatBytes } from "../settings/format";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { saveFile } from "./bridge";
import { timeAgo } from "./format";
import { pushBackStep } from "./history";
import { Sheet } from "./Sheet";
import { ConvertSheet } from "./ConvertSheet";

type Location = { folder: SharedFolder; path: string };

function joinPath(base: string, name: string): string {
  return base ? `${base}/${name}` : name;
}

function splitCrumbs(path: string): { label: string; path: string }[] {
  if (!path) return [];
  const parts = path.split("/").filter(Boolean);
  return parts.map((label, index) => ({ label, path: parts.slice(0, index + 1).join("/") }));
}

export function FilesTab({ onOpenSwap, onOpenResults }: { onOpenSwap: () => void; onOpenResults: () => void }) {
  const phonesChanged = useStore((s) => s.phonesChanged);
  const results = useStore((s) => s.results);
  const outputFolder = useStore((s) => s.settings?.output_folder ?? "");
  const acceptTargets = useStore((s) => s.acceptTargets);
  const acceptSources = useStore((s) => s.acceptSources);
  const selectTarget = useStore((s) => s.selectTarget);
  const toast = useStore((s) => s.toast);

  const [folders, setFolders] = useState<SharedFolder[] | null>(null);
  const [foldersError, setFoldersError] = useState<string | null>(null);

  const [loc, setLoc] = useState<Location | null>(null);
  const [entries, setEntries] = useState<SharedFile[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [moreError, setMoreError] = useState<string | null>(null);
  // Counts the listings asked for. An answer that is not for the newest one is dropped, so a slow folder cannot overwrite the one on screen.
  const listSeq = useRef(0);

  const [viewing, setViewing] = useState<{ folder: SharedFolder; path: string; entry: SharedFile } | null>(null);
  const [openingAs, setOpeningAs] = useState<"target" | "source" | "convert" | null>(null);
  const [compressing, setCompressing] = useState<{ target: Target; size: number } | null>(null);
  const viewingKeyRef = useRef<string | null>(null);
  viewingKeyRef.current = viewing ? `${viewing.folder.id}:${viewing.path}` : null;
  const foldersSeq = useRef(0);

  // Track pushed history steps so navigating via UI cleans them up accurately.
  const backSteps = useRef<(() => void)[]>([]);

  const loadFolders = useCallback(async () => {
    const seq = ++foldersSeq.current;
    setFolders(null);
    setFoldersError(null);
    try {
      const list = await api.sharedFolders();
      if (seq !== foldersSeq.current) return;
      setFolders(list);
    } catch (error) {
      if (seq !== foldersSeq.current) return;
      setFoldersError(error instanceof Error ? error.message : "Could not load shared folders.");
      setFolders([]);
    }
  }, []);

  useEffect(() => {
    void loadFolders();
    return () => {
      foldersSeq.current++;
    };
  }, [loadFolders, phonesChanged]);

  const loadList = useCallback(async (folder: SharedFolder, path: string, offset = 0, append = false) => {
    const seq = ++listSeq.current;
    if (append) {
      setLoadingMore(true);
      setMoreError(null);
    } else {
      setLoading(true);
      setListError(null);
    }
    try {
      const res = await api.sharedList(folder.id, path, offset);
      if (seq !== listSeq.current) return; // another folder or page was asked for since
      setEntries((prev) => (append ? [...prev, ...res.entries] : res.entries));
      setTotal(res.total);
    } catch (error) {
      if (seq !== listSeq.current) return;
      const message = error instanceof Error ? error.message : "Could not open this folder.";
      if (append) {
        // The files already on screen stay; only the next page failed.
        setMoreError(message);
      } else {
        setListError(message);
        setEntries([]);
        setTotal(0);
      }
    } finally {
      if (seq === listSeq.current) {
        setLoading(false);
        setLoadingMore(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!loc) return;
    void loadList(loc.folder, loc.path, 0, false);
    // Leaving this location, or leaving the tab, drops any answer that is still on its way.
    return () => {
      listSeq.current++;
    };
  }, [loc, loadList]);

  useEffect(() => {
    return () => {
      // Unwind any remaining folder history cleanups when leaving Files tab.
      while (backSteps.current.length) backSteps.current.pop()?.();
    };
  }, []);

  const stepInto = (next: Location) => {
    const prev = loc;
    const undo = pushBackStep(() => {
      backSteps.current.pop();
      setLoc(prev);
    });
    backSteps.current.push(undo);
    setLoc(next);
  };

  const goUp = () => {
    if (!loc) return;
    if (backSteps.current.length > 0) {
      window.history.back();
      return;
    }
    if (!loc.path) {
      setLoc(null);
      return;
    }
    const parts = loc.path.split("/").filter(Boolean);
    parts.pop();
    setLoc({ folder: loc.folder, path: parts.join("/") });
  };

  const jumpToRoot = () => {
    while (backSteps.current.length) backSteps.current.pop()?.();
    setLoc(null);
    setEntries([]);
    setTotal(0);
  };

  const jumpToPath = (folder: SharedFolder, path: string) => {
    if (loc?.folder.id === folder.id && loc.path === path) return;
    const targetDepth = path ? path.split("/").filter(Boolean).length + 1 : 1;
    while (backSteps.current.length > targetDepth) backSteps.current.pop()?.();
    setLoc({ folder, path });
  };

  const handleOpen = async (as: "target" | "source") => {
    if (!viewing) return;
    const requestedKey = `${viewing.folder.id}:${viewing.path}`;
    setOpeningAs(as);
    try {
      const res = await api.openShared(viewing.folder.id, viewing.path, as);
      const stillViewing = viewingKeyRef.current === requestedKey;
      if (as === "target") {
        if (!res.target) throw new Error("Could not open that file.");
        acceptTargets([res.target]);
        if (stillViewing) {
          selectTarget(res.target.id);
          toast(`Opened ${res.target.name}`, "success");
          setViewing(null);
          onOpenSwap();
        }
      } else {
        if (!res.sources?.length) throw new Error("Could not find a face in that file.");
        acceptSources(res.sources);
        if (stillViewing) {
          toast(`Face ready: ${res.sources[0].name}`, "success");
          setViewing(null);
          onOpenSwap();
        }
      }
    } catch (error) {
      toast(error instanceof Error ? error.message : "Could not open that file", "error");
    } finally {
      setOpeningAs(null);
    }
  };

  const handleCompress = async () => {
    if (!viewing || viewing.entry.kind !== "video") return;
    const requestedKey = `${viewing.folder.id}:${viewing.path}`;
    const size = viewing.entry.size;
    setOpeningAs("convert");
    try {
      const res = await api.openShared(viewing.folder.id, viewing.path, "target");
      if (!res.target) throw new Error("Could not open that video.");
      acceptTargets([res.target]);
      if (viewingKeyRef.current === requestedKey) {
        setCompressing({ target: res.target, size });
        setViewing(null);
      }
    } catch (error) {
      toast(error instanceof Error ? error.message : "Could not open that video", "error");
    } finally { setOpeningAs(null); }
  };

  const crumbs = loc ? splitCrumbs(loc.path) : [];

  return (
    <div className="ph-tab-content ph-files">
      {!loc ? (
        <>
          <section className="ph-card ph-output-folder-card" aria-label="Recast output folder">
            <div className="ph-output-folder-icon" aria-hidden>📂</div>
            <div className="ph-output-folder-copy">
              <h2>Recast output folder</h2>
              <p>Saved on the paired computer. Browse the files here, then save or share them to your phone.</p>
              {outputFolder && <code className="ph-output-folder-path" title={outputFolder}>{outputFolder}</code>}
              <small className="ph-muted">{results.length} {results.length === 1 ? "file" : "files"} available</small>
            </div>
            <Button look="solid" onClick={onOpenResults}>Browse outputs</Button>
          </section>
          <section className="ph-card ph-files-shell">
            <header className="ph-card-head">
              <h2><span aria-hidden>📁</span> Computer files</h2>
              <button type="button" className="ph-mini-btn" onClick={() => void loadFolders()}>
                <span aria-hidden>🔄</span> Refresh
              </button>
            </header>

          {folders === null ? (
            <p className="ph-muted ph-center-pad">Loading shared folders…</p>
          ) : foldersError ? (
            <div className="ph-empty-inline">
              <span aria-hidden>⚠️</span>
              <p>{foldersError}</p>
              <Button look="soft" emoji="🔄" onClick={() => void loadFolders()}>Try again</Button>
            </div>
          ) : folders.length === 0 ? (
            <div className="ph-empty-inline">
              <span className="ph-empty-emoji" aria-hidden>📂</span>
              <h3>No shared folders yet</h3>
              <p>On your computer, open <strong>Settings → Phone</strong> and share a folder with photos or videos to see it here.</p>
            </div>
          ) : (
            <ul className="ph-folder-list">
              {folders.map((folder) => (
                <li key={folder.id}>
                  <button
                    type="button"
                    className={`ph-folder-row${folder.missing ? " is-missing" : ""}`}
                    disabled={folder.missing}
                    onClick={() => stepInto({ folder, path: "" })}
                  >
                    <span className="ph-folder-icon" aria-hidden>{folder.missing ? "⚠️" : "📁"}</span>
                    <span className="ph-folder-text">
                      <strong>{folder.name}</strong>
                      <small>{folder.missing ? "Folder not found on your computer" : "Tap to browse"}</small>
                    </span>
                    <span className="ph-chevron" aria-hidden>›</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          </section>
        </>
      ) : (
        <section className="ph-card ph-files-shell">
          <div className="ph-breadcrumb-bar">
            <button type="button" className="ph-back-btn" aria-label="Go up one folder" onClick={goUp}>
              ‹ Back
            </button>
            <nav className="ph-crumbs" aria-label="Folder path">
              <button type="button" onClick={jumpToRoot}>Folders</button>
              <span aria-hidden>/</span>
              <button
                type="button"
                aria-current={crumbs.length === 0 ? "page" : undefined}
                onClick={() => jumpToPath(loc.folder, "")}
              >
                {loc.folder.name}
              </button>
              {crumbs.map((crumb, index) => (
                <span key={crumb.path} className="ph-crumb-seg">
                  <span aria-hidden>/</span>
                  <button
                    type="button"
                    aria-current={index === crumbs.length - 1 ? "page" : undefined}
                    onClick={() => jumpToPath(loc.folder, crumb.path)}
                  >
                    {crumb.label}
                  </button>
                </span>
              ))}
            </nav>
          </div>

          {loading ? (
            <p className="ph-muted ph-center-pad">Loading files…</p>
          ) : listError ? (
            <div className="ph-empty-inline">
              <span aria-hidden>⚠️</span>
              <p>{listError}</p>
              <Button look="soft" emoji="🔄" onClick={() => void loadList(loc.folder, loc.path, 0, false)}>Try again</Button>
            </div>
          ) : entries.length === 0 ? (
            <div className="ph-empty-inline">
              <span className="ph-empty-emoji" aria-hidden>📭</span>
              <p>This folder is empty.</p>
            </div>
          ) : (
            <>
              <div className="ph-files-grid">
                {entries.map((entry) => {
                  const fullPath = joinPath(loc.path, entry.name);
                  if (entry.kind === "folder") {
                    return (
                      <button
                        key={fullPath}
                        type="button"
                        className="ph-file-tile ph-tile-folder"
                        onClick={() => stepInto({ folder: loc.folder, path: fullPath })}
                      >
                        <div className="ph-file-thumb ph-thumb-icon">
                          <span aria-hidden>📁</span>
                        </div>
                        <span className="ph-file-name">{entry.name}</span>
                      </button>
                    );
                  }
                  return (
                    <button
                      key={fullPath}
                      type="button"
                      className="ph-file-tile"
                      onClick={() => setViewing({ folder: loc.folder, path: fullPath, entry })}
                    >
                      <div className="ph-file-thumb">
                        <img src={sharedThumbUrl(loc.folder.id, fullPath)} alt="" loading="lazy" />
                        {entry.kind === "video" && <span className="ph-badge-corner" aria-label="Video">▶</span>}
                        {entry.kind === "faceset" && <span className="ph-badge-corner" aria-label="Face set">🙂</span>}
                      </div>
                      <span className="ph-file-name">{entry.name}</span>
                    </button>
                  );
                })}
              </div>

              {entries.length < total && (
                <div className="ph-load-more">
                  {moreError && <p className="ph-small-note ph-text-bad" role="alert">{moreError}</p>}
                  <Button
                    look="soft"
                    disabled={loadingMore}
                    emoji={loadingMore ? "⏳" : "⬇️"}
                    onClick={() => void loadList(loc.folder, loc.path, entries.length, true)}
                  >
                    {loadingMore ? "Loading…" : moreError ? "Try again" : `Load more (${total - entries.length} left)`}
                  </Button>
                </div>
              )}
            </>
          )}
        </section>
      )}

      {/* Big File Viewer Sheet */}
      <Sheet
        open={Boolean(viewing)}
        onClose={() => setViewing(null)}
        title={viewing?.entry.name}
        emoji={viewing?.entry.kind === "video" ? "🎬" : viewing?.entry.kind === "faceset" ? "🙂" : "🖼️"}
        full
      >
        {viewing && (
          <div className="ph-file-viewer">
            <div className="ph-viewer-stage">
              {viewing.entry.kind === "video" ? (
                <video
                  src={sharedFileUrl(viewing.folder.id, viewing.path)}
                  poster={sharedThumbUrl(viewing.folder.id, viewing.path)}
                  controls
                  playsInline
                  preload="metadata"
                  className="ph-viewer-media"
                />
              ) : (
                <img
                  src={viewing.entry.kind === "image"
                    ? sharedFileUrl(viewing.folder.id, viewing.path)
                    : sharedThumbUrl(viewing.folder.id, viewing.path)}
                  alt={viewing.entry.name}
                  className="ph-viewer-media"
                />
              )}
            </div>
            <p className="ph-viewer-meta">
              {formatBytes(viewing.entry.size)} · {timeAgo(viewing.entry.modified)}
            </p>
            <div className="ph-viewer-actions">
              {viewing.entry.kind === "video" && <Button look="soft" disabled={openingAs !== null} onClick={() => void handleCompress()}>
                {openingAs === "convert" ? "Opening…" : "Compress"}
              </Button>}
              {viewing.entry.kind !== "faceset" && (
                <Button
                  look="solid"
                  emoji="🚀"
                  disabled={openingAs !== null}
                  onClick={() => void handleOpen("target")}
                >
                  {openingAs === "target" ? "Opening…" : "Swap this"}
                </Button>
              )}
              <Button
                look={viewing.entry.kind === "faceset" ? "solid" : "soft"}
                emoji="🙂"
                disabled={openingAs !== null}
                onClick={() => void handleOpen("source")}
              >
                {openingAs === "source" ? "Opening…" : "Use as face"}
              </Button>
              <Button
                look="soft"
                emoji="⬇️"
                onClick={() => {
                  saveFile(sharedFileUrl(viewing.folder.id, viewing.path, true), viewing.entry.name);
                  toast("Saving to your phone", "info");
                }}
              >
                Save to phone
              </Button>
            </div>
          </div>
        )}
      </Sheet>
      <ConvertSheet open={Boolean(compressing)} onClose={() => setCompressing(null)} sourceKind="target"
        sourceId={compressing?.target.id ?? ""} name={compressing?.target.name ?? "Video"} size={compressing?.size} />
    </div>
  );
}
