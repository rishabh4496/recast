import type { ConvertProfile } from "./helpers";
import "./profiles.css";

export function ConverterProfileDetails({ profile, id, hidden = false }: {
  profile: ConvertProfile;
  id: string;
  hidden?: boolean;
}) {
  return (
    <div id={id} className="cvt-profile-details" role="region" aria-label={`Details about ${profile.shortTitle}`} hidden={hidden}>
      <section>
        <h4>What it achieves</h4>
        <ul>{profile.achieves.map((item) => <li key={item}>{item}</li>)}</ul>
      </section>
      <section>
        <h4>Estimated size by video length</h4>
        <p>{profile.lengthGuide}</p>
        <p className="cvt-estimate-note">Planning estimate only. The live estimate uses the selected video and can differ. Resolution, motion, grain, audio, encoder availability, and conversion settings can change the final size.</p>
      </section>
      <section>
        <h4>Downgrades &amp; tradeoffs</h4>
        <ul>{profile.downgrades.map((item) => <li key={item}>{item}</li>)}</ul>
      </section>
    </div>
  );
}
