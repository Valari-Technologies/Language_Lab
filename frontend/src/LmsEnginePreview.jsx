import React, { useEffect, useRef, useState } from 'react';
import { apiFetch } from './api';
import { LMS_PREVIEW_URL } from './config';

// Shows a lesson in the real LMS Engine (the same cards, zone themes and boards as the app) inside an iframe.
// Handshake: the engine posts 'lms-preview:ready'; we answer 'lms-preview:load' with the experience.json and the zone.
// Only messages from the preview page's own origin are accepted. Nothing is saved.
//
// Layout editor (canEdit): the "Edit layout" panel lists the parts of the card on screen (sign, tag, question, options,
// picture, the whole card) and changes their size, position, text size, brightness and opacity live. It talks to the
// engine with these messages (the engine must support them; the panel says so when it does not):
//   CMS -> engine  lms-preview:inspect   {on}              start / stop reporting the parts of the current card
//   engine -> CMS  lms-preview:elements  {cardType, screenIndex, elements:[{id, label, props:[...], values:{...}}]}
//                                        sent when inspect is on, after an inspect request and whenever the card changes
//   CMS -> engine  lms-preview:style     {id, props:{width, height, x, y, fontSize, brightness, opacity}}
//   CMS -> engine  lms-preview:highlight {id}              outline the selected part (null = none)
//   For a block the creator placed in Screen Builder (heading, text, image, video, quiz...) style and highlight carry
//   kind:'block' and id = the block's own id (experience.json screens[].content.elements[].id). Layout key: "screen:<screenId>".
//   CMS -> engine  lms-preview:reset     {}                remove every override
//   CMS -> engine  lms-preview:catalog   {}                ask for every card type of the player with its parts
//   engine -> CMS  lms-preview:catalog   {cards:[{cardType, elements:[{id, label, props:[...], values:{...}}]}]}
//   CMS -> engine  lms-preview:goto     {activityId, screenId, activityIndex, screenIndex}   open that card (list of all cards)
//   engine -> CMS  lms-preview:selected {kind:'block'|'part'|null, id, blockType}  an element was clicked in the preview (null: deselected)
//   engine -> CMS  lms-preview:changed  {kind, id, cardType, scope, blockType, part, props, replace}   dragged, resized, nudged, undone
//        scope 'type': the values belong to every block of that type, stored under 'blocktype:<type>' / part ('card' = the whole block)
//   CMS -> engine  lms-preview:apply-all {on}              the switch 'Apply to all cards of this type'
// One adjustment is stored for all six zones.
// Units: width, height, x, y and fontSize are px; brightness and opacity are percent (100 = unchanged).

const ZONES = [
  { id: 1, name: 'Summer' }, { id: 2, name: 'Winter' }, { id: 3, name: 'Spring' },
  { id: 4, name: 'Island' }, { id: 5, name: 'Desert' }, { id: 6, name: 'Lava' },
];

// A number box that applies what you typed only after you stop typing (or press Enter / leave the box),
// so typing "400" does not squash the card to 4 px on the way. Values below the minimum are raised to it.
function NumberField({ value, onCommit, min, max, style }) {
  const [text, setText] = useState(null);
  const timer = useRef(null);
  useEffect(() => () => clearTimeout(timer.current), []);
  const commit = (raw) => {
    clearTimeout(timer.current);
    setText(null);
    if (raw === '' || Number.isNaN(Number(raw))) return;
    let n = Number(raw);
    if (min !== undefined && n < min) n = min;
    if (max !== undefined && n > max) n = max;
    onCommit(n);
  };
  return (
    <input type="number" style={style} min={min} max={max} placeholder="auto"
      value={text ?? value ?? ''}
      onChange={(e) => {
        const v = e.target.value;
        setText(v);
        clearTimeout(timer.current);
        timer.current = setTimeout(() => commit(v), 900);
      }}
      onBlur={() => { if (text !== null) commit(text); }}
      onKeyDown={(e) => { if (e.key === 'Enter' && text !== null) commit(text); }}
    />
  );
}

const PROP_FIELDS = [
  { key: 'width', label: 'Width', unit: 'px', min: 60 },
  { key: 'height', label: 'Height', unit: 'px', min: 30 },
  { key: 'x', label: 'X position', unit: 'px' },
  { key: 'y', label: 'Y position', unit: 'px' },
  { key: 'fontSize', label: 'Text size', unit: 'px', min: 1 },
  { key: 'brightness', label: 'Brightness', unit: '%', min: 0 },
  { key: 'opacity', label: 'Opacity', unit: '%', min: 0, max: 100 },
  { key: 'cover', label: 'Fill the box (crop the edges)', unit: '', min: 0, max: 1 },
];

