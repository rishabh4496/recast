import { useId, useState, type FormEvent } from "react";
import type { Preset, SwapOptions } from "../api/types";
import { QUICK_LOOKS } from "../controls/modelInfo";
import { useStore } from "../store";
import { Button, Panel } from "../ui/ui";

export function PresetBar({ targetIds }: { targetIds: string[] }) {
  const nameId = useId();
  const emojiId = useId();
  const [name, setName] = useState("");
  const [emoji, setEmoji] = useState("✨");
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [renameName, setRenameName] = useState("");
  const presets = useStore((s) => s.presets);
  const setups = useStore((s) => s.setups);
  const shared = useStore((s) => s.shared);
  const editClips = useStore((s) => s.editClips);
  const savePreset = useStore((s) => s.savePreset);
  const changePreset = useStore((s) => s.changePreset);
  const deletePreset = useStore((s) => s.deletePreset);
  const activeSetup = targetIds.length ? setups[targetIds[0]] ?? shared : shared;

  const applyOptions = (options: Partial<SwapOptions>) => editClips(targetIds, { options });
  const applyPreset = (preset: Preset) => applyOptions(preset.options);
  const saveCurrent = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const cleanName = name.trim();
    if (!cleanName || !activeSetup) return;
    void savePreset(cleanName, emoji.trim() || "✨", activeSetup.options);
    setName("");
  };
  const updatePreset = (preset: Preset) => {
    if (activeSetup) void changePreset({ ...preset, options: activeSetup.options });
  };
  const startRename = (preset: Preset) => {
    setRenaming(preset.id);
    setRenameName(preset.name);
  };
  const saveRename = (preset: Preset) => {
    const cleanName = renameName.trim();
    if (!cleanName) return;
    void changePreset({ ...preset, name: cleanName });
    setRenaming(null);
  };
  const removePreset = (preset: Preset) => {
    if (confirmDelete === preset.id) {
      setConfirmDelete(null);
      void deletePreset(preset.id);
    } else {
      setConfirmDelete(preset.id);
    }
  };

  return (
    <Panel className="bat-preset-panel">
      <header className="bat-section-head">
        <div>
          <h2><span aria-hidden>✨</span> Presets</h2>
          <p>Set many things at once, or keep these settings for later.</p>
        </div>
      </header>

      <div className="bat-preset-group">
        <h3>Quick looks</h3>
        <div className="bat-preset-list" role="group" aria-label="Quick looks">
          {QUICK_LOOKS.map((look) => (
            <Button key={look.id} className="bat-preset-quick" emoji={look.emoji}
              aria-label={`${look.label} quick look`} onClick={() => applyOptions(look.patch)}>
              {look.label}
            </Button>
          ))}
        </div>
      </div>

      <form className="bat-preset-save" onSubmit={saveCurrent}>
        <label htmlFor={nameId}>Preset name</label>
        <div className="bat-preset-save-row">
          <input id={nameId} type="text" value={name} maxLength={48} placeholder="Name this setup"
            onChange={(event) => setName(event.target.value)} />
          <label className="bat-emoji-field" htmlFor={emojiId}>Emoji</label>
          <input id={emojiId} className="bat-preset-emoji" type="text" value={emoji} maxLength={8} aria-label="Preset emoji"
            onChange={(event) => setEmoji(event.target.value)} />
          <Button type="submit" look="solid" emoji="💾" disabled={!activeSetup || !name.trim()}>Save preset</Button>
        </div>
        {targetIds.length > 1 && <p>Saves the settings of the first ticked clip.</p>}
      </form>

      <div className="bat-preset-group">
        <h3>Saved presets</h3>
        {presets.length === 0 ? (
          <p className="bat-preset-empty">No saved presets yet. Name a setup above to keep it here.</p>
        ) : (
          <div className="bat-preset-list">
            {presets.map((preset) => (
              <article key={preset.id} className="bat-preset-card">
                {renaming === preset.id ? (
                  <>
                    <label className="bat-sr-only" htmlFor={`bat-rename-${preset.id}`}>New name for {preset.name}</label>
                    <input id={`bat-rename-${preset.id}`} className="bat-preset-rename" value={renameName} maxLength={48}
                      onChange={(event) => setRenameName(event.target.value)} />
                    <Button look="soft" emoji="✅" disabled={!renameName.trim()} onClick={() => saveRename(preset)}>Save name</Button>
                    <Button look="ghost" onClick={() => setRenaming(null)}>Keep current name</Button>
                  </>
                ) : (
                  <>
                    <Button className="bat-preset-apply" emoji={preset.emoji} onClick={() => applyPreset(preset)} title={`Apply ${preset.name} to the current edit selection`}>
                      {preset.name}
                    </Button>
                    <Button className="bat-preset-update" emoji="🔄" disabled={!activeSetup} onClick={() => updatePreset(preset)}
                      title="Replace these saved settings with the current setup">Update setup</Button>
                    <Button look="ghost" emoji="✏️" onClick={() => startRename(preset)}>Rename</Button>
                    <Button className="bat-preset-delete" emoji={confirmDelete === preset.id ? "🗑️" : "✖️"}
                      look={confirmDelete === preset.id ? "solid" : "ghost"} onClick={() => removePreset(preset)}>
                      {confirmDelete === preset.id ? "Delete for good" : "Delete"}
                    </Button>
                  </>
                )}
              </article>
            ))}
          </div>
        )}
      </div>
    </Panel>
  );
}
