// Native Adobe Premiere Pro Export UI integrated into WanGP Showrunner.
import { state, actions } from '../assets/js/app.js';
import { icon, esc, h, toast, formatDuration, availability } from '../assets/js/ui.js';

const CSS_ID = 'sr-premiere-css';
const PREFS_KEY = 'sr.premiere.prefs';
const PR_MARK = '<span class="sr-pr-tag" aria-hidden="true">Pr</span>';
const APP_ROOT = new URL('../', import.meta.url);

if (!document.getElementById(CSS_ID)) {
  const link = document.createElement('link');
  link.id = CSS_ID;
  link.rel = 'stylesheet';
  link.href = new URL('premiere.css', import.meta.url).href;
  document.head.appendChild(link);
}

function loadPrefs() {
  const defaults = {
    mode: 'prproj_bundle',
    fps: '',
    include_unused_takes: true,
    include_markers: true,
    include_subtitles: true,
    include_overlays: true,
    include_image_motion: true,
    local_root: '',
    path_replace_from: '',
    path_replace_to: '',
  };
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    const prefs = raw ? { ...defaults, ...JSON.parse(raw) } : defaults;
    // Migrate saved preferences from the pre-native XML exporter.
    if (prefs.mode === 'bundle') prefs.mode = 'prproj_bundle';
    if (prefs.mode === 'xml') prefs.mode = 'prproj';
    return prefs;
  } catch {
    return defaults;
  }
}

function savePrefs(prefs) {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    /* ignore storage limits */
  }
}

function syncButtonState(btn, blockedReason, defaultTitle) {
  if (!btn) return;
  btn.disabled = Boolean(blockedReason);
  btn.title = blockedReason || defaultTitle;
}

function injectButtons() {
  if (!state.pid || !state.doc) return;
  const doc = state.doc;
  const blocked = actions.assembleBlocked(doc);

  // 1. Timeline transport bar: place Premiere button right next to Assemble
  const transport = document.querySelector('#view .tl #transport');
  if (transport) {
    let tlBtn = document.getElementById('sr-premiere-tl');
    const assembleBtn = transport.querySelector('#assemble');
    if (!tlBtn && assembleBtn) {
      tlBtn = h(
        `<button class="btn small sr-premiere-btn" id="sr-premiere-tl" ${availability(
          blocked,
          'Export this edit as an Adobe Premiere Pro project (XML + media bundle)'
        )}>${PR_MARK}<span>Premiere</span></button>`
      );
      assembleBtn.insertAdjacentElement('afterend', tlBtn);
      tlBtn.onclick = () => openPremiereModal(null);
    } else if (tlBtn) {
      syncButtonState(tlBtn, blocked, 'Export this edit as an Adobe Premiere Pro project (XML + media bundle)');
    }
  }

  // 2. Deliver view: "Before the final cut" card + Version card
  const deliver = document.querySelector('#view .deliver');
  if (deliver) {
    const assembleBtn = deliver.querySelector('#assemble');
    let deliverBtn = document.getElementById('sr-premiere-deliver');
    if (assembleBtn && !deliverBtn) {
      const actionRow = assembleBtn.closest('.row');
      if (actionRow) {
        const extraRow = h(
          `<div class="row" style="margin-top:8px"><button class="btn grow sr-premiere-btn" id="sr-premiere-deliver" ${availability(
            blocked,
            'Export the current cut as an Adobe Premiere Pro project instead of only a rendered video'
          )}>${PR_MARK}<span>Export Premiere Pro Project…</span></button></div>`
        );
        actionRow.insertAdjacentElement('afterend', extraRow);
        deliverBtn = extraRow.querySelector('#sr-premiere-deliver');
        deliverBtn.onclick = () => openPremiereModal(null);
      }
    } else if (deliverBtn) {
      syncButtonState(
        deliverBtn,
        blocked,
        'Export the current cut as an Adobe Premiere Pro project instead of only a rendered video'
      );
    }

    // Version info card: right below the primary Download video button
    const downloadLink = deliver.querySelector('.deliver-hero a[download]');
    let versionBtn = document.getElementById('sr-premiere-version');
    if (downloadLink && !versionBtn) {
      versionBtn = h(
        `<button class="btn sr-premiere-btn" id="sr-premiere-version" style="margin-top:8px;width:100%" title="Export this version as an Adobe Premiere Pro project">${PR_MARK}<span>Export version for Premiere…</span></button>`
      );
      downloadLink.insertAdjacentElement('afterend', versionBtn);
      versionBtn.onclick = () => {
        const selectedCard = deliver.querySelector('.version.on');
        const versionId = selectedCard?.dataset.version || null;
        openPremiereModal(versionId);
      };
    }
  }
}

