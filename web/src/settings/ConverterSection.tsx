import { useState } from "react";
import type { ConvertProfileId } from "../api/types";
import { ConverterProfileDetails } from "../convert/ConverterProfileDetails";
import { CONVERT_PROFILES } from "../convert/helpers";
import { useStore } from "../store";
import { Toggle } from "../ui/ui";

export function ConverterSection() {
  const settings = useStore((state) => state.settings);
  const changeSettings = useStore((state) => state.changeSettings);
  const [openId, setOpenId] = useState<ConvertProfileId | null>(null);
  const defaultId = settings?.converter_profile ?? "a";

  return (
    <section className="set-section" aria-labelledby="set-h-converter">
      <header className="set-section-head">
        <h2 id="set-h-converter"><span aria-hidden>🗜️</span> Converter</h2>
        <p>Choose the video converter Recast starts with. You can still change any setting for a video.</p>
      </header>
      <div className="set-block">
        <h3 className="set-h3">After a swap</h3>
        <Toggle emoji="🔁" label="Convert every finished swap" checked={settings?.auto_convert ?? true}
          hint="The converter chosen below runs as soon as a swap is done. Once the new file is checked, the unconverted swap is deleted, so only one file stays. Drafts and photos are left alone."
          onChange={(auto_convert) => void changeSettings({ auto_convert })} />
      </div>
      <div className="set-block">
        <h3 className="set-h3">Default video converter</h3>
        <div className="set-converter-options" role="radiogroup" aria-label="Default video converter">
          {CONVERT_PROFILES.map((profile) => {
            const selected = defaultId === profile.id;
            const open = openId === profile.id;
            return (
              <article className={`set-converter-card${selected ? " is-selected" : ""}`} key={profile.id}>
                <input className="set-converter-radio" type="radio" name="recast-default-converter-desktop"
                  id={`set-converter-${profile.id}`} value={profile.id} checked={selected}
                  onChange={() => void changeSettings({ converter_profile: profile.id })} />
                <label htmlFor={`set-converter-${profile.id}`} className="set-converter-choice">
                  <span className="cvt-radio-dot" aria-hidden />
                  <span className="set-converter-copy">
                    <strong>{profile.name}{selected && <span className="set-tag" aria-hidden="true">Default</span>}</strong>
                    <small>{profile.sizeCut.split(" (")[0]} · {profile.sizeCut.match(/\((.*)\)/)?.[1]}</small>
                    <small>{profile.lengthGuide.split(" (")[0]}</small>
                  </span>
                </label>
                <button type="button" className="set-converter-info" aria-label={`Details about Converter ${profile.id.toUpperCase()}`}
                  aria-expanded={open} aria-controls={`set-converter-info-${profile.id}`}
                  title="Show what this converter achieves and its tradeoffs"
                  onClick={() => setOpenId(open ? null : profile.id)}>i</button>
                <ConverterProfileDetails profile={profile} id={`set-converter-info-${profile.id}`} hidden={!open} />
              </article>
            );
          })}
        </div>
      </div>
    </section>
  );
}
