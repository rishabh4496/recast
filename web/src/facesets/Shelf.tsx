import { useDeferredValue, useEffect, useMemo, useRef, useState, type ChangeEvent, type FormEvent, type KeyboardEvent } from "react";
import { api } from "../api/client";
import type { Faceset, Source } from "../api/types";
import { useStore } from "../store";
import { Button, Segmented } from "../ui/ui";
import { Bulk } from "./Bulk";
import { SetCard } from "./SetCard";
import { addedNote, isImport, isPicture, markUsed, useFileDrop } from "./helpers";
import { SET_NAME_MAX, setNameFrom } from "./name";
import { allTags, NO_FILTERS, readChoice, saveChoice, shownSets, SORTS, type Filters, type SortKey } from "./library";

type Size = "small" | "large";
const SIZE_KEY = "recast.facesetCards", SORT_KEY = "recast.facesetSort";
const SIZES: Size[] = ["small", "large"];
const SORT_KEYS = SORTS.map((sort) => sort.value);

/** The shelf: make, import and find the sets, then pick several to change them at once. */
export function Shelf({ sets, openId, onOpen }: {
  sets: Faceset[]; openId: string | null; onOpen(id: string, notice?: string): void;
}) {
  const changeFacesets = useStore((s) => s.changeFacesets);
  const loadFacesets = useStore((s) => s.loadFacesets);
  const useFaceset = useStore((s) => s.useFaceset);
  const toast = useStore((s) => s.toast);
  const sources = useStore((s) => s.sources);
  const [name, setName] = useState("");
  const [query, setQuery] = useState("");
  const search = useDeferredValue(query); // the list is only redrawn when typing pauses
  const [sort, setSort] = useState<SortKey>(() => readChoice(SORT_KEY, SORT_KEYS, "changed"));
  const [size, setSize] = useState<Size>(() => readChoice(SIZE_KEY, SIZES, "small"));
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const importPick = useRef<HTMLInputElement>(null);
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const [anchor, setAnchor] = useState<string | null>(null);
  const [fromStudio, setFromStudio] = useState(false);
  const [busy, setBusy] = useState(false);
  const pendingRef = useRef(0);
  const usingSet = useRef(new Set<string>());
  const [summary, setSummary] = useState<{ made: number; failed: { name: string; why: string }[] } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const inStudio = useMemo(() => new Set(sources.flatMap((source) => (source.faceset_id ? [source.faceset_id] : []))), [sources]);
  const choices = useMemo(() => sources.filter((source) => !source.faceset_id), [sources]);
  const tags = useMemo(() => allTags(sets), [sets]);
  useEffect(() => {
    setFilters((old) => {
      const kept = old.tags.filter((tag) => tags.includes(tag));
      return kept.length === old.tags.length ? old : { ...old, tags: kept };
    });
  }, [tags]);
  const effectiveFilters = useMemo(() => ({
    ...filters,
    tags: filters.tags.filter((tag) => tags.includes(tag)),
  }), [filters, tags]);
  const shown = useMemo(() => shownSets(sets, inStudio, search, effectiveFilters, sort), [sets, inStudio, search, effectiveFilters, sort]);
  const known = useMemo(() => new Set(sets.map((set) => set.id)), [sets]);
  const chosen = useMemo(() => [...picked].filter((id) => known.has(id)), [picked, known]);
  const filtered = search.trim() !== "" || effectiveFilters.favourites || effectiveFilters.studio || effectiveFilters.needsWork || effectiveFilters.tags.length > 0;

  const run = async <T,>(change: () => Promise<T>) => {
    pendingRef.current += 1;
    setBusy(true);
    try {
      return await changeFacesets(change);
    } finally {
      pendingRef.current = Math.max(0, pendingRef.current - 1);
      setBusy(pendingRef.current > 0);
    }
  };
  const create = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const text = name.trim();
    if (!text) return;
    const made = await run(() => api.addFaceset(text));
    if (made) {
      setName("");
      onOpen(made.id);
    }
  };
  const fromSource = async (source: Source) => {
    if (pendingRef.current > 0) return;
    // A card named after a long file can be longer than the server takes for a name.
    const made = await run(() => api.addFaceset(setNameFrom(source.name), source.id));
    if (made) onOpen(made.id, `Made from ${source.name}. Add pictures from other angles to improve it.`);
  };
  const importFiles = async (files: File[]) => {
    if (pendingRef.current > 0) return;
    const answer = await run(() => api.importFacesetFiles(files));
    if (!answer) return;
    setSummary({ made: answer.facesets.length, failed: answer.failed });
    if (answer.facesets.length === 1) onOpen(answer.facesets[0].id);
  };
  /** Dropped pictures make a new set at once, named after the first file. */
  const fromPictures = async (files: File[]) => {
    if (pendingRef.current > 0) return;
    const answer = await run(async () => {
      const made = await api.addFaceset(setNameFrom(files[0].name.replace(/\.[^.]+$/, "")));
      // An error, or no face in any picture, must not leave an empty set behind.
      const result = await api.addFacesetPictures(made.id, files).catch(async (error: unknown) => {
        await api.deleteFaceset(made.id).catch(() => undefined);
        throw error;
      });
      if (result.added === 0) await api.deleteFaceset(made.id).catch(() => undefined);
      return { made, result };
    });
    if (!answer) return;
    if (answer.result.added === 0) {
      toast(addedNote(answer.result));
      return;
    }
    onOpen(answer.made.id, addedNote(answer.result));
  };
  const drop = useFileDrop((files) => {
    if (pendingRef.current > 0) return toast("Still saving the last change. Drop the files again in a moment ⏳");
    const imports = files.filter(isImport), pictures = files.filter(isPicture);
    if (imports.length + pictures.length < files.length) toast("Only pictures, .fsz face sets and .zip files of them can be added 🖼️");
    void (async () => {
      if (imports.length) await importFiles(imports);
      if (pictures.length) await fromPictures(pictures);
    })();
  });

  // The use in the studio from a card: the set is remembered as used, so a later change can say so.
  const useNow = async (set: Faceset) => {
    if (usingSet.current.has(set.id)) return;
    usingSet.current.add(set.id);
    try {
      await useFaceset(set.id);
      if (useStore.getState().sources.some((item) => item.faceset_id === set.id)) markUsed(set.id, set.pictures.map((p) => p.id));
      void loadFacesets();
    } finally {
      usingSet.current.delete(set.id);
    }
  };
  const favourite = (set: Faceset) => {
    if (pendingRef.current > 0) return;
    void run(() => api.changeFaceset(set.id, { favourite: !set.favourite }));
  };

  const toggle = (id: string, shift: boolean) => {
    const index = shown.findIndex((set) => set.id === id);
    const from = anchor === null ? -1 : shown.findIndex((set) => set.id === anchor);
    if (shift && from !== -1 && index !== -1) {
      const [low, high] = [Math.min(from, index), Math.max(from, index)];
      setPicked((old) => new Set([...old, ...shown.slice(low, high + 1).map((set) => set.id)]));
      return;
    }
    setPicked((old) => {
      const next = new Set(old);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    setAnchor(id);
  };
  const selectShown = () => setPicked(new Set(shown.map((set) => set.id)));
  const clearPicked = () => {
    setPicked(new Set());
    setAnchor(null);
  };
  const gridKeys = (event: KeyboardEvent) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "a") {
      event.preventDefault();
      selectShown();
    }
  };
  const toggleTag = (tag: string) => setFilters((old) => ({
    ...old, tags: old.tags.includes(tag) ? old.tags.filter((item) => item !== tag) : [...old.tags, tag],
  }));
  const chooseSort = (value: SortKey) => {
    setSort(value);
    saveChoice(SORT_KEY, value);
  };
  const chooseSize = (value: Size) => {
    setSize(value);
    saveChoice(SIZE_KEY, value);
  };

  return (
    <section className="fs-shelf" aria-label="All face sets" data-over={drop.over} {...drop.zone}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || picked.size === 0) return;
        const target = event.target as HTMLElement | null;
        if (target && (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement)) return;
        clearPicked();
      }}>
      <form className="fs-make" onSubmit={create}>
        <input className="fs-input" value={name} maxLength={SET_NAME_MAX} placeholder="For example: Anna" aria-label="Name for a new face set"
          onChange={(event) => setName(event.target.value)} />
        <Button type="submit" look="solid" emoji="➕" disabled={!name.trim() || busy}>Create</Button>
      </form>
      <div className="fs-row">
        <Button look="soft" emoji="📥" disabled={busy} onClick={() => importPick.current?.click()}>Import</Button>
        <input ref={importPick} type="file" accept=".fsz,.zip" multiple hidden
          onChange={(event: ChangeEvent<HTMLInputElement>) => {
            void importFiles(Array.from(event.target.files ?? []));
            event.target.value = "";
          }} />
        <Button look="soft" emoji="🎭" aria-expanded={fromStudio} disabled={busy} onClick={() => setFromStudio(!fromStudio)}>
          From a face in the studio
        </Button>
      </div>
      {fromStudio && (choices.length > 0 ? (
        <ul className="fs-from">
          {choices.map((source) => (
            <li key={source.id}>
              <button type="button" className="fs-from-pick" disabled={busy} onClick={() => void fromSource(source)}>
                <img src={source.thumb} alt="" />
                <span>{source.name}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : <p className="fs-hint">No other faces in the studio. Add one there first.</p>)}

      {summary && (
        <section className="fs-summary" aria-label="Import summary">
          <p role="status">
            <strong>{summary.made === 0 ? "No face set was added." : `Added ${pictureWord(summary.made)}.`}</strong>
            {summary.failed.length > 0 && ` ${summary.failed.length} could not be read:`}
          </p>
          {summary.failed.length > 0 && (
            <ul>{summary.failed.map((item, index) => <li key={index}><strong>{item.name}</strong>: {item.why}</li>)}</ul>
          )}
          <Button look="ghost" emoji="✖️" onClick={() => setSummary(null)}>Close</Button>
        </section>
      )}
      {notice && <p className="fs-note" role="status">{notice}</p>}

      {(sets.length > 1 || filtered) && (
        <div className="fs-toolbar">
          <div className="fs-find">
            <input type="search" className="fs-input" aria-label="Search face sets" placeholder="Search by name, tag or note" value={query}
              onChange={(event) => setQuery(event.target.value)} />
            <label className="fs-sort">
              <span>Sort</span>
              <select value={sort} onChange={(event) => chooseSort(event.target.value as SortKey)}>
                {SORTS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
              </select>
            </label>
            <Segmented label="Card size" value={size} onChange={chooseSize}
              options={[{ value: "small", label: "Small", emoji: "▫️" }, { value: "large", label: "Large", emoji: "◻️" }]} />
          </div>
          <div className="fs-chips" role="group" aria-label="Filters">
            <Chip label="Favourites" emoji="⭐" pressed={effectiveFilters.favourites} onClick={() => setFilters({ ...filters, favourites: !effectiveFilters.favourites })} />
            <Chip label="In the studio" emoji="🎭" pressed={effectiveFilters.studio} onClick={() => setFilters({ ...filters, studio: !effectiveFilters.studio })} />
            <Chip label="Needs work" emoji="⚠️" pressed={effectiveFilters.needsWork} onClick={() => setFilters({ ...filters, needsWork: !effectiveFilters.needsWork })} />
            {tags.map((tag) => <Chip key={tag} label={tag} emoji="🏷️" pressed={effectiveFilters.tags.includes(tag)} onClick={() => toggleTag(tag)} />)}
            {filtered && <Chip label="Clear filters" emoji="✖️" pressed={false} onClick={() => { setQuery(""); setFilters(NO_FILTERS); }} />}
          </div>
          <p className="fs-hint" role="status">Showing {shown.length} of {pictureWord(sets.length)}.</p>
        </div>
      )}

      {chosen.length > 0 && (
        <Bulk ids={chosen} tags={tags} onClear={clearPicked} onAll={selectShown} onNotice={setNotice} />
      )}

      {sets.length === 0 ? (
        <p className="fs-empty">No face sets yet. Name one above, import a .fsz file or a .zip, or drop pictures of one person here.</p>
      ) : shown.length === 0 ? (
        <p className="fs-empty">No set matches. <Button look="soft" emoji="✖️" onClick={() => { setQuery(""); setFilters(NO_FILTERS); }}>Clear the search and filters</Button></p>
      ) : (
        <ul className="fs-shelf-grid" data-size={size} data-selecting={chosen.length > 0} aria-label="Face sets" onKeyDown={gridKeys}>
          {shown.map((set) => (
            <li key={set.id}>
              <SetCard set={set} open={set.id === openId} inStudio={inStudio.has(set.id)} selected={picked.has(set.id)} busy={busy}
                onOpen={() => onOpen(set.id)} onToggle={(shift) => toggle(set.id, shift)}
                onFavourite={() => favourite(set)} onUse={() => void useNow(set)} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

const pictureWord = (count: number) => `${count} face ${count === 1 ? "set" : "sets"}`;

/** A filter chip: a button that stays pressed while the filter is on. */
function Chip({ label, emoji, pressed, onClick }: { label: string; emoji: string; pressed: boolean; onClick(): void }) {
  return (
    <button type="button" className="fs-chip" aria-pressed={pressed} onClick={onClick}>
      <span aria-hidden>{emoji}</span> {label}
    </button>
  );
}