// One layout for every zone: writes the new values of one element into all six zones.
const putInAllZones = (layout, key, id, props, replace = false) => Object.fromEntries(ZONES.map(({ id: z }) => {
  const zoneChanges = layout[z] || {};
  const cardChanges = zoneChanges[key] || {};
  return [z, { ...zoneChanges, [key]: { ...cardChanges, [id]: replace ? { ...props } : { ...(cardChanges[id] || {}), ...props } } }];
}));

// Settings now kept for a whole block type must not be overruled by the same settings kept for one screen.
const dropFromScreens = (layout, id, keys) => Object.fromEntries(Object.entries(layout).map(([z, zoneChanges]) => [z, Object.fromEntries(Object.entries(zoneChanges).map(([key, els]) => {
  if (!key.startsWith('screen:') || !els[id]) return [key, els];
  const rest = { ...els[id] };
  keys.forEach((k) => delete rest[k]);
  return [key, { ...els, [id]: rest }];
}))]));

// A layout saved earlier for single zones is combined and used for all of them.
const sameForAllZones = (layout) => {
  const all = {};
  Object.values(layout).forEach((cards) => Object.entries(cards).forEach(([key, els]) => Object.entries(els).forEach(([id, props]) => {
    all[key] = all[key] || {};
    all[key][id] = { ...(all[key][id] || {}), ...props };
  })));
  return Object.keys(all).length ? Object.fromEntries(ZONES.map((z) => [z.id, all])) : {};
};