function summarizeDoc(doc) {
  const included = (doc.shots || []).filter(s => s.included);
  const withTakes = included.filter(s => s.takes && s.takes.length);
  const takes = withTakes.map(s => actions.take(s)).filter(Boolean);
  const totalSec = withTakes.reduce((acc, s) => {
    const t = actions.take(s);
    const start = +(s.trim?.[0] || 0);
    const end = s.trim?.[1] != null ? +s.trim[1] : (t?.duration_s || s.duration_s || 5);
    const speed = t?.kind === 'image' ? 1 : +(s.speed || 1);
    return acc + Math.max(0.1, (end - start) / speed);
  }, 0);
  const audioCount =
    (doc.edit?.audio_tracks?.length || 0) +
    (doc.brief?.song && doc.edit?.audio_mode !== 'clips' ? 1 : 0);
  const overlayCount = doc.edit?.overlays?.length || 0;
  const unusedCount = (doc.shots || []).reduce((n, s) => {
    const chosen = s.chosen_take;
    return n + (s.takes || []).filter(t => t.id !== chosen).length;
  }, 0);
  return {
    clips: withTakes.length,
    missing: included.length - withTakes.length,
    duration_s: totalSec,
    audioCount,
    overlayCount,
    unusedCount,
    hasTakes: takes.length > 0,
  };
}

