type KeyGroup = { title: string; emoji: string; where: string; keys: { keys: string; what: string }[] };

const GROUPS: KeyGroup[] = [
  {
    title: "Timeline", emoji: "🎞️", where: "A video is on the timeline and you are not typing in a box.",
    keys: [
      { keys: "Space", what: "Play or pause (not while a button is focused)" },
      { keys: "← / →", what: "Step one frame" },
      { keys: "Shift + ← / →", what: "Step one second" },
      { keys: "[", what: "Set the start of the trim at this frame" },
      { keys: "]", what: "Set the end of the trim after this frame" },
      { keys: "Home / End", what: "Jump to the start or end of the trim" },
      { keys: "Ctrl + scroll", what: "Zoom around the pointer" },
      { keys: "Scroll", what: "Move sideways along a zoomed timeline" },
    ],
  },
  {
    title: "Editor", emoji: "✂️", where: "The editor page is open and you are not typing in a box.",
    keys: [
      { keys: "Space", what: "Play or pause (not while a button is focused)" },
      { keys: "← / →", what: "Step one frame" },
      { keys: "Shift + ← / →", what: "Step one second" },
      { keys: "S", what: "Split the part at the playhead" },
      { keys: "C", what: "Show or hide the crop frame" },
      { keys: "Delete", what: "Remove the part that is selected" },
      { keys: "Ctrl + Z", what: "Undo" },
      { keys: "Ctrl + Y or Ctrl + Shift + Z", what: "Redo" },
      { keys: "Alt + ← / →", what: "Move the focused part earlier or later" },
      { keys: "← ↑ → ↓ on a crop frame or handle", what: "Move it by 1% (hold Shift for 5%)" },
      { keys: "← / → on the end of a part", what: "Move that end by one frame (hold Shift for one second)" },
      { keys: "Escape", what: "Leave the crop frame" },
      { keys: "Ctrl + scroll", what: "Zoom the parts" },
    ],
  },
  {
    title: "Stage", emoji: "🖼️", where: "A photo or video is on the stage.",
    keys: [
      { keys: "B", what: "Start or stop painting" },
      { keys: "[ / ]", what: "While painting: smaller or larger brush, also Alt + scroll" },
      { keys: "Ctrl + Z", what: "Undo the last stroke of paint" },
      { keys: "Ctrl + Y", what: "Bring it back" },
      { keys: "O (hold)", what: "See the original for a moment" },
      { keys: "+ / -", what: "Zoom in or out" },
      { keys: "0", what: "Fit the picture in the stage" },
      { keys: "1", what: "Show the picture at actual size" },
      { keys: "Scroll or pinch", what: "Zoom around the pointer" },
      { keys: "Drag", what: "Move around a zoomed picture. While painting, hold Shift or use the middle button" },
      { keys: "Double-click", what: "Zoom in on that spot, or fit again" },
    ],
  },
  {
    title: "Terminal", emoji: "🖥️", where: "Click into the terminal first. Ctrl + ` works everywhere.",
    keys: [
      { keys: "Ctrl + `", what: "Show or hide the terminal at the bottom" },
      { keys: "O", what: "Open Recast in the browser" },
      { keys: "P", what: "Pause, or go on. A video goes on where it was" },
      { keys: "S", what: "Stop the swap that runs now. Press it twice" },
      { keys: "R", what: "Open the folder with your results" },
      { keys: "T", what: "Change the colours of the terminal" },
      { keys: "D", what: "Show more or fewer details" },
    ],
  },
  {
    title: "Panels and handles", emoji: "📐", where: "A bar, trim handle, overview bar or split line has focus.",
    keys: [
      { keys: "← / → on a side bar", what: "Resize the panel by 12 pixels (hold Shift for 50)" },
      { keys: "↑ / ↓ on the timeline bar", what: "Resize the timeline by 12 pixels (hold Shift for 50)" },
      { keys: "Home / End on a bar", what: "Make it the smallest or largest it can be" },
      { keys: "Enter on a bar", what: "Back to its normal size" },
      { keys: "← / → on a trim handle", what: "Move that edge by one frame (hold Shift for one second)" },
      { keys: "Home / End on a trim handle", what: "Move that edge to the start or end of the clip" },
      { keys: "← / → on the overview bar", what: "Move the zoomed view along (hold Shift to go farther)" },
      { keys: "← / → on the split line", what: "Move the split line by 2%" },
    ],
  },
  {
    title: "Face cards and menus", emoji: "🎭", where: "On the studio page.",
    keys: [
      { keys: "Alt + ← / →", what: "Move the focused face card earlier or later in the cast" },
      { keys: "Escape", what: "Close an open menu or the shortcut list" },
      { keys: "Ctrl + S", what: "Save the current project" },
    ],
  },
  {
    title: "Choices and mask handles", emoji: "🎚️", where: "Lists of choices, and the handles in the mask editor.",
    keys: [
      { keys: "← / → or ↑ / ↓", what: "Next choice; on a mask handle, a small step" },
      { keys: "Home / End", what: "First or last choice; on a mask handle, the ends" },
      { keys: "Page Up / Page Down", what: "On a mask handle, a big step" },
    ],
  },
];

export function KeysSection() {
  return (
    <section className="set-section" aria-labelledby="set-h-keys">
      <header className="set-section-head">
        <h2 id="set-h-keys"><span aria-hidden>⌨️</span> Keyboard</h2>
        <p>Every key Recast listens for. Keys are only ignored while you are typing in a box.</p>
      </header>
      {GROUPS.map((group) => (
        <div key={group.title} className="set-block">
          <h3 className="set-h3"><span aria-hidden>{group.emoji}</span> {group.title}</h3>
          <p className="set-hint">{group.where}</p>
          <div className="set-card">
            <dl className="set-keys">
              {group.keys.map((item) => (
                <div key={item.keys} className="set-key">
                  <dt><kbd>{item.keys}</kbd></dt>
                  <dd>{item.what}</dd>
                </div>
              ))}
            </dl>
          </div>
        </div>
      ))}
    </section>
  );
}
