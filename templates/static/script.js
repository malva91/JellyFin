const DOM = {
  tmdbDot: document.getElementById('tmdbDot'),
  openaiDot: document.getElementById('openaiDot'),
  ffprobeDot: document.getElementById('ffprobeDot'),
  planBox: document.getElementById('planBox'),
  summaryEl: document.getElementById('summary'),
  summaryGrid: document.getElementById('summaryGrid'),
  sumTotal: document.getElementById('sumTotal'),
  sumMovies: document.getElementById('sumMovies'),
  sumTv: document.getElementById('sumTv'),
  sumSelected: document.getElementById('sumSelected'),
  resultsEl: document.getElementById('results'),
  runState: document.getElementById('runState'),
  tableWrap: document.getElementById('tableWrap'),
  selInfo: document.getElementById('selInfo'),
  modal: document.getElementById('modal'),
  review: document.getElementById('review'),
  logbox: document.getElementById('logbox'),
  bar: document.getElementById('bar'),
  activityPhase: document.getElementById('activityPhase'),
  activityCount: document.getElementById('activityCount'),
  activityItem: document.getElementById('activityItem'),
  activitySignal: document.getElementById('activitySignal'),
  toast: document.getElementById('toast'),
  modeSel: document.getElementById('modeSel'),
  form: document.getElementById('form')
};

let currentPlan = null;
let evtSource = null;
let evtHandlers = null;
let currentMode = 'auto';
let toastTimeout = null;
let activityTimer = null;
let phaseStartedAt = null;
let lastSignalAt = null;

// ============== PERFORMANCE UTILITIES ==============
const Debounce = {
  timers: new Map(),
  
  /**Esegui funzione con debounce (rimanda esecuzione)*/
  call(key, fn, delay = 300) {
    if (this.timers.has(key)) {
      clearTimeout(this.timers.get(key));
    }
    this.timers.set(key, setTimeout(() => {
      fn();
      this.timers.delete(key);
    }, delay));
  },
  
  cancel(key) {
    if (this.timers.has(key)) {
      clearTimeout(this.timers.get(key));
      this.timers.delete(key);
    }
  },
  
  /**Cancella tutti i timer (per cleanup)*/
  cancelAll() {
    for (const id of this.timers.values()) {
      clearTimeout(id);
    }
    this.timers.clear();
  }
};

function scheduleRenderTable(delay = 300) {
  Debounce.call('render-table', () => renderTable(), delay);
}

function closeEventSource() {
  if (!evtSource) return;

  if (evtHandlers) {
    evtSource.removeEventListener('log', evtHandlers.log);
    evtSource.removeEventListener('status', evtHandlers.status);
    evtSource.removeEventListener('heartbeat', evtHandlers.heartbeat);
    evtSource.removeEventListener('plan', evtHandlers.plan);
    evtSource.removeEventListener('error', evtHandlers.error);
    evtHandlers = null;
  }

  try {
    evtSource.close();
  } catch (err) {
    console.error('Errore chiusura stream:', err);
  }
  evtSource = null;
}

function formatDuration(ms) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return mins ? `${mins}m ${String(secs).padStart(2, '0')}s` : `${secs}s`;
}

function markSignal() {
  lastSignalAt = Date.now();
}

function startActivityTimer() {
  if (activityTimer) clearInterval(activityTimer);
  activityTimer = setInterval(updateActivitySignal, 1000);
  updateActivitySignal();
}

function stopActivityTimer(finalText = '') {
  if (activityTimer) clearInterval(activityTimer);
  activityTimer = null;
  if (finalText) DOM.activitySignal.textContent = finalText;
}

function updateActivitySignal() {
  const now = Date.now();
  const phaseAge = phaseStartedAt ? formatDuration(now - phaseStartedAt) : '0s';
  const signalAgeMs = lastSignalAt ? now - lastSignalAt : null;
  const signalAge = signalAgeMs === null ? '-' : formatDuration(signalAgeMs);
  const alive = signalAgeMs !== null && signalAgeMs < 15000;
  DOM.activitySignal.textContent = `${alive ? 'Vivo' : 'Attesa segnale'} · fase ${phaseAge} · ultimo ${signalAge}`;
}

