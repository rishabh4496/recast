import { useEffect, useRef, useState } from "react";
import { Menu } from "../ui/Menu";
import { Button } from "../ui/ui";
import { useStore } from "../store";
import "./projects.css";

type Pending = { kind: "open"; id: string } | { kind: "new" } | { kind: "delete"; id: string; name: string };

const size = (bytes: number) => bytes < 1024 ** 2 ? `${Math.max(1, Math.round(bytes / 1024))} KB`
  : bytes < 1024 ** 3 ? `${(bytes / 1024 ** 2).toFixed(1)} MB` : `${(bytes / 1024 ** 3).toFixed(1)} GB`;
const changed = (stamp: number) => {
  const minutes = Math.max(0, Math.floor((Date.now() / 1000 - stamp) / 60));
  if (minutes < 1) return "changed just now";
  if (minutes < 60) return `changed ${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `changed ${hours} hour${hours === 1 ? "" : "s"} ago`;
  const days = Math.floor(hours / 24);
  return `changed ${days} day${days === 1 ? "" : "s"} ago`;
};

export function ProjectMenu() {
  const id = useStore((state) => state.projectId), name = useStore((state) => state.projectName);
  const dirty = useStore((state) => state.projectDirty), projects = useStore((state) => state.projects);
  const save = useStore((state) => state.saveProject), saveAs = useStore((state) => state.saveProjectAs);
  const open = useStore((state) => state.openProject), rename = useStore((state) => state.renameProject);
  const remove = useStore((state) => state.deleteProject), newProject = useStore((state) => state.newProject);
  // Files and faces that are in no project yet would be gone as well, so that is asked about too.
  const atRisk = useStore((state) => state.projectDirty || (!state.projectId && state.sources.length + state.targets.length > 0));
  const [saveName, setSaveName] = useState(""), [renameName, setRenameName] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const root = useRef<HTMLDivElement>(null), saveField = useRef<HTMLInputElement>(null), dialog = useRef<HTMLElement>(null);
  useEffect(() => { setRenameName(""); }, [id]);
  useEffect(() => {
    if (!pending) return;
    const clearOutside = (event: PointerEvent) => {
      // A press anywhere else, the menu button included, drops the question. Otherwise it comes back when the menu reopens.
      if (!dialog.current?.contains(event.target as Node)) setPending(null);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        setPending(null);
        return;
      }
      if (event.key === "Tab" && dialog.current) {
        const buttons = Array.from(dialog.current.querySelectorAll<HTMLElement>("button:not([disabled]), [tabindex]:not([tabindex=\"-1\"])"));
        if (!buttons.length) return;
        const first = buttons[0], last = buttons[buttons.length - 1];
        const active = document.activeElement;
        if (event.shiftKey && (!dialog.current.contains(active) || active === first)) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && (!dialog.current.contains(active) || active === last)) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    addEventListener("pointerdown", clearOutside);
    addEventListener("keydown", onKeyDown, true);
    return () => {
      removeEventListener("pointerdown", clearOutside);
      removeEventListener("keydown", onKeyDown, true);
    };
  }, [pending]);

  return (
    <div className="project-menu-wrap" ref={root}>
      <Menu icon="files" label={`${name}${dirty ? " \u2022" : ""}`} hint={dirty ? "Project has unsaved changes" : "Save and open projects"} wide>
      {(close) => {
        const requestOpen = (projectId: string) => {
          if (atRisk) setPending({ kind: "open", id: projectId });
          else { void open(projectId); close(); }
        };
        const requestNew = () => {
          if (atRisk) setPending({ kind: "new" });
          else { void newProject(); close(); }
        };
        const confirm = () => {
          const action = pending;
          setPending(null);
          close();
          if (action?.kind === "open") void open(action.id);
          else if (action?.kind === "new") void newProject();
          else if (action?.kind === "delete") void remove(action.id);
        };

        return (
          <div className="project-menu">
            <header className="project-menu-head">
              <div>
                <h2>Project</h2>
                <p>{dirty ? "You have changes to save" : id ? "Saved on this computer" : "Start a project or save this Studio"}</p>
              </div>
              <div className="project-menu-actions">
                <Button look="solid" emoji={"\u{1F4BE}"} onClick={() => { void save(); close(); }}>Save</Button>
                <Button look="soft" emoji={"\u2728"} onClick={requestNew}>New</Button>
              </div>
            </header>

            <div className="project-menu-tools">
              <form className="project-name-form" onSubmit={(event) => {
                event.preventDefault();
                const submitted = saveName;
                void saveAs(submitted).then((saved) => {
                  if (saved) setSaveName((current) => current === submitted ? "" : current);
                  saveField.current?.focus();
                });
              }}>
                <label htmlFor="project-save-name">Save as</label>
                <input id="project-save-name" ref={saveField} value={saveName} maxLength={120} placeholder="Name this project" onChange={(event) => setSaveName(event.target.value)} />
                <Button type="submit" emoji={"\u2795"} disabled={!saveName.trim()}>Save a copy</Button>
              </form>
              <form className="project-name-form" onSubmit={(event) => {
                event.preventDefault();
                const submitted = renameName;
                void rename(submitted).then((ok) => {
                  if (ok) setRenameName((current) => current === submitted ? "" : current);
                });
              }}>
                <label htmlFor="project-rename-name">Rename</label>
                <input id="project-rename-name" value={renameName} maxLength={120} placeholder={name} disabled={!id}
                  onFocus={() => { if (!renameName) setRenameName(name); }} onChange={(event) => setRenameName(event.target.value)} />
                <Button type="submit" emoji={"\u270F\uFE0F"} disabled={!id || !renameName.trim()}>Rename</Button>
                {id && <Button look="ghost" className="project-delete" emoji={"\u{1F5D1}\uFE0F"}
                  onClick={() => setPending({ kind: "delete", id, name })}>Delete</Button>}
              </form>
            </div>

            <section className="project-list" aria-labelledby="project-list-title">
              <div className="project-list-head">
                <h3 id="project-list-title">Open a project</h3>
                <span>{projects.length}</span>
              </div>
              {projects.length ? (
                <div className="project-cards">
                  {projects.map((project) => (
                    <button key={project.id} type="button" className="project-card" aria-current={project.id === id ? "true" : undefined}
                      onClick={() => requestOpen(project.id)}>
                      <img src={project.thumb} alt="" loading="lazy" />
                      <span className="project-card-main">
                        <strong>{project.name}</strong>
                        <small>{project.files.length ? project.files.join(" | ") : "No files"}</small>
                        <small>{project.faces} face{project.faces === 1 ? "" : "s"} | {size(project.bytes)} | {changed(project.updated)}</small>
                      </span>
                      <span className="project-card-open" aria-hidden>{"\u2197"}</span>
                    </button>
                  ))}
                </div>
              ) : <p className="project-empty">No saved projects yet.</p>}
            </section>

            {pending && <div className="project-confirm-backdrop">
              <section ref={dialog} className="project-confirm" role="dialog" aria-modal="true" aria-labelledby="project-confirm-title" aria-describedby="project-confirm-copy">
                <h2 id="project-confirm-title">{pending.kind === "delete" ? "Delete project?" : pending.kind === "new" ? "Start a new project?" : "Open this project?"}</h2>
                <p id="project-confirm-copy">{pending.kind === "delete" ? `Delete ${pending.name}? This cannot be undone.`
                  : pending.kind === "new" ? "Your unsaved Studio changes will be replaced."
                    : "Your unsaved Studio changes will be replaced by the saved project."}</p>
                <div className="project-confirm-actions">
                  <Button autoFocus look="soft" onClick={() => setPending(null)}>Keep working</Button>
                  <Button look="solid" onClick={confirm}>{pending.kind === "delete" ? "Delete project" : pending.kind === "new" ? "Start new" : "Open project"}</Button>
                </div>
              </section>
            </div>}
          </div>
        );
      }}
      </Menu>
    </div>
  );
}