const LmsEnginePreview = ({ experienceId, canEdit = false }) => {
  const frameRef = useRef(null);
  const [experience, setExperience] = useState(null);
  const [zone, setZone] = useState(1);
  const [status, setStatus] = useState('Loading the lesson…');
  const [frameKey, setFrameKey] = useState(0);
  const readyWaitingRef = useRef(false);

  const [editing, setEditing] = useState(false);
  const [supported, setSupported] = useState(null); // null = waiting for the engine, true / false
  const [info, setInfo] = useState(null);            // {cardType, screenIndex, elements}
  const [selectedId, setSelectedId] = useState(null);
  const [changes, setChanges] = useState({});        // {zone: {cardType: {elementId: {prop: value}}}}
  const [copied, setCopied] = useState(false);
  const [openCardId, setOpenCardId] = useState(null);
  const [selectedType, setSelectedType] = useState(null); // card type of the selected element
  const [catalog, setCatalog] = useState({});             // {cardType: elements[]} reported by the player
  const [typeOf, setTypeOf] = useState({});               // {screenId: cardType} the player's name for each lesson card
  const [walkLeft, setWalkLeft] = useState(0);            // cards still to open while collecting every element
  const [walked, setWalked] = useState(true);              // the panel follows the open screen; it no longer walks every card
  const [blockParts, setBlockParts] = useState({});       // {blockId: parts the player reported for that block}
  const [saveMsg, setSaveMsg] = useState('');
  const [savedText, setSavedText] = useState('{}');       // the layout as last saved (or loaded)
  const [publishedVersion, setPublishedVersion] = useState(null); // newest published version of this lesson (its package does not change on save)
  const gotoRef = useRef(null);                           // the card last opened from the list
  const walkRef = useRef([]);                             // cards still to open
  const pendingSelectRef = useRef(null);                  // element to select once its card is shown
  const layoutLoadedRef = useRef(false);                  // the saved layout has arrived
  const autoSaveRef = useRef(false);                      // a mouse drag changed the layout: save it when the mouse is released
  const blockTypeRef = useRef({});                        // {blockId: block type} as the player named it (heading, image...)
  const [applyAll, setApplyAll] = useState(false);        // 'Apply to all cards of this type'

  const previewOrigin = (() => { try { return new URL(LMS_PREVIEW_URL).origin; } catch { return ''; } })();

  const post = (msg) => {
    const win = frameRef.current && frameRef.current.contentWindow;
    if (win && previewOrigin) win.postMessage(msg, previewOrigin);
  };

  useEffect(() => {
    let alive = true;
    setExperience(null);
    readyWaitingRef.current = false;
    setOpenCardId(null);
    setStatus('Loading the lesson…');
    (async () => {
      try {
        const res = await apiFetch(`/api/v1/content/experiences/${experienceId}/preview/?runtime=1`);
        if (!alive) return;
        if (!res.ok) { setStatus('This lesson could not be loaded for the LMS preview.'); return; }
        setExperience(await res.json());
        setStatus('Starting the LMS player…');
      } catch {
        if (alive) setStatus('This lesson could not be loaded for the LMS preview.');
      }
    })();
    return () => { alive = false; };
  }, [experienceId]);

  // The layout saved with this lesson (what the creator set before; it goes into the package once the lesson is approved).
  useEffect(() => {
    if (!canEdit) return undefined;
    let alive = true;
    layoutLoadedRef.current = false;
    (async () => {
      try {
        const res = await apiFetch(`/api/v1/content/experiences/${experienceId}/layout/`);
        if (!alive || !res.ok) return;
        const data = await res.json();
        const layout = data.layout || {};
        layoutLoadedRef.current = true;
        setChanges(sameForAllZones(layout));
        setSavedText(JSON.stringify(layout));
        setPublishedVersion(data.published_version || null);
      } catch { /* the editor still works; saving will report the problem */ }
    })();
    return () => { alive = false; };
  }, [experienceId, canEdit]);

  // Sends the stored changes of this card back to the engine (a card that was left and opened again, or a reloaded zone).
  const reapply = (cardType) => {
    const saved = (changes[zone] || {})[cardType] || {};
    Object.entries(saved).forEach(([id, props]) => post({ type: 'lms-preview:style', id, props }));
    // the blocks of the screens (heading, video...) too
    Object.entries(changes[zone] || {}).forEach(([key, els]) => {
      if (!key.startsWith('screen:')) return;
      Object.entries(els).forEach(([id, props]) => post({ type: 'lms-preview:style', id, props, kind: 'block' }));
    });
  };

  const loadLesson = () => {
    readyWaitingRef.current = false;
    // the editor's layout (also unsaved or reset), not only the one saved when the lesson was loaded
    post({ type: 'lms-preview:load', experience: canEdit && layoutLoadedRef.current ? { ...experience, layout: changes } : experience, zone });
    if (editing) { post({ type: 'lms-preview:inspect', on: true }); post({ type: 'lms-preview:catalog' }); post({ type: 'lms-preview:apply-all', on: applyAll }); }
    setStatus('');
  };

  useEffect(() => {
    if (experience && readyWaitingRef.current) loadLesson();
  }, [experience]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const onMessage = (e) => {
      if (!previewOrigin || e.origin !== previewOrigin) return;
      if (!frameRef.current || e.source !== frameRef.current.contentWindow) return;
      const m = e.data || {};
      if (m.type === 'lms-preview:ready') {
        // the player may be ready before the lesson has arrived: then the effect below sends it
        if (experience) loadLesson(); else readyWaitingRef.current = true;
      } else if (m.type === 'lms-preview:error') {
        setStatus(`The LMS player could not play this lesson: ${m.message || 'unknown error'}`);
      } else if (m.type === 'lms-preview:selected' && canEdit) {
        if (!m.kind) {
          setSelectedId(null); setSelectedType(null);
        } else if (m.kind === 'block') {
          const blockId = String(m.id).split('/')[0];
          if (m.blockType) blockTypeRef.current[blockId] = m.blockType;
          const card = cardOfBlock(blockId);
          if (!card) return;
          setOpenCardId(card.id);
          setSelectedId(m.id); setSelectedType(`screen:${card.id}`);
          post({ type: 'lms-preview:block-parts', id: blockId });
        } else if (info) {
          setSelectedId(m.id); setSelectedType(info.cardType);
        }
      } else if (m.type === 'lms-preview:changed' && canEdit) {
        const card = m.kind === 'block' ? cardOfBlock(String(m.id).split('/')[0]) : null;
        if (!m.props) return;
        if (m.scope === 'type' && m.blockType) {
          // kept for every block of that type; this block's own values of the same settings are dropped
          autoSaveRef.current = true;
          setChanges((prev) => dropFromScreens(putInAllZones(prev, `blocktype:${m.blockType}`, m.part || 'card', m.props, m.replace), m.id, Object.keys(m.props)));
          return;
        }
        const key = m.kind === 'block' ? card && `screen:${card.id}` : m.cardType;
        if (key) { autoSaveRef.current = true; setChanges((prev) => putInAllZones(prev, key, m.id, m.props, m.replace)); }
      } else if (m.type === 'lms-preview:block-elements') {
        if (m.blockType) blockTypeRef.current[m.id] = m.blockType;
        setBlockParts((prev) => ({ ...prev, [m.id]: Array.isArray(m.elements) ? m.elements : [] }));
      } else if (m.type === 'lms-preview:catalog') {
        // every card type the player has, with its parts, even those this lesson does not use
        setSupported(true);
        setCatalog((prev) => {
          const next = { ...prev };
          (Array.isArray(m.cards) ? m.cards : []).forEach((c) => {
            if (c && c.cardType && !next[c.cardType]) next[c.cardType] = Array.isArray(c.elements) ? c.elements : [];
          });
          return next;
        });
      } else if (m.type === 'lms-preview:elements') {
        const cardType = m.cardType || 'card';
        const elements = Array.isArray(m.elements) ? m.elements : [];
        setSupported(true);
        setInfo({ cardType, screenIndex: m.screenIndex, elements });
        setCatalog((prev) => ({ ...prev, [cardType]: elements }));
        if (gotoRef.current) { const id = gotoRef.current.id; setTypeOf((prev) => ({ ...prev, [id]: cardType })); }
        reapply(cardType);
        const pending = pendingSelectRef.current;
        if (pending && pending.type === cardType) {
          pendingSelectRef.current = null;
          setSelectedId(pending.id); setSelectedType(cardType);
          post({ type: 'lms-preview:highlight', id: pending.id });
        }
        // collecting every element: open the next card of the lesson
        if (walkRef.current.length > 0) {
          const next = walkRef.current.shift();
          setWalkLeft(walkRef.current.length);
          gotoRef.current = next;
          setOpenCardId(next.id);
          post({ type: 'lms-preview:goto', activityId: next.activityId, screenId: next.id, activityIndex: next.activityIndex, screenIndex: next.screenIndex });
        }
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  });

  // A drag or resize with the mouse is saved with the lesson shortly after the mouse stops.
  useEffect(() => {
    if (!autoSaveRef.current) return undefined;
    const t = setTimeout(() => { autoSaveRef.current = false; saveLayout(); }, 900);
    return () => clearTimeout(t);
  }, [changes]);

  // When the engine does not answer an inspect request, this build does not support the layout editor.
  useEffect(() => {
    if (!editing || supported !== null) return undefined;
    const t = setTimeout(() => setSupported((s) => (s === null ? false : s)), 4000);
    return () => clearTimeout(t);
  }, [editing, supported, frameKey]);

  const toggleEdit = () => {
    const next = !editing;
    setEditing(next);
    setSelectedId(null); setSelectedType(null);
    walkRef.current = []; setWalkLeft(0);
    if (next) { setSupported(null); post({ type: 'lms-preview:inspect', on: true }); post({ type: 'lms-preview:catalog' }); }
    else { post({ type: 'lms-preview:highlight', id: null }); post({ type: 'lms-preview:inspect', on: false }); }
  };

  // Changing the zone reloads the page so the engine starts again with the new theme.
  const changeZone = (z) => { setZone(z); setFrameKey((k) => k + 1); setInfo(null); setOpenCardId(null); setSelectedId(null); setSelectedType(null); walkRef.current = []; setWalkLeft(0); if (editing) setSupported(null); };

  // Every card (screen) of the lesson, in play order, read from the experience.json already loaded.
  const cards = [];
  ((experience && experience.activities) || []).forEach((a, activityIndex) => {
    (a.screens || []).forEach((s, screenIndex) => {
      cards.push({ id: s.id, title: s.title, type: s.type || 'card', activityId: a.id, activityIndex, screenIndex });
    });
  });

  // The screen that holds this Screen Builder block (the open one first).
  const cardOfBlock = (blockId) => {
    const has = (c) => Boolean(c) && ((((((experience.activities || [])[c.activityIndex] || {}).screens || [])[c.screenIndex] || {}).content || {}).elements || [])
      .some((b) => b && String(b.id) === blockId);
    const open = cards.find((c) => c.id === openCardId);
    return has(open) ? open : cards.find(has);
  };

  // Asks the engine to open that card (message lms-preview:goto; the engine must support it).
  const openCard = (c) => {
    walkRef.current = []; setWalkLeft(0);
    gotoRef.current = c;
    setOpenCardId(c.id);
    setSelectedId(null); setSelectedType(null);
    post({ type: 'lms-preview:highlight', id: null });
    post({ type: 'lms-preview:goto', activityId: c.activityId, screenId: c.id, activityIndex: c.activityIndex, screenIndex: c.screenIndex });
  };

  // Once the player answers, open every card once so the panel can list all the elements of the lesson.
  useEffect(() => {
    if (!editing || supported !== true || walked || cards.length === 0) return;
    setWalked(true);
    walkRef.current = cards.concat(cards.slice(0, 1)); // ends on the first card again
    const first = walkRef.current.shift();
    setWalkLeft(walkRef.current.length);
    gotoRef.current = first;
    setOpenCardId(first.id);
    post({ type: 'lms-preview:goto', activityId: first.activityId, screenId: first.id, activityIndex: first.activityIndex, screenIndex: first.screenIndex });
  });

  // A card that never answers (an older player) stops the collecting instead of waiting for ever.
  useEffect(() => {
    if (walkLeft === 0) return undefined;
    const t = setTimeout(() => { walkRef.current = []; setWalkLeft(0); }, 5000);
    return () => clearTimeout(t);
  }, [walkLeft]);

  // Selects an element of any card: when it belongs to another card type, that card is opened first.
  const selectElement = (type, id) => {
    if (type === (info && info.cardType)) { setSelectedId(id); setSelectedType(type); post({ type: 'lms-preview:highlight', id }); return; }
    const card = cards.find((c) => typeOf[c.id] === type);
    if (!card) {
      // a card type this lesson does not use: its values can be set and saved, but it cannot be shown here
      setSelectedId(id); setSelectedType(type); post({ type: 'lms-preview:highlight', id: null });
      return;
    }
    pendingSelectRef.current = { type, id };
    openCard(card);
  };

  // The blocks the creator put on a screen in Screen Builder (heading, text, image, video, quiz...) are layout elements too.
  // They are stored under the key "screen:<screenId>" and the block's own id.
  const currentCard = cards.find((c) => c.id === openCardId) || cards[0];
  const blocks = currentCard
    ? ((((((experience.activities || [])[currentCard.activityIndex] || {}).screens || [])[currentCard.screenIndex] || {}).content || {}).elements || []).filter((b) => b && b.id)
    : [];
  const blockLabel = (b) => {
    const c = b.content || {};
    const text = String(c.text || c.title || c.question || c.caption || '').trim();
    return `${String(b.type || 'block').replace(/_/g, ' ')}${text ? `: ${text.slice(0, 28)}` : ''}`;
  };
  const selectBlock = (b) => {
    setSelectedId(b.id); setSelectedType(`screen:${currentCard.id}`);
    post({ type: 'lms-preview:highlight', id: b.id, kind: 'block' });
    post({ type: 'lms-preview:block-parts', id: b.id }); // the parts this block really has (heading text, picture, button...)
    // no answer: an older player build does not know the message
    setTimeout(() => setBlockParts((prev) => (prev[b.id] ? prev : { ...prev, [b.id]: [] })), 3000);
  };
  // a part inside a block has the id "<blockId>/<partId>"
  const selectPart = (partId) => {
    setSelectedId(partId);
    post({ type: 'lms-preview:highlight', id: partId, kind: 'block' });
  };

  const saveLayout = async () => {
    setSaveMsg('Saving…');
    try {
      const res = await apiFetch(`/api/v1/content/experiences/${experienceId}/layout/`, { method: 'PUT', body: JSON.stringify({ layout: changes }) });
      if (res.ok) {
        const saved = await res.json();
        setSavedText(JSON.stringify(saved.layout || {}));
        setPublishedVersion(saved.published_version || null);
        setSaveMsg(saved.published_version
          ? `Saved. Version ${saved.published_version} is already published and does not change: students get this layout after the lesson is submitted again under a new version and Super Admin approves it.`
          : 'Saved with the lesson. Super Admin approval will send it in the package.');
      }
      else { const d = await res.json().catch(() => ({})); setSaveMsg(d.detail || 'Could not save the layout.'); }
    } catch { setSaveMsg('Could not save the layout.'); }
  };

  const setValue = (el, key, raw) => {
    if (raw === '' || Number.isNaN(Number(raw))) return;
    const value = Number(raw);
    const cardType = selectedType || info.cardType;
    const blockType = applyAll && String(cardType).startsWith('screen:') ? blockTypeRef.current[String(el.id).split('/')[0]] : '';
    if (blockType) {
      // for every block of that type
      const part = String(el.id).includes('/') ? String(el.id).split('/')[1] : 'card';
      setChanges((prev) => dropFromScreens(putInAllZones(prev, `blocktype:${blockType}`, part, { [key]: value }), el.id, [key]));
      post({ type: 'lms-preview:style', id: el.id, props: { [key]: value }, kind: 'block' });
      return;
    }
    setChanges((prev) => putInAllZones(prev, cardType, el.id, { [key]: value }));
    post({ type: 'lms-preview:style', id: el.id, props: { [key]: value }, ...(String(cardType).startsWith('screen:') ? { kind: 'block' } : {}) });
  };

  const valueOf = (el) => {
    const layout = changes[zone] || {};
    let saved = (layout[selectedType || info.cardType] || {})[el.id] || {};
    const blockType = String(selectedType || '').startsWith('screen:') ? blockTypeRef.current[String(el.id).split('/')[0]] : '';
    if (blockType) saved = { ...((layout[`blocktype:${blockType}`] || {})[String(el.id).includes('/') ? String(el.id).split('/')[1] : 'card'] || {}), ...saved };
    return { ...(el.values || {}), ...saved };
  };

  const resetAll = () => {
    post({ type: 'lms-preview:reset' });
    setChanges({});
    post({ type: 'lms-preview:inspect', on: true });
  };

  const zoneName = (ZONES.find((z) => z.id === zone) || {}).name;
  const settingsText = JSON.stringify({ version: 1, zone, zoneName, layouts: changes[zone] || {} }, null, 2);
  const hasChanges = Object.keys(changes[zone] || {}).length > 0;

  const copySettings = () => {
    const done = () => { setCopied(true); setTimeout(() => setCopied(false), 2000); };
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(settingsText).then(done).catch(() => {}); return; }
    const box = document.getElementById('lms-layout-settings');
    if (box) { box.focus(); box.select(); try { if (document.execCommand('copy')) done(); } catch { /* the text stays selected to copy by hand */ } }
  };

  if (!LMS_PREVIEW_URL) return null;
  const src = `${LMS_PREVIEW_URL}${LMS_PREVIEW_URL.includes('?') ? '&' : '?'}preview=1&zone=${zone}`;
  const baseBlockId = selectedType && String(selectedType).startsWith('screen:') ? String(selectedId).split('/')[0] : null;
  const blockSel = baseBlockId ? blocks.find((b) => b.id === baseBlockId) : null;
  const partList = blockSel ? (blockParts[blockSel.id] || []) : [];
  const selected = blockSel
    ? (partList.find((p) => p.id === selectedId) || { id: blockSel.id, label: 'Whole card', props: PROP_FIELDS.map((f) => f.key).filter((k) => k !== 'cover'), values: {} })
    : (selectedType && selectedId ? ((selectedType === (info && info.cardType) ? info.elements : catalog[selectedType]) || []).find((el) => el.id === selectedId) : null);
  const inputStyle = { width: '84px', padding: '0.25rem 0.4rem', border: '1px solid #cbd5e1', borderRadius: '6px', fontSize: '0.8rem' };
  const listButton = (label, on, changed, onClick, key) => (
    <button key={key} type="button" onClick={onClick}
      style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', textAlign: 'left', padding: '0.45rem 0.65rem', borderRadius: '8px', cursor: 'pointer', fontSize: '0.8rem',
        border: on ? '1px solid #0b57d0' : '1px solid #e2e8f0', background: on ? '#eff6ff' : '#ffffff', color: '#1e293b', fontWeight: on ? 700 : 500 }}>
      <span>{label}</span>
      {changed && <span style={{ fontSize: '0.65rem', color: '#0b57d0', fontWeight: 700 }}>edited</span>}
    </button>
  );
  const editorBox = selected && (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem', borderTop: '1px solid #f1f5f9', paddingTop: '0.8rem' }}>
      <div style={{ fontSize: '0.8rem', fontWeight: 700, color: '#0f172a' }}>{selected.label || selected.id}</div>
      {PROP_FIELDS.filter((f) => (selected.props || []).includes(f.key)).map((f) => (f.key === 'cover' ? (
        <label key={f.key} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '0.78rem', color: '#475569' }}>
          {f.label}
          <input type="checkbox" checked={valueOf(selected).cover === 1} onChange={(e) => setValue(selected, 'cover', e.target.checked ? 1 : 0)} />
        </label>
      ) : (
        <label key={f.key} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '0.78rem', color: '#475569' }}>
          {f.label}
          <span>
            <NumberField key={`${selected.id}:${f.key}`} style={inputStyle} min={f.min} max={f.max}
              value={valueOf(selected)[f.key]} onCommit={(n) => setValue(selected, f.key, n)} />
            <span style={{ marginLeft: '4px', color: '#94a3b8' }}>{f.unit}</span>
          </span>
        </label>
      )))}
    </div>
  );
  const unsaved = JSON.stringify(changes) !== savedText;
  const foundCardIdx = cards.findIndex((c) => c.id === openCardId);
  const currentCardIndex = foundCardIdx >= 0 ? foundCardIdx : 0;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minWidth: 0, height: '100%' }}>
      <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '0.75rem', padding: '0.6rem 1rem', background: '#ffffff', borderBottom: '1px solid #e2e8f0', flexShrink: 0 }}>
        <span style={{ fontSize: '0.8rem', fontWeight: 600, color: '#475569' }}>Zone theme</span>
        <select value={zone} onChange={(e) => changeZone(Number(e.target.value))}
          style={{ padding: '0.3rem 0.6rem', border: '1px solid #cbd5e1', borderRadius: '6px', fontSize: '0.8rem' }}>
          {ZONES.map((z) => <option key={z.id} value={z.id}>{z.id}. {z.name}</option>)}
        </select>
        {status && <span style={{ fontSize: '0.8rem', color: '#64748b' }}>{status}</span>}
        {!status && cards.length > 1 && (
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginLeft: '0.5rem' }}>
            <button
              type="button"
              disabled={currentCardIndex <= 0}
              onClick={() => openCard(cards[currentCardIndex - 1])}
              style={{
                padding: '0.3rem 0.7rem', fontSize: '0.78rem', fontWeight: 600, borderRadius: '6px',
                border: '1px solid #cbd5e1', background: '#ffffff', color: '#334155',
                cursor: currentCardIndex <= 0 ? 'not-allowed' : 'pointer',
                opacity: currentCardIndex <= 0 ? 0.5 : 1,
              }}
            >
              ← Previous
            </button>
            <select
              aria-label="Select screen"
              value={currentCardIndex}
              onChange={(e) => {
                const target = cards[Number(e.target.value)];
                if (target) openCard(target);
              }}
              style={{ padding: '0.3rem 0.55rem', border: '1px solid #cbd5e1', borderRadius: '6px', fontSize: '0.78rem', color: '#0f172a', maxWidth: '220px' }}
            >
              {cards.map((c, idx) => (
                <option key={c.id || idx} value={idx}>
                  Screen {idx + 1} / {cards.length}{c.title ? ` — ${c.title}` : ''}
                </option>
              ))}
            </select>
            <button
              type="button"
              disabled={currentCardIndex >= cards.length - 1}
              onClick={() => openCard(cards[currentCardIndex + 1])}
              style={{
                padding: '0.3rem 0.7rem', fontSize: '0.78rem', fontWeight: 600, borderRadius: '6px',
                border: '1px solid #cbd5e1', background: '#ffffff', color: '#334155',
                cursor: currentCardIndex >= cards.length - 1 ? 'not-allowed' : 'pointer',
                opacity: currentCardIndex >= cards.length - 1 ? 0.5 : 1,
              }}
            >
              Next →
            </button>
          </div>
        )}
        {canEdit && (
          <button type="button" onClick={toggleEdit}
            style={{ marginLeft: 'auto', padding: '0.35rem 0.9rem', fontSize: '0.8rem', fontWeight: 600, borderRadius: '6px', cursor: 'pointer',
              border: '1px solid #0b57d0', background: editing ? '#0b57d0' : '#ffffff', color: editing ? '#ffffff' : '#0b57d0' }}>
            {editing ? 'Close editor' : 'Edit layout'}
          </button>
        )}
      </div>

      <div style={{ display: 'flex', flex: 1, minHeight: 0 }}>
        {/* mounted at once, so the player's files download while the lesson is being fetched */}
        <iframe key={`${experienceId}-${frameKey}`} ref={frameRef} title="LMS preview" src={src} allow="microphone; autoplay"
          referrerPolicy="origin" /* the engine reads the embedding page's origin from the referrer, whatever the page's own policy */
          style={{ flex: 1, minWidth: 0, width: '100%', border: 'none', background: '#0f172a' }} />

        {canEdit && editing && (
          <div style={{ width: '340px', flexShrink: 0, background: '#ffffff', borderLeft: '1px solid #e2e8f0', overflowY: 'auto', padding: '1rem', boxSizing: 'border-box', display: 'flex', flexDirection: 'column', gap: '0.9rem' }}>
            <div>
              <div style={{ fontSize: '0.9rem', fontWeight: 700, color: '#0f172a' }}>Layout editor</div>
              <div style={{ fontSize: '0.72rem', color: '#64748b' }}>Zone {zone} ({zoneName}){info ? ` · card: ${info.cardType}` : ''}. In the preview, click a card or text, drag it to move it, and drag the blue squares to resize it. Changes apply to all 6 zones and are saved when you let go of the mouse. Shift keeps the proportions, Alt resizes from the centre, arrow keys nudge, Ctrl+Z undoes, Esc deselects (click the preview first).</div>
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginTop: '0.5rem', fontSize: '0.78rem', color: '#334155', cursor: 'pointer' }}>
                <input type="checkbox" checked={applyAll} onChange={(e) => { setApplyAll(e.target.checked); post({ type: 'lms-preview:apply-all', on: e.target.checked }); }} />
                Apply to all cards of this type
              </label>
            </div>

            {cards.length > 0 && (
              <div>
                <div style={{ fontSize: '0.8rem', fontWeight: 700, color: '#0f172a', marginBottom: '4px' }}>All cards in this lesson ({cards.length})</div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', maxHeight: '220px', overflowY: 'auto' }}>
                  {cards.map((c, n) => {
                    const edited = Object.keys(((changes[zone] || {})[typeOf[c.id] || c.type]) || {}).length > 0;
                    return (
                      <button key={c.id} type="button" onClick={() => openCard(c)}
                        style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', textAlign: 'left', padding: '0.4rem 0.6rem', borderRadius: '8px', cursor: 'pointer', fontSize: '0.78rem',
                          border: c.id === openCardId ? '1px solid #0b57d0' : '1px solid #e2e8f0', background: c.id === openCardId ? '#eff6ff' : '#ffffff', color: '#1e293b' }}>
                        <span>{n + 1}. {c.title || 'Untitled'} <span style={{ color: '#64748b' }}>· {typeOf[c.id] || c.type}</span></span>
                        {edited && <span style={{ fontSize: '0.65rem', color: '#0b57d0', fontWeight: 700 }}>edited</span>}
                      </button>
                    );
                  })}
                </div>
                <div style={{ fontSize: '0.68rem', color: '#64748b', marginTop: '4px' }}>Click a card to open it in the player. Layout changes apply to every card of the same type.</div>
              </div>
            )}

            {supported === false && (
              <div style={{ fontSize: '0.8rem', color: '#92400e', background: '#fffbeb', border: '1px solid #fde68a', borderRadius: '8px', padding: '0.7rem' }}>
                This LMS player build does not support the layout editor yet. The LMS team must add the layout messages (inspect, elements, style, highlight, reset).
              </div>
            )}
            {supported === null && <div style={{ fontSize: '0.8rem', color: '#64748b' }}>Reading the card…</div>}

            {supported && info && info.elements.length === 0 && (
              <div style={{ fontSize: '0.8rem', color: '#64748b' }}>The player reported no editable parts for this card.</div>
            )}

            {/* 1. the top-level elements of the screen: the screen sign, then each Screen Builder block */}
            {supported && currentCard && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <div style={{ fontSize: '0.8rem', fontWeight: 700, color: '#0f172a' }}>Elements on this screen</div>
                <div style={{ fontSize: '0.68rem', color: '#64748b' }}>Screen: {currentCard.title || 'Untitled'}. Click one to edit it.</div>
                {info && info.elements.some((el) => el.id === 'screen-sign') && listButton(
                  'Screen sign',
                  selectedType === info.cardType && selectedId === 'screen-sign',
                  Object.keys((((changes[zone] || {})[info.cardType] || {})['screen-sign']) || {}).length > 0,
                  () => selectElement(info.cardType, 'screen-sign'),
                  'screen-sign'
                )}
                {blocks.map((b) => listButton(
                  blockLabel(b),
                  Boolean(blockSel) && blockSel.id === b.id,
                  Object.keys((changes[zone] || {})[`screen:${currentCard.id}`] || {}).some((k) => k === b.id || k.startsWith(`${b.id}/`)),
                  () => selectBlock(b),
                  b.id
                ))}
              </div>
            )}

            {/* 2. only the parts of the clicked block (its whole card, then the text, picture, button... it really has) */}
            {supported && blockSel && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <div style={{ fontSize: '0.8rem', fontWeight: 700, color: '#0f172a' }}>Parts of: {blockLabel(blockSel)}</div>
                {blockParts[blockSel.id] === undefined && <div style={{ fontSize: '0.72rem', color: '#64748b' }}>Reading the parts…</div>}
                {blockParts[blockSel.id] && partList.length === 0 && (
                  <div style={{ fontSize: '0.72rem', color: '#92400e', background: '#fffbeb', border: '1px solid #fde68a', borderRadius: '8px', padding: '0.5rem' }}>
                    The LMS player did not list the parts of this element. The player on the server is probably an older build: upload the newest player build, then hard-refresh (Ctrl+F5). You can still edit the whole card below.
                  </div>
                )}
                {partList.map((p) => listButton(
                  p.label || p.id,
                  selectedId === p.id,
                  Object.keys((((changes[zone] || {})[`screen:${currentCard.id}`] || {})[p.id]) || {}).length > 0,
                  () => selectPart(p.id),
                  p.id
                ))}
              </div>
            )}

            {/* 3. the fields (size, position, text size...) of what was clicked */}
            {supported && selected && editorBox}

            {supported && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem', borderTop: '1px solid #f1f5f9', paddingTop: '0.8rem' }}>
                <div style={{ fontSize: '0.8rem', fontWeight: 700, color: '#0f172a' }}>Layout settings (all 6 zones)</div>
                <textarea id="lms-layout-settings" readOnly value={hasChanges ? settingsText : 'No changes yet.'} rows={8}
                  style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'monospace', fontSize: '0.72rem', border: '1px solid #cbd5e1', borderRadius: '8px', padding: '0.5rem' }} />
                <div style={{ display: 'flex', gap: '0.5rem' }}>
                  <button type="button" disabled={!hasChanges} onClick={copySettings}
                    style={{ flex: 1, padding: '0.45rem', fontSize: '0.8rem', fontWeight: 600, borderRadius: '6px', border: 'none', background: hasChanges ? '#0b57d0' : '#cbd5e1', color: '#fff', cursor: hasChanges ? 'pointer' : 'not-allowed' }}>
                    {copied ? 'Copied' : 'Copy settings'}
                  </button>
                  <button type="button" onClick={resetAll}
                    style={{ padding: '0.45rem 0.8rem', fontSize: '0.8rem', fontWeight: 600, borderRadius: '6px', border: '1px solid #cbd5e1', background: '#fff', color: '#334155', cursor: 'pointer' }}>
                    Reset
                  </button>
                </div>
                <button type="button" onClick={saveLayout} disabled={!unsaved}
                  style={{ padding: '0.5rem', fontSize: '0.8rem', fontWeight: 700, borderRadius: '6px', border: 'none', background: unsaved ? '#16a34a' : '#cbd5e1', color: '#fff', cursor: unsaved ? 'pointer' : 'not-allowed' }}>
                  {unsaved ? 'Save layout with this lesson' : 'Layout saved'}
                </button>
                {saveMsg && <div style={{ fontSize: '0.72rem', color: '#475569' }}>{saveMsg}</div>}
                {publishedVersion && (
                  <div style={{ fontSize: '0.72rem', color: '#92400e', background: '#fffbeb', border: '1px solid #fde68a', borderRadius: '8px', padding: '0.5rem' }}>
                    This lesson is published as version {publishedVersion}. Layout changes reach students only after it is submitted again under a new version and Super Admin approves.
                  </div>
                )}
                <div style={{ fontSize: '0.7rem', color: '#64748b' }}>The saved layout is part of the lesson. When Super Admin approves the lesson, the package carries it and the LMS shows the elements at these places and sizes.</div>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};

export default LmsEnginePreview;