function openPremiereModal(versionId) {
  if (!state.pid || !state.doc) return;
  const doc = state.doc;
  const info = summarizeDoc(doc);
  if (!info.hasTakes && !versionId) {
    toast('Shoot at least one shot first: the Premiere sequence needs at least one take.', 'error', 6000);
    return;
  }

  const versionIndex = versionId
    ? doc.deliverables.findIndex(item => item.id === versionId) + 1
    : 0;
  const versionLabel = versionId && versionIndex > 0 ? `Version ${versionIndex}` : 'Current Edit';
  const prefs = loadPrefs();

  const back = h('<div class="modal-back"><div class="modal sr-premiere-modal" role="dialog" aria-modal="true" aria-labelledby="sr-pr-title"></div></div>');
  const modal = back.querySelector('.modal');

  const close = () => {
    back.remove();
    document.removeEventListener('keydown', onKey);
  };
  const onKey = event => {
    if (event.key === 'Escape' && !document.querySelector('.modal-back ~ .modal-back')) {
      event.stopPropagation();
      close();
    }
  };
  back.addEventListener('click', event => {
    if (event.target === back) close();
  });
  document.addEventListener('keydown', onKey);

  const toggleRow = (key, title, hint) => `
    <label class="setting-row" data-toggle-row="${key}">
      <span><b>${esc(title)}</b><span class="muted">${esc(hint)}</span></span>
      <span class="toggle ${prefs[key] ? 'on' : ''}" role="switch" aria-checked="${prefs[key] ? 'true' : 'false'}" tabindex="0" data-toggle="${key}"></span>
    </label>`;

  modal.innerHTML = `
    <div class="sr-pr-head">
      <span class="sr-premiere-badge">Pr</span>
      <div class="col grow" style="gap:2px">
        <h3 id="sr-pr-title">Export to Adobe Premiere Pro</h3>
        <span class="muted" style="font-size:12.5px">${esc(doc.title)} · ${esc(versionLabel)}</span>
      </div>
      <button class="btn small ghost icon" id="sr-pr-close" title="Close">${icon('x')}</button>
    </div>

    <div class="sr-pr-summary">
      <span class="chip">${icon('film')} ${info.clips} shot${info.clips === 1 ? '' : 's'}</span>
      <span class="chip">${icon('clock')} ~${esc(formatDuration(info.duration_s))}</span>
      <span class="chip">${icon('audio')} ${info.audioCount} extra audio</span>
      <span class="chip">${icon('layers')} ${info.overlayCount} overlay${info.overlayCount === 1 ? '' : 's'}</span>
      ${info.missing ? `<span class="chip" style="color:var(--amber)">${icon('alert')} ${info.missing} unshot skipped</span>` : ''}
    </div>

    <div class="sr-pr-grid">
      <div class="field">
        <div class="label">${icon('download')} Export package</div>
        <div class="seg" id="sr-pr-mode">
          <button type="button" class="${prefs.mode === 'prproj' ? 'on' : ''}" data-mode="prproj">Project (.prproj)</button>
          <button type="button" class="${prefs.mode === 'prproj_bundle' ? 'on' : ''}" data-mode="prproj_bundle">Project + media (.zip)</button>
        </div>
      </div>
      <div class="field">
        <div class="label">${icon('video')} Sequence frame rate</div>
        <select class="select" id="sr-pr-fps">
          <option value="" ${prefs.fps === '' ? 'selected' : ''}>Auto (matches edit)</option>
          <option value="24" ${prefs.fps === '24' ? 'selected' : ''}>24 fps (Cinema)</option>
          <option value="23.976" ${prefs.fps === '23.976' ? 'selected' : ''}>23.976 fps (NTSC)</option>
          <option value="25" ${prefs.fps === '25' ? 'selected' : ''}>25 fps (PAL)</option>
          <option value="29.97" ${prefs.fps === '29.97' ? 'selected' : ''}>29.97 fps (NTSC)</option>
          <option value="30" ${prefs.fps === '30' ? 'selected' : ''}>30 fps</option>
          <option value="60" ${prefs.fps === '60' ? 'selected' : ''}>60 fps</option>
        </select>
      </div>
    </div>

    <div class="sr-pr-toggles">
      ${toggleRow('include_unused_takes', 'Include unused takes, bin & cast media', 'Adds extra takes, bin files, and cast references into Premiere project bins.')}
      ${toggleRow('include_overlays', 'Include text & card overlays (V2)', 'Adds Showrunner title and card images on an upper video track.')}
    </div>

    <div class="sr-pr-pathbox" id="sr-pr-pathbox"></div>

    <div class="sr-pr-note">
      Generates an Adobe Premiere Pro project (<code>.prproj</code>) that opens directly in Premiere. Choose the ZIP option to include a copy of the referenced media.
    </div>

    <div class="actions">
      <button class="btn" id="sr-pr-cancel">Cancel</button>
      <button class="btn primary" id="sr-pr-go">${icon('download')} Export Premiere Project</button>
    </div>
  `;

  const pathBox = modal.querySelector('#sr-pr-pathbox');
  function renderPathBox() {
    if (prefs.mode === 'prproj_bundle' || prefs.mode === 'bundle') {
      pathBox.innerHTML = `
        <div class="label" style="margin-bottom:2px">${icon('layers')} Target extract folder (optional)</div>
        <input class="input" id="sr-pr-local-root" value="${esc(prefs.local_root)}" placeholder="Leave blank for portable links (e.g. D:\\Projects\\MyFilm)">
        <span class="sr-pr-note">If left blank, unzip anywhere and when Premiere asks for the first clip, point <b>Link Media</b> to the extracted <code>media</code> folder to relink all clips in one click.</span>`;
      pathBox.querySelector('#sr-pr-local-root').addEventListener('input', e => {
        prefs.local_root = e.target.value;
        savePrefs(prefs);
      });
    } else {
      pathBox.innerHTML = `
        <div class="label" style="margin-bottom:2px">${icon('layers')} Optional path remap (server → editing PC)</div>
        <div class="sr-pr-grid">
          <input class="input" id="sr-pr-from" value="${esc(prefs.path_replace_from)}" placeholder="From: /path/to/WanGP">
          <input class="input" id="sr-pr-to" value="${esc(prefs.path_replace_to)}" placeholder="To: Z:/WanGP">
        </div>
        <span class="sr-pr-note">The project references WanGP's disk paths directly (no media duplication). Fill these if Premiere runs on another OS via a mapped drive.</span>`;
      pathBox.querySelector('#sr-pr-from').addEventListener('input', e => {
        prefs.path_replace_from = e.target.value;
        savePrefs(prefs);
      });
      pathBox.querySelector('#sr-pr-to').addEventListener('input', e => {
        prefs.path_replace_to = e.target.value;
        savePrefs(prefs);
      });
    }
  }
  renderPathBox();

  modal.querySelector('#sr-pr-close').onclick = close;
  modal.querySelector('#sr-pr-cancel').onclick = close;

  modal.querySelectorAll('#sr-pr-mode button').forEach(btn => {
    btn.onclick = () => {
      prefs.mode = btn.dataset.mode;
      savePrefs(prefs);
      modal.querySelectorAll('#sr-pr-mode button').forEach(b => b.classList.toggle('on', b.dataset.mode === prefs.mode));
      renderPathBox();
    };
  });

  modal.querySelector('#sr-pr-fps').addEventListener('change', e => {
    prefs.fps = e.target.value;
    savePrefs(prefs);
  });

  modal.querySelectorAll('[data-toggle-row]').forEach(row => {
    const key = row.dataset.toggleRow;
    const sw = row.querySelector('[data-toggle]');
    const flip = () => {
      prefs[key] = !prefs[key];
      savePrefs(prefs);
      sw.classList.toggle('on', prefs[key]);
      sw.setAttribute('aria-checked', prefs[key] ? 'true' : 'false');
    };
    row.addEventListener('click', e => {
      e.preventDefault();
      flip();
    });
    sw.addEventListener('keydown', e => {
      if (e.key === ' ' || e.key === 'Enter') {
        e.preventDefault();
        flip();
      }
    });
  });

  const exportBtn = modal.querySelector('#sr-pr-go');
  exportBtn.onclick = async () => {
    exportBtn.disabled = true;
    exportBtn.innerHTML = `<span class="spinner"></span> ${prefs.mode.includes('bundle') ? 'Packaging bundle…' : 'Generating project…'}`;
    try {
      const payload = {
        mode: prefs.mode,
        version_id: versionId || null,
        fps: prefs.fps ? Number(prefs.fps) : null,
        include_unused_takes: Boolean(prefs.include_unused_takes),
        include_markers: Boolean(prefs.include_markers),
        include_subtitles: Boolean(prefs.include_subtitles),
        include_overlays: Boolean(prefs.include_overlays),
        include_image_motion: Boolean(prefs.include_image_motion),
        local_root: prefs.local_root || '',
        path_replace_from: prefs.path_replace_from || '',
        path_replace_to: prefs.path_replace_to || '',
      };
      const resp = await fetch(new URL(`api/productions/${encodeURIComponent(state.pid)}/premiere-export`, APP_ROOT), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const text = await resp.text();
      let data = null;
      try {
        data = text ? JSON.parse(text) : null;
      } catch {
        data = { detail: text };
      }
      if (!resp.ok) {
        throw new Error(data?.detail || `${resp.status} ${resp.statusText}`);
      }

      const dl = document.createElement('a');
      dl.href = new URL(data.download_url, APP_ROOT).href;
      dl.download = data.filename;
      dl.style.display = 'none';
      document.body.appendChild(dl);
      dl.click();
      dl.remove();

      const sum = data.summary || {};
      toast(
        `Premiere Pro project ready: ${sum.clips || 0} clips, ${sum.audio_tracks || 0} audio tracks. Open the downloaded .prproj in Premiere Pro.`,
        'ok',
        7000
      );
      close();
    } catch (error) {
      exportBtn.disabled = false;
      exportBtn.innerHTML = `${icon('download')} Export Premiere Project`;
      toast(error.message || 'Premiere export failed.', 'error', 7000);
    }
  };

  (document.getElementById('overlay-root') || document.body).append(back);
}

let scheduled = false;
function scheduleSync() {
  if (scheduled) return;
  scheduled = true;
  requestAnimationFrame(() => {
    scheduled = false;
    injectButtons();
  });
}

const appRoot = document.getElementById('app') || document.body;
const observer = new MutationObserver(scheduleSync);
observer.observe(appRoot, { childList: true, subtree: true });
window.addEventListener('hashchange', scheduleSync);
scheduleSync();
