import { useState, type FormEvent } from "react";
import type { Preset } from "../api/types";
import { setupFor, useStore } from "../store";
import { Button } from "../ui/ui";
import { summariseOptions } from "./format";

const DEFAULT_EMOJI = "🎛️";
const fallbackEmoji = (emoji: string) => emoji.trim() || DEFAULT_EMOJI;

export function PresetsSection() {
  const presets = useStore((s) => s.presets), catalogue = useStore((s) => s.catalogue);
  const setup = useStore((s) => setupFor(s, s.targetId)), options = useStore((s) => s.options);
  const savePreset = useStore((s) => s.savePreset), changePreset = useStore((s) => s.changePreset);
  const deletePreset = useStore((s) => s.deletePreset), setOptions = useStore((s) => s.setOptions);
  const setPage = useStore((s) => s.setPage), toast = useStore((s) => s.toast);

  const [name, setName] = useState(""), [emoji, setEmoji] = useState(DEFAULT_EMOJI), [saving, setSaving] = useState(false);
  const [editing, setEditing] = useState<{ id: string; name: string; emoji: string } | null>(null);
  const [editSaving, setEditSaving] = useState(false);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    const clean = name.trim(), cleanEmoji = fallbackEmoji(emoji);
    if (!clean || !setup || saving) return;
    const beforeIds = new Set(useStore.getState().presets.map((item) => item.id));
    setSaving(true);
    await savePreset(clean, cleanEmoji, setup.options);
    setSaving(false);
    const stored = useStore.getState().presets, last = stored[stored.length - 1];
    if (last && !beforeIds.has(last.id) && last.name === clean && last.emoji === cleanEmoji) {
      setName("");
      setEmoji(DEFAULT_EMOJI);
      toast(`Saved “${clean}” as a preset`, "success");
    }
  };

  const apply = (preset: Preset) => {
    setOptions(preset.options);
    toast(`Applied “${preset.name}” to the studio`, "success");
  };

  const startEdit = (preset: Preset) => {
    setConfirming(null);
    setEditing({ id: preset.id, name: preset.name, emoji: fallbackEmoji(preset.emoji) });
  };

  const saveEdit = async (event: FormEvent) => {
    event.preventDefault();
    if (!editing || editSaving) return;
    const preset = presets.find((item) => item.id === editing.id);
    const clean = editing.name.trim(), cleanEmoji = fallbackEmoji(editing.emoji);
    if (!preset) { setEditing(null); return; }
    if (!clean || (clean === preset.name && cleanEmoji === preset.emoji)) { if (clean) setEditing(null); return; }
    setEditSaving(true);
    await changePreset({ ...preset, name: clean, emoji: cleanEmoji });
    setEditSaving(false);
    const stored = useStore.getState().presets.find((item) => item.id === preset.id);
    if (stored && stored.name === clean && stored.emoji === cleanEmoji) {
      setEditing(null);
      toast(`Saved “${clean}”`, "success");
    }
  };

  const remove = async (preset: Preset) => {
    if (deleting !== null) return;
    setDeleting(preset.id);
    await deletePreset(preset.id);
    setDeleting(null);
    if (!useStore.getState().presets.some((item) => item.id === preset.id)) {
      setConfirming((current) => (current === preset.id ? null : current));
      toast(`Deleted “${preset.name}”`);
    }
  };

  return (
    <section className="set-section" aria-labelledby="set-h-presets">
      <header className="set-section-head">
        <h2 id="set-h-presets"><span aria-hidden>🎛️</span> Presets</h2>
        <p>Save swap settings you like and put them back on the studio stage with one click.</p>
      </header>

      <div className="set-block">
        <h3 className="set-h3">Save the studio settings now</h3>
        <div className="set-card set-stack">
          <p className="set-hint">
            {setup ? `On the studio stage right now: ${summariseOptions(setup.options, catalogue)}. The face card you picked is not part of a preset.`
              : "Waiting for the studio settings to load."}
          </p>
          <form className="set-preset-new" onSubmit={(event) => void save(event)}>
            <label className="set-sr" htmlFor="set-new-emoji">Emoji for the new preset</label>
            <input id="set-new-emoji" className="set-input set-input-emoji" value={emoji} maxLength={16} title="Emoji" onChange={(event) => setEmoji(event.target.value)} />
            <label className="set-sr" htmlFor="set-new-name">Name for the new preset</label>
            <input id="set-new-name" className="set-input" value={name} maxLength={60} placeholder="Name, like Soft glow" autoComplete="off" onChange={(event) => setName(event.target.value)} />
            <Button type="submit" look="solid" emoji="💾" disabled={!name.trim() || !setup || saving}>{saving ? "Saving…" : "Save as preset"}</Button>
          </form>
        </div>
      </div>

      <div className="set-block">
        <h3 className="set-h3">Saved presets {presets.length > 0 && <span className="set-count">{presets.length}</span>}</h3>
        {presets.length === 0 ? (
          <div className="set-card set-empty">
            <span className="set-empty-emoji" aria-hidden>🎛️</span>
            <h4 className="set-h3">No presets yet</h4>
            <p>Set up a swap you like in the studio, then save it above. It will be waiting here the next time.</p>
            <Button emoji="🎬" onClick={() => setPage("studio")}>Open the studio</Button>
          </div>
        ) : (
          <ul className="set-presets">
            {presets.map((preset) => {
              const isEditing = editing?.id === preset.id, isConfirming = confirming === preset.id, busy = deleting === preset.id;
              return (
                <li key={preset.id} className="set-preset" data-editing={isEditing || undefined} data-confirming={isConfirming || undefined}>
                  {isEditing && editing ? (
                    <form className="set-preset-edit" onSubmit={(event) => void saveEdit(event)}
                      onKeyDown={(event) => { if (event.key === "Escape" && !editSaving) { event.preventDefault(); setEditing(null); } }}>
                      <label className="set-sr" htmlFor={`set-emoji-${preset.id}`}>Emoji for {preset.name}</label>
                      <input id={`set-emoji-${preset.id}`} className="set-input set-input-emoji" value={editing.emoji} maxLength={16} title="Emoji"
                        onChange={(event) => setEditing({ ...editing, emoji: event.target.value })} />
                      <label className="set-sr" htmlFor={`set-name-${preset.id}`}>Name for {preset.name}</label>
                      <input id={`set-name-${preset.id}`} className="set-input" value={editing.name} maxLength={60} autoFocus
                        onChange={(event) => setEditing({ ...editing, name: event.target.value })} />
                      <div className="set-row-actions">
                        <Button type="submit" look="solid" emoji="💾" disabled={!editing.name.trim() || editSaving}>{editSaving ? "Saving…" : "Save"}</Button>
                        <Button emoji="✖️" disabled={editSaving} onClick={() => setEditing(null)}>Cancel</Button>
                      </div>
                    </form>
                  ) : (
                    <>
                      <div className="set-preset-main">
                        <span className="set-preset-emoji" aria-hidden>{fallbackEmoji(preset.emoji)}</span>
                        <div className="set-preset-text">
                          <strong>{preset.name}</strong>
                          <small>{summariseOptions(preset.options, catalogue)}</small>
                        </div>
                        <div className="set-row-actions">
                          <Button look="solid" emoji="✨" disabled={!options || busy} title="Use these settings on the clip in the studio" onClick={() => apply(preset)}>Apply</Button>
                          <Button emoji="✏️" disabled={busy || editSaving} title="Change the name or emoji" aria-label={`Rename ${preset.name} or change its emoji`} onClick={() => startEdit(preset)}>Rename</Button>
                          <Button emoji="🗑️" disabled={deleting !== null} aria-label={`Delete ${preset.name}`} onClick={() => { setEditing(null); setConfirming(preset.id); }}>Delete</Button>
                        </div>
                      </div>
                      {isConfirming && (
                        <div className="set-confirm" role="group" aria-label={`Delete ${preset.name}`}>
                          <p><span aria-hidden>⚠️</span> Delete “{preset.name}” for good? This cannot be brought back.</p>
                          <div className="set-row-actions">
                            <Button className="set-danger-btn" emoji="🗑️" disabled={busy} onClick={() => void remove(preset)}>{busy ? "Deleting…" : "Delete for good"}</Button>
                            <Button emoji="✋" disabled={busy} onClick={() => setConfirming(null)}>Keep</Button>
                          </div>
                        </div>
                      )}
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </section>
  );
}
