import { Icon } from "../ui/Icons";

export function PhoneLiteToggle({ enabled, onChange }: {
  enabled: boolean;
  onChange: (enabled: boolean) => void;
}) {
  return (
    <button
      type="button"
      className="ph-lite-toggle"
      aria-pressed={enabled}
      title={enabled
        ? "Lite mode is on. Animations are off. Click to turn them back on."
        : "Lite mode. Turn animations off."}
      onClick={() => onChange(!enabled)}
    >
      <Icon name="lite" size={18} className="ph-lite-toggle-icon" />
      <span>Lite mode</span>
    </button>
  );
}