const Utils = {
  dot(el, state) {
    el.classList.remove('ok', 'warn', 'err');
    if (state === 'ok') el.classList.add('ok');
    else if (state === 'warn') el.classList.add('warn');
    else if (state === 'err') el.classList.add('err');
  },

  showToast(msg) {
    if (toastTimeout) clearTimeout(toastTimeout);
    DOM.toast.textContent = msg;
    DOM.toast.style.display = 'block';
    toastTimeout = setTimeout(() => {
      DOM.toast.style.display = 'none';
    }, 2600);
  },

  escapeHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
  },

  escapeAttr(s) {
    return String(s ?? '').replace(/"/g, '&quot;');
  },

  trimMid(s, max) {
    s = String(s || '');
    if (s.length <= max) return s;
    const half = Math.max(4, (max - 3) >> 1);
    return s.slice(0, half) + '...' + s.slice(-half);
  },

  sanitizeName(s) {
    return String(s || '')
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .replace(/[\\/:*?"<>|]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
  },

  extFrom(it) {
    const value = it?.dest?.filename || it?.src_path || '';
    return value.match(/\.[^.\\\/]+$/)?.[0] || '';
  },

  two(n) {
    return String(parseInt(n || 1, 10)).padStart(2, '0');
  },

  onlyInt(v) {
    v = String(v || '').replace(/[^0-9]/g, '');
    return v ? parseInt(v, 10) : null;
  },

  formToParams() {
    const fd = new FormData(DOM.form);
    const params = new URLSearchParams();
    for (const [k, v] of fd.entries()) {
      if (k === 'dst' && !String(v || '').trim()) continue;
      params.append(k, v);
    }
    return params;
  },

  isTv(it) {
    return (it.media_type || '').toLowerCase() === 'tv';
  },

  isMovie(it) {
    return (it.media_type || '').toLowerCase() === 'movie';
  },

  apiDotState(status) {
    if (!status?.present) return 'warn';
    if (status.ok) return 'ok';
    const msg = String(status.msg || '').toLowerCase();
    if (msg.includes('401') || msg.includes('chiave non valida')) return 'err';
    return 'warn';
  }
};

async function checkAPIs() {
  try {
    const r = await fetch('/check');
    const { tmdb, openai, ffprobe } = await r.json();
    Utils.dot(DOM.tmdbDot, Utils.apiDotState(tmdb));
    Utils.dot(DOM.openaiDot, Utils.apiDotState(openai));
    Utils.dot(DOM.ffprobeDot, Utils.apiDotState(ffprobe));
    DOM.tmdbDot.parentElement.title = tmdb.msg || 'TMDb';
    DOM.openaiDot.parentElement.title = openai.msg || 'AI';
    DOM.ffprobeDot.parentElement.title = ffprobe.msg || 'ffprobe';
  } catch (err) {
    console.error('Errore verifica API:', err);
  }
}

function appendLog(line) {
  markSignal();
  const t = new Date().toLocaleTimeString();
  DOM.logbox.textContent += `[${t}] ${line}\n`;
  DOM.logbox.scrollTop = DOM.logbox.scrollHeight;
}

function setProgress(pct) {
  DOM.bar.style.width = `${Math.max(0, Math.min(100, pct))}%`;
}

function setActivity({ phase = '', pct = null, current = 0, total = 0, item = '' } = {}) {
  markSignal();
  if (phase) {
    if (DOM.activityPhase.textContent !== phase) phaseStartedAt = Date.now();
    DOM.activityPhase.textContent = phase;
    DOM.runState.textContent = phase.toUpperCase();
  }
  if (pct !== null && typeof pct !== 'undefined') setProgress(pct);
  DOM.activityCount.textContent = total ? `${current || 0} / ${total}` : (current ? String(current) : '0 / 0');
  DOM.activityItem.textContent = item || '-';
}

function clearUI() {
  currentPlan = null;
  Debounce.cancelAll();  // Cancella timer in sospeso
  closeEventSource();
  stopActivityTimer('In attesa');
  phaseStartedAt = null;
  lastSignalAt = null;
  DOM.summaryEl.textContent = 'Nessun piano caricato.';
  DOM.summaryGrid.style.display = 'none';
  DOM.resultsEl.textContent = '';
  DOM.tableWrap.innerHTML = '';
  DOM.planBox.value = '';
  DOM.logbox.textContent = '';
  setProgress(0);
  setActivity({ phase: 'In attesa', pct: 0 });
  updateSelCounter();
  DOM.runState.textContent = 'PRONTO';
}

async function generatePlan(e) {
  if (e) e.preventDefault();

  currentMode = DOM.modeSel?.value || 'auto';
  DOM.runState.textContent = 'GENERO...';
  DOM.summaryEl.textContent = 'Generazione piano in corso...';
  DOM.summaryGrid.style.display = 'none';
  DOM.resultsEl.textContent = '';
  DOM.tableWrap.innerHTML = '';
  DOM.logbox.textContent = '';
  setProgress(5);
  setActivity({ phase: 'Avvio', pct: 5 });
  updateSelCounter();
  
  // Cancella tutti i debounce timer pendenti
  Debounce.cancelAll();

  // Chiudi EventSource precedente correttamente
  closeEventSource();
  phaseStartedAt = Date.now();
  markSignal();
  startActivityTimer();

  evtSource = new EventSource('/plan_stream?' + Utils.formToParams().toString());
  const source = evtSource;

  evtHandlers = {
    log(ev) {
      try {
        const data = JSON.parse(ev.data);
        if (!data?.msg) return;
        appendLog(data.msg);
      } catch (err) {
        console.error('Errore parsing log:', err);
      }
    },

    status(ev) {
      try {
        setActivity(JSON.parse(ev.data));
      } catch (err) {
        console.error('Errore parsing stato:', err);
      }
    },

    heartbeat() {
      markSignal();
      updateActivitySignal();
    },

    plan(ev) {
      try {
        markSignal();
        currentPlan = JSON.parse(ev.data);
        currentPlan.mode = currentMode;
        (currentPlan.items || []).forEach(it => {
          if (typeof it.include === 'undefined') it.include = true;
          if (typeof it.media_type === 'string') it.media_type = it.media_type.toLowerCase();
          syncDestFromFields(it, false);
        });
        DOM.planBox.value = JSON.stringify(currentPlan, null, 2);
        renderTable();
        const totalItems = currentPlan.items?.length || 0;
        const previousPhase = DOM.activityPhase.textContent || '';
        if (totalItems > 0) {
          DOM.runState.textContent = 'PIANO PRONTO';
          setActivity({
            phase: 'Piano pronto',
            pct: 100,
            current: totalItems,
            total: totalItems
          });
          appendLog('Piano generato.');
        } else {
          const phase = /cartella|nessun/i.test(previousPhase) ? previousPhase : 'Nessun elemento';
          setActivity({ phase, pct: 100, current: 0, total: 0 });
          appendLog('Nessun elemento da mostrare.');
        }
      } catch (err) {
        appendLog('Errore parsing piano: ' + err.message);
        Utils.showToast('Errore nel piano');
      } finally {
        stopActivityTimer('Completato');
        if (evtSource === source) closeEventSource();
      }
    },

    error() {
      appendLog('Stream chiuso o non raggiungibile.');
      stopActivityTimer('Stream chiuso');
      if (evtSource === source) closeEventSource();
    }
  };

  source.addEventListener('log', evtHandlers.log);
  source.addEventListener('status', evtHandlers.status);
  source.addEventListener('heartbeat', evtHandlers.heartbeat);
  source.addEventListener('plan', evtHandlers.plan);
  source.addEventListener('error', evtHandlers.error);
}

function updateSelCounter() {
  const total = (currentPlan?.items || []).length;
  const sel = (currentPlan?.items || []).filter(x => x.include).length;
  DOM.selInfo.innerHTML = `<span class="dot ${sel > 0 ? 'ok' : 'warn'}"></span> ${sel} selezionati / ${total}`;
  DOM.sumSelected.textContent = sel;
}

function syncDestFromFields(it, overwriteFilename = true) {
  it.dest = it.dest || {};
  const title = Utils.sanitizeName(it.series_title || (Utils.isMovie(it) ? 'Film' : 'Serie'));
  const ext = Utils.extFrom(it);

  if (Utils.isMovie(it)) {
    const year = it.year ? parseInt(it.year, 10) : null;
    const movieDir = year ? `${title} (${year})` : title;
    if (overwriteFilename) {
      if (it.dest.season_dir) it.dest.season_dir = movieDir;
      else it.dest.series_dir = movieDir;
    } else if (!it.dest.series_dir) {
      it.dest.series_dir = movieDir;
    }
    if (overwriteFilename || !it.dest.filename) {
      it.dest.filename = `${title}${ext}`;
    }
  } else {
    const season = it.season || 1;
    const episode = it.episode || 1;
    const epCode = `S${Utils.two(season)}E${Utils.two(episode)}`;
    const epTitle = Utils.sanitizeName(it.episode_title || '');
    it.dest.series_dir = title;
    it.dest.season_dir = `Season ${Utils.two(season)}`;
    if (overwriteFilename || !it.dest.filename) {
      it.dest.filename = epTitle
        ? `${title} - ${epCode} - ${epTitle}${ext}`
        : `${title} - ${epCode}${ext}`;
    }
  }
  it.dest.full_path = '';
}

function matchBadge(it) {
  const status = it.match_status || '';
  if (!status || status === 'not-checked') return '<span class="match-badge match-warn">Locale</span>';
  const score = typeof it.match_score === 'number' ? ` ${Math.round(it.match_score * 100)}%` : '';
  const labels = {
    matched: `Match${score}`,
    suggested: `Da scegliere${score}`,
    'not-found': 'No match'
  };
  const cls = status === 'matched' ? 'match-ok' : (status === 'suggested' ? 'match-warn' : 'match-err');
  return `<span class="match-badge ${cls}" title="Riscontro TMDb: ${status}${score}">${labels[status] || status}</span>`;
}

function suggestionPanel(it, idx) {
  if (it.match_status === 'matched') return '';
  const list = Array.isArray(it.suggestions) ? it.suggestions : [];
  if (!list.length) return '';
  return `<div class="suggestions">${list.slice(0, 3).map((s, pos) => {
    const label = `${s.title || ''}${s.year ? ` (${s.year})` : ''}`;
    const score = typeof s.score === 'number' ? `${Math.round(s.score * 100)}%` : '';
    return `<button type="button" class="suggestion-btn" title="${Utils.escapeAttr(s.overview || label)}"
        onclick="applySuggestion(${idx}, ${pos})">
        ${Utils.escapeHtml(Utils.trimMid(label, 38))}${score ? ` <span>${score}</span>` : ''}
      </button>`;
  }).join('')}</div>`;
}

function detailCell(it, idx, disabled) {
  if (Utils.isMovie(it)) {
    const year = it.year || '';
    return `<label class="mini-label">Anno
      <input type="text" value="${Utils.escapeAttr(year)}" ${disabled}
        oninput="editField(${idx}, 'year', Utils.onlyInt(this.value))">
    </label>`;
  }

  return `<div class="tv-details">
    <label class="mini-label">S
      <input type="text" value="${Utils.escapeAttr(it.season || '')}" ${disabled}
        oninput="editField(${idx}, 'season', Utils.onlyInt(this.value))">
    </label>
    <label class="mini-label">E
      <input type="text" value="${Utils.escapeAttr(it.episode || '')}" ${disabled}
        oninput="editField(${idx}, 'episode', Utils.onlyInt(this.value))">
    </label>
    <label class="mini-label ep-title">Titolo episodio
      <input type="text" value="${Utils.escapeAttr(it.episode_title || '')}" ${disabled}
        oninput="editField(${idx}, 'episode_title', this.value)">
    </label>
  </div>`;
}

function renderSection(title, rows) {
  if (!rows.length) return '';
  let html = `<div class="sectionTitle">${title}</div>`;
  html += `<table class="media-table"><thead><tr>
    <th class="check-col"></th>
    <th>Originale</th>
    <th>Titolo</th>
    <th>Dettagli</th>
    <th>Nome finale</th>
    <th>Riscontro</th>
    <th>Azione</th>
  </tr></thead><tbody>`;

  rows.forEach(({ it, idx }) => {
    const st = it.applied_status || '';
    const disabled = st ? 'disabled' : '';
    const rowClass = st === 'moved' ? 'okrow lock' :
      (st && st.startsWith('skipped')) ? 'skiprow lock' :
      (st === 'error' ? 'errrow lock' : '');

    html += `<tr class="${rowClass}" data-idx="${idx}">
      <td class="check-col">
        <input type="checkbox" ${it.include ? 'checked' : ''} ${disabled}
          onchange="toggleInclude(${idx}, this.checked)">
      </td>
      <td class="mono original-cell" title="${Utils.escapeAttr(it.src_path || '')}">
        ${Utils.escapeHtml(Utils.trimMid(it.src_path || '', 68))}
      </td>
      <td>
        <input type="text" value="${Utils.escapeAttr(it.series_title || '')}" ${disabled}
          oninput="editField(${idx}, 'series_title', this.value)">
      </td>
      <td>${detailCell(it, idx, disabled)}</td>
      <td>
        <input class="mono final-name" type="text" value="${Utils.escapeAttr(it.dest?.filename || '')}" ${disabled}
          oninput="editFilename(${idx}, this.value)">
        <div class="path-preview" title="${Utils.escapeAttr(finalPathFor(it))}">
          ${Utils.escapeHtml(Utils.trimMid(finalPathFor(it), 96))}
        </div>
      </td>
      <td class="match-cell">${matchBadge(it)}${suggestionPanel(it, idx)}</td>
      <td class="action-cell">
        <select ${disabled} onchange="editField(${idx}, 'action', this.value)">
          <option ${it.action === 'move' ? 'selected' : ''} value="move">Sposta</option>
          <option ${it.action === 'copy' ? 'selected' : ''} value="copy">Copia</option>
        </select>
        <select ${disabled} onchange="editField(${idx}, 'on_conflict', this.value)">
          <option ${it.on_conflict === 'rename' ? 'selected' : ''} value="rename">Rinomina conflitto</option>
          <option ${it.on_conflict === 'skip' ? 'selected' : ''} value="skip">Salta conflitto</option>
          <option ${it.on_conflict === 'overwrite' ? 'selected' : ''} value="overwrite">Sovrascrivi</option>
        </select>
      </td>
    </tr>`;
  });

  html += '</tbody></table>';
  return html;
}

function renderTable() {
  if (!currentPlan) return;

  const all = currentPlan.items || [];
  const movies = [];
  const tv = [];

  all.forEach((it, idx) => {
    if (Utils.isMovie(it)) movies.push({ it, idx });
    else tv.push({ it, idx });
  });

  const total = all.length;
  const sel = all.filter(x => x.include).length;
  DOM.summaryEl.innerHTML = `<b>${total}</b> elementi - root: <span class="mono">${Utils.escapeHtml(currentPlan.root_destination || '')}</span>`;
  DOM.summaryGrid.style.display = 'grid';
  DOM.sumTotal.textContent = total;
  DOM.sumMovies.textContent = movies.length;
  DOM.sumTv.textContent = tv.length;
  DOM.sumSelected.textContent = sel;

  const mode = currentMode || currentPlan.mode || 'auto';
  let html = '';
  if (mode === 'movies') html += renderSection('Film', movies);
  else if (mode === 'tv') html += renderSection('Serie TV', tv);
  else {
    html += renderSection('Film', movies);
    html += renderSection('Serie TV', tv);
  }

  DOM.tableWrap.innerHTML = html;
  DOM.planBox.value = JSON.stringify(currentPlan, null, 2);
  updateSelCounter();
}

function toggleInclude(idx, checked) {
  if (!currentPlan?.items?.[idx]) return;
  currentPlan.items[idx].include = !!checked;
  DOM.planBox.value = JSON.stringify(currentPlan, null, 2);
  updateSelCounter();
}

function editField(idx, key, val) {
  const item = currentPlan?.items?.[idx];
  if (!item) return;

  if (['season', 'episode', 'year'].includes(key)) {
    item[key] = val || null;
  } else {
    item[key] = val;
  }

  // ⚠️ CRITICAL: Avvisa se seleziona "overwrite"
  if (key === 'on_conflict' && val === 'overwrite') {
    Utils.showToast('⚠️ ATTENZIONE: File esistenti saranno CANCELLATI!');
  }

  if (['series_title', 'season', 'episode', 'episode_title', 'year'].includes(key)) {
    item.custom_filename = false;
    syncDestFromFields(item, true);
  }

  DOM.planBox.value = JSON.stringify(currentPlan, null, 2);
  
  // Usa debounce per evitare re-render ad ogni keystroke
  scheduleRenderTable(300);
}

function editFilename(idx, value) {
  const item = currentPlan?.items?.[idx];
  if (!item) return;
  item.dest = item.dest || {};
  item.dest.filename = value;
  item.dest.full_path = '';
  item.custom_filename = true;
  DOM.planBox.value = JSON.stringify(currentPlan, null, 2);
  
  // Debounce per evitare aggiornamenti troppo frequenti
  scheduleRenderTable(300);
}

function applySuggestion(idx, pos) {
  const item = currentPlan?.items?.[idx];
  const suggestion = item?.suggestions?.[pos];
  if (!item || !suggestion?.title) return;

  item.series_title = Utils.sanitizeName(suggestion.title);
  if (Utils.isMovie(item) && suggestion.year) item.year = parseInt(suggestion.year, 10);
  item.match_status = 'matched';
  item.match_score = suggestion.score || item.match_score;
  item.title_source = 'tmdb-suggestion';
  item.custom_filename = false;
  syncDestFromFields(item, true);
  DOM.planBox.value = JSON.stringify(currentPlan, null, 2);
  renderTable();
}

function finalPathFor(it) {
  if (it?.dest?.full_path) return it.dest.full_path;
  const d = it.dest || {};
  return [currentPlan.root_destination, d.series_dir, d.season_dir, d.filename]
    .filter(Boolean)
    .join('/');
}

function openReview() {
  if (!currentPlan) return alert('Nessun piano generato.');
  const sel = (currentPlan.items || []).filter(x => x.include);
  if (!sel.length) return alert('Seleziona almeno un elemento da applicare.');

  // ⚠️ CRITICAL: Avviso se ci sono file con overwrite
  const overwriteCount = sel.filter(x => x.on_conflict === 'overwrite').length;
  let html = `<div class="hint">Verranno applicati <b>${sel.length}</b> elementi.</div>`;
  
  if (overwriteCount > 0) {
    const ratio = Math.round((overwriteCount / sel.length) * 100);
    html += `<div style="background: var(--danger-bg); border-left: 4px solid var(--danger); padding: 12px; border-radius: 6px; margin-bottom: 16px; color: var(--danger);">
      <strong>⚠️ ATTENZIONE!</strong><br>
      ${overwriteCount}/${sel.length} file (${ratio}%) saranno SOVRASCRITTI se esistono già.<br>
      Questo cancellerà permanentemente i file di destinazione conflittuali!<br>
      <strong>Cambia in "Rinomina conflitto" se vuoi mantenere i file esistenti.</strong>
    </div>`;
  }
  
  html += '<table><thead><tr><th>#</th><th>Originale</th><th>Azione</th><th>Destinazione finale</th></tr></thead><tbody>';
  sel.forEach((it, i) => {
    const conflict = it.on_conflict || 'rename';
    const action = it.action || 'move';
    const conflictLabel = conflict === 'overwrite' ? '🔴 SOVRASCRIVI' : (conflict === 'skip' ? 'SALTA' : 'Rinomina');
    html += `<tr>
      <td>${i + 1}</td>
      <td class="mono">${Utils.escapeHtml(Utils.trimMid(it.src_path || '', 60))}</td>
      <td><span class="match-badge ${conflict === 'overwrite' ? 'match-err' : 'match-warn'}">${conflictLabel}</span></td>
      <td class="mono">${Utils.escapeHtml(finalPathFor(it))}</td>
    </tr>`;
  });
  html += '</tbody></table>';
  DOM.review.innerHTML = html;
  DOM.modal.style.display = 'flex';
}

function closeReview() {
  DOM.modal.style.display = 'none';
}

function applyReportToPlan(report) {
  if (!currentPlan || !report) return;
  const byId = new Map(currentPlan.items.map(it => [String(it.id || ''), it]));
  (report.results || []).forEach(r => {
    const it = byId.get(String(r.id || ''));
    if (!it) return;
    it.applied_status = r.status;
    if (r.to) {
      it.dest = it.dest || {};
      it.dest.full_path = r.to;
    }
    it.include = false;
  });
  DOM.planBox.value = JSON.stringify(currentPlan, null, 2);
}

async function quickClean() {
  if (!DOM.form.reportValidity()) return;

  const params = Utils.formToParams();
  const src = params.get('src') || '';
  const dst = params.get('dst') || src;
  const sameRoot = !params.get('dst');
  const msg = sameRoot
    ? `Pulizia rapida della stessa cartella:\n${src}\n\nVerranno spostati i video già presenti, rinominati i conflitti e rimosse cartelle vuote/senza video sicure.`
    : `Pulizia rapida:\nDa: ${src}\nA: ${dst}\n\nVerranno spostati i video, rinominati i conflitti e rimosse cartelle vuote/senza video sicure.`;
  if (!confirm(msg)) return;

  closeEventSource();
  Debounce.cancelAll();
  currentPlan = null;
  DOM.runState.textContent = 'RAPIDA...';
  DOM.summaryEl.textContent = 'Pulizia rapida in corso...';
  DOM.summaryGrid.style.display = 'none';
  DOM.resultsEl.textContent = '';
  DOM.tableWrap.innerHTML = '';
  DOM.logbox.textContent = '';
  setProgress(8);
  setActivity({ phase: 'Pulizia rapida', pct: 8 });
  phaseStartedAt = Date.now();
  markSignal();
  startActivityTimer();

  const buttons = Array.from(document.querySelectorAll('button'));
  buttons.forEach(b => b.disabled = true);

  try {
    const r = await fetch('/quick_clean', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
      body: params.toString()
    });
    const txt = await r.text();
    let data = {};
    try { data = JSON.parse(txt); } catch (err) {}

    if (!r.ok) {
      DOM.resultsEl.innerHTML = `<b>Errore</b> /quick_clean HTTP ${r.status}: ${Utils.escapeHtml(data.error || txt)}`;
      DOM.runState.textContent = 'ERRORE';
      Utils.showToast('Pulizia rapida fallita');
      return;
    }

    const s = data?.summary || {};
    setProgress(100);
    setActivity({ phase: 'Completato', pct: 100, current: s.total || 0, total: s.total || 0 });
    DOM.runState.textContent = 'COMPLETATO';
    DOM.summaryEl.innerHTML = `<b>Pulizia rapida completata</b> · root: <span class="mono">${Utils.escapeHtml(data.root_destination || dst)}</span>`;
    DOM.resultsEl.innerHTML = `<b>Risultato</b>: spostati=${s.moved || 0} - saltati=${s.skipped || 0} - errori=${s.errors || 0} - cartelle vuote=${s.removed_empty_dirs || 0} - cartelle senza video=${s.removed_nonvideo_dirs || 0} - totale=${s.total || 0}`;
    if (data.saved_report) {
      DOM.resultsEl.innerHTML += `<br><span class="mono">Report: ${Utils.escapeHtml(data.saved_report)}</span>`;
    }
    Utils.showToast(`Pulizia rapida completata: ${s.moved || 0} spostati`);
  } catch (err) {
    DOM.resultsEl.innerHTML = `Errore: ${Utils.escapeHtml(err.message || String(err))}`;
    DOM.runState.textContent = 'ERRORE';
    Utils.showToast('Pulizia rapida fallita');
  } finally {
    stopActivityTimer('Completato');
    buttons.forEach(b => b.disabled = false);
    checkAPIs();
  }
}

async function applySelected() {
  const btns = Array.from(document.querySelectorAll('.modal .actions button'));
  btns.forEach(b => b.disabled = true);

  const toSend = JSON.parse(JSON.stringify(currentPlan));
  toSend.items = (toSend.items || []).filter(x => x.include);
  if (!toSend.items.length) {
    Utils.showToast('Nessun elemento selezionato');
    btns.forEach(b => b.disabled = false);
    return;
  }

  DOM.runState.textContent = 'APPLICO...';
  try {
    const r = await fetch('/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(toSend)
    });
    const txt = await r.text();
    if (!r.ok) {
      DOM.resultsEl.innerHTML = `<b>Errore</b> /apply HTTP ${r.status}: ${Utils.escapeHtml(txt)}`;
      Utils.showToast('Errore durante applicazione');
      return;
    }

    let data = {};
    try { data = JSON.parse(txt); } catch (err) {}
    const s = data?.summary || {};
    DOM.resultsEl.innerHTML = `<b>Risultato</b>: spostati=${s.moved || 0} - saltati=${s.skipped || 0} - errori=${s.errors || 0} - cartelle vuote=${s.removed_empty_dirs || 0} - cartelle senza video=${s.removed_nonvideo_dirs || 0} - totale=${s.total || 0}`;
    applyReportToPlan(data);
    renderTable();
    Utils.showToast(`Spostati: ${s.moved || 0} - Pulite: ${(s.removed_empty_dirs || 0) + (s.removed_nonvideo_dirs || 0)}`);
  } catch (err) {
    DOM.resultsEl.innerHTML = `Errore: ${Utils.escapeHtml(err.message || String(err))}`;
    Utils.showToast('Errore durante applicazione');
  } finally {
    DOM.runState.textContent = 'COMPLETATO';
    closeReview();
    btns.forEach(b => b.disabled = false);
    checkAPIs();
  }
}

window.addEventListener('beforeunload', () => {
  closeEventSource();
  Debounce.cancelAll();
  stopActivityTimer();
  if (toastTimeout) clearTimeout(toastTimeout);
});

checkAPIs();
