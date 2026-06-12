/* ── Marker-PDF Web Converter — Frontend Logic ── */

// 預設 Prompt 文字（與 config_manager.py PROMPT_PRESETS 同步）
const PROMPT_PRESET_TEXTS = {
  general: (
    'Your goal is to reformat the blocks to be as correct as possible, ' +
    'without changing the underlying meaning of the text within the blocks. ' +
    'Mostly focus on reformatting the content. ' +
    'Ignore minor formatting issues like extra <i> tags.\n' +
    'IMPORTANT: If the page is primarily images, diagrams, photographs, or ' +
    'illustrations with minimal readable text, output "no_corrections" ' +
    'immediately. Do NOT generate placeholder headings (# Title, ## Subtitle), ' +
    'bullet lists (- Item 1, - Item 2, - Item A), bold placeholders ' +
    '(**Bold Text**, *Italic Text*), or any template content ' +
    'that is not clearly visible in the page image. ' +
    'Only reproduce text that is actually present in the image.'
  ),
  datasheet: (
    'Reformat and correct the extracted blocks from this hardware datasheet page.\n' +
    'Focus on:\n' +
    '- Preserve all register names, hex values, bit fields exactly as shown (e.g. 0x1A, STATUS_REG, bit[7:0]).\n' +
    '- Keep all numeric specifications (voltages, currents, frequencies, timing) unchanged.\n' +
    '- Correct table cell alignment errors but do not change cell content.\n' +
    '- If the page is primarily a diagram or photograph with minimal text, set correction_type to "no_corrections".\n' +
    'Do NOT add, invent, or summarize any content. Only correct formatting errors.'
  ),
  academic: (
    'Reformat and correct the extracted blocks from this academic paper or technical standard.\n' +
    'Focus on:\n' +
    '- Correct equation formatting if LaTeX is malformed.\n' +
    '- Fix section header levels (h1/h2/h3) based on document structure.\n' +
    '- Preserve all citations, reference numbers, and footnotes exactly as written.\n' +
    '- Do not alter technical terminology or abbreviations.\n' +
    '- If the page is primarily figures or diagrams, set correction_type to "no_corrections".\n' +
    'Do NOT paraphrase, summarize, or add content not present in the original.'
  ),
};

// 預設選擇時的建議說明（Phase 2 文件類型建議）
const PROMPT_PRESET_HINTS = {
  general:   '建議引擎：Marker。適合一般 PDF、混合內容文件。',
  datasheet: '建議引擎：Marker （啟用 LLMTableMergeProcessor）。適合含規格表的硬件文件。',
  academic:  '建議引擎：MinerU Hybrid（含公式論文）或 Marker Academic。',
  custom:    '手動編輯 Prompt。請勿在 Prompt 中指定 JSON 格式（marker 有固定 schema）。',
};

/** 切換 Prompt 預設：更新 textarea 唯讀狀態、顯示預覽文字和建議說明。 */
function applyPromptPreset(preset) {
  const ta = document.getElementById('cfgPageCorrectionPrompt');
  const badge = document.getElementById('presetPromptBadge');
  const hint = document.getElementById('presetHint');
  if (!ta) return;

  if (preset === 'custom') {
    ta.readOnly = false;
    ta.placeholder = '在此輸入自訂 Prompt（不可指定 JSON 格式）';
    ta.value = ta.dataset.customValue || '';
    if (badge) { badge.textContent = '自訂'; badge.className = 'badge bg-warning text-dark ms-1'; }
  } else {
    // 儲存自訂內容（切回自訂時恢復）
    if (!ta.readOnly) ta.dataset.customValue = ta.value;
    ta.readOnly = true;
    ta.value = PROMPT_PRESET_TEXTS[preset] || '';
    ta.placeholder = '';
    if (badge) { badge.textContent = '預設'; badge.className = 'badge bg-secondary ms-1'; }
  }
  if (hint) hint.textContent = PROMPT_PRESET_HINTS[preset] || '';
}

const API = {
  getConfig: () => fetch('/api/config').then(r => r.json()),
  saveConfig: (data) => fetch('/api/config', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(data)
  }).then(r => r.json()),
  browse: (path) => fetch('/api/files/browse', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({path})
  }).then(r => r.json()),
  upload: (file) => {
    const fd = new FormData(); fd.append('file', file);
    return fetch('/api/files/upload', {method:'POST', body: fd}).then(r => r.json());
  },
  convert: (files, engine, backend) => fetch('/api/convert', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({files, engine, backend})
  }).then(r => r.json()),
  taskStatus: (id) => fetch(`/api/convert/${id}/status`).then(r => r.json()),
  history: () => fetch('/api/history').then(r => r.json()),
  activeTasks: () => fetch('/api/tasks/active').then(r => r.json()),
  deleteHistory: (id) => fetch(`/api/history/${id}`, {method:'DELETE'}).then(r => r.json()),
};

let currentConfig = {};
let selectedFiles = [];
let activeTaskIds = [];   // task IDs in the current conversion batch
let eventSources = {};
let clientTimers = {};    // per-task client-side elapsed counters
let pollingTimers = {};   // per-task polling fallback timers (SSE onerror)

// ── Init ──
document.addEventListener('DOMContentLoaded', () => {
  loadConfig();
  loadHistory();
  loadActiveTasks();   // restore any pending/running tasks after page reload
  setupUploadZone();
  setInterval(loadHistory, 8000); // poll slower; live tasks use SSE
});

/** On page load, fetch active (pending/running) tasks from the server and restore UI tracking. */
async function loadActiveTasks() {
  try {
    const tasks = await API.activeTasks();
    if (!tasks || tasks.length === 0) return;
    const queueEl = document.getElementById('conversionQueue');
    tasks.forEach(t => {
      // Skip if we already have a queue entry for this task (submitted this session)
      if (document.getElementById(`queue-${t.task_id}`)) return;
      activeTaskIds.push(t.task_id);
      appendQueueItem(t);
      updateQueueItem(t.task_id, t);
      watchTask(t.task_id);
    });
    if (tasks.length > 0) {
      document.getElementById('btnConvert').disabled = true;
    }
  } catch (e) {
    // Non-critical — silently ignore if endpoint not available
  }
}

// ── Toast ──
function showToast(msg, type='info') {
  const container = document.getElementById('toastContainer');
  const colors = {info:'bg-primary',success:'bg-success',error:'bg-danger',warning:'bg-warning text-dark'};
  const el = document.createElement('div');
  el.className = `toast align-items-center text-white ${colors[type]||colors.info} border-0 show`;
  el.setAttribute('role','alert');
  el.innerHTML = `<div class="d-flex"><div class="toast-body">${msg}</div>
    <button type="button" class="btn-close btn-close-white me-2 m-auto" onclick="this.closest('.toast').remove()"></button></div>`;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

// ── Config ──
async function loadConfig() {
  currentConfig = await API.getConfig();
  populateConfigForm(currentConfig);
}

function populateConfigForm(cfg) {
  // General
  setVal('cfgOutputFormat', cfg.general?.output_format);
  setVal('cfgPageRange', cfg.general?.page_range);
  setChecked('cfgForceOcr', cfg.general?.force_ocr);
  setChecked('cfgDisableImageExtraction', cfg.general?.disable_image_extraction);
  setChecked('cfgPaginateOutput', cfg.general?.paginate_output);
  setChecked('cfgHtmlTablesInMarkdown', cfg.general?.html_tables_in_markdown);
  setChecked('cfgDebug', cfg.general?.debug);

  // Performance
  setVal('cfgTorchDevice', cfg.performance?.torch_device);
  setVal('cfgLayoutBatch', cfg.performance?.layout_batch_size);
  setVal('cfgDetectionBatch', cfg.performance?.detection_batch_size);
  setVal('cfgRecognitionBatch', cfg.performance?.recognition_batch_size);
  setVal('cfgTableRecBatch', cfg.performance?.table_recognition_batch_size);
  setVal('cfgHighresDpi', cfg.performance?.highres_image_dpi);
  setVal('cfgLowresDpi', cfg.performance?.lowres_image_dpi);
  setVal('cfgPdftextWorkers', cfg.performance?.pdftext_workers);

  // LLM
  setChecked('cfgLlmEnabled', cfg.llm?.enabled);
  setVal('cfgLlmProvider', cfg.llm?.provider);
  toggleLlmSections(cfg.llm?.provider);

  // Gemini
  setVal('cfgGeminiKey', cfg.llm?.google_gemini?.api_key);
  setVal('cfgGeminiModel', cfg.llm?.google_gemini?.model_name);
  setVal('cfgGeminiTimeout', cfg.llm?.google_gemini?.timeout);

  // OpenAI
  setVal('cfgOpenaiKey', cfg.llm?.openai?.api_key);
  setVal('cfgOpenaiModel', cfg.llm?.openai?.model);
  setVal('cfgOpenaiBaseUrl', cfg.llm?.openai?.base_url);

  // Claude
  setVal('cfgClaudeKey', cfg.llm?.claude?.api_key);
  setVal('cfgClaudeModel', cfg.llm?.claude?.model_name);
  setVal('cfgClaudeMaxTokens', cfg.llm?.claude?.max_tokens);

  // Ollama
  setVal('cfgOllamaUrl', cfg.llm?.ollama?.base_url);
  setVal('cfgOllamaTimeout', cfg.llm?.ollama?.timeout);
  setVal('cfgOllamaRetryWait', cfg.llm?.ollama?.retry_wait_time ?? 5);
  // num_ctx: populate selector
  const numCtxOpts = [2048, 4096, 8192, 16384, 32768];
  const savedNumCtx = cfg.llm?.ollama?.num_ctx ?? 4096;
  const ctxEl = document.getElementById('cfgOllamaNumCtx');
  if (ctxEl) {
    const match = numCtxOpts.find(v => v === savedNumCtx);
    ctxEl.value = match ? String(match) : '4096';
  }
  // max_image_px: populate selector
  const imgPxOpts = [640, 768, 1280, 1920, 2560];
  const savedImgPx = cfg.llm?.ollama?.max_image_px ?? 768;
  const imgPxEl = document.getElementById('cfgOllamaMaxImagePx');
  if (imgPxEl) {
    const match = imgPxOpts.find(v => v === savedImgPx);
    imgPxEl.value = match ? String(match) : '768';
  }
  // num_gpu: populate selector
  const numGpu = cfg.llm?.ollama?.num_gpu ?? -1;
  if (numGpu === -1) {
    setVal('cfgOllamaNumGpu', '-1');
  } else if (numGpu === 0) {
    setVal('cfgOllamaNumGpu', '0');
  } else {
    setVal('cfgOllamaNumGpu', '999');
    const customEl = document.getElementById('cfgOllamaNumGpuCustom');
    if (customEl) { customEl.value = numGpu; customEl.style.display = ''; }
  }
  // Model: fetch list then select saved model
  const savedModel = cfg.llm?.ollama?.model || '';
  if (cfg.llm?.provider === 'ollama' && savedModel) {
    fetchOllamaModels(savedModel);
  } else {
    _setOllamaModelValue(savedModel);
  }
  // 進階 LLM 處理器
  const proc = cfg.llm?.processors || {};
  setChecked('cfgLlmImgDesc', proc.llm_image_description);
  setChecked('cfgLlmTableMerge', proc.llm_table_merge);
  setChecked('cfgLlmPageCorrection', proc.llm_page_correction);
  setVal('cfgTableMaxRowsPerBatch', proc.table_max_rows_per_batch ?? 15);
  setVal('cfgTableMaxRows', proc.table_max_rows ?? 120);
  // Prompt 預設（必須最後設定，會覆寫 textarea）
  const preset = proc.prompt_preset ?? 'general';
  setVal('cfgPromptPreset', preset);
  const taPrompt = document.getElementById('cfgPageCorrectionPrompt');
  if (taPrompt) taPrompt.dataset.customValue = proc.page_correction_prompt ?? '';
  applyPromptPreset(preset);
}

function setVal(id, v) { const e = document.getElementById(id); if (e && v !== undefined && v !== null) e.value = v; }
function setChecked(id, v) { const e = document.getElementById(id); if (e) e.checked = !!v; }

function toggleLlmSections(provider) {
  document.querySelectorAll('.llm-provider-section').forEach(s => s.classList.remove('active'));
  const el = document.getElementById(`llm-${provider}`);
  if (el) el.classList.add('active');
}

document.addEventListener('change', (e) => {
  if (e.target.id === 'cfgLlmProvider') toggleLlmSections(e.target.value);
});

async function saveConfig() {
  const data = {
    general: {
      output_format: getVal('cfgOutputFormat'),
      page_range: getVal('cfgPageRange'),
      force_ocr: getChecked('cfgForceOcr'),
      disable_image_extraction: getChecked('cfgDisableImageExtraction'),
      paginate_output: getChecked('cfgPaginateOutput'),
      html_tables_in_markdown: getChecked('cfgHtmlTablesInMarkdown'),
      debug: getChecked('cfgDebug'),
    },
    performance: {
      torch_device: getVal('cfgTorchDevice'),
      layout_batch_size: intVal('cfgLayoutBatch'),
      detection_batch_size: intVal('cfgDetectionBatch'),
      recognition_batch_size: intVal('cfgRecognitionBatch'),
      table_recognition_batch_size: intVal('cfgTableRecBatch'),
      highres_image_dpi: intVal('cfgHighresDpi'),
      lowres_image_dpi: intVal('cfgLowresDpi'),
      pdftext_workers: intVal('cfgPdftextWorkers'),
    },
    llm: {
      enabled: getChecked('cfgLlmEnabled'),
      provider: getVal('cfgLlmProvider'),
      google_gemini: {
        api_key: getVal('cfgGeminiKey'),
        model_name: getVal('cfgGeminiModel'),
        timeout: intVal('cfgGeminiTimeout'),
      },
      openai: {
        api_key: getVal('cfgOpenaiKey'),
        model: getVal('cfgOpenaiModel'),
        base_url: getVal('cfgOpenaiBaseUrl'),
      },
      claude: {
        api_key: getVal('cfgClaudeKey'),
        model_name: getVal('cfgClaudeModel'),
        max_tokens: intVal('cfgClaudeMaxTokens'),
      },
      ollama: {
        base_url: getVal('cfgOllamaUrl'),
        model: getVal('cfgOllamaModel'),
        timeout: intVal('cfgOllamaTimeout'),
        retry_wait_time: intVal('cfgOllamaRetryWait') || 5,
        num_ctx: intVal('cfgOllamaNumCtx') || 4096,
        max_image_px: intVal('cfgOllamaMaxImagePx') || 768,
        num_gpu: (() => {
          const sel = getVal('cfgOllamaNumGpu');
          if (sel === '999') return intVal('cfgOllamaNumGpuCustom') || 1;
          return parseInt(sel, 10);
        })(),
      },
      processors: {
        llm_image_description: getChecked('cfgLlmImgDesc'),
        llm_table_merge: getChecked('cfgLlmTableMerge'),
        llm_page_correction: getChecked('cfgLlmPageCorrection'),
        prompt_preset: getVal('cfgPromptPreset'),
        page_correction_prompt: (() => {
          const p = getVal('cfgPromptPreset');
          const ta = document.getElementById('cfgPageCorrectionPrompt');
          return p === 'custom' ? (ta?.value || '') : (ta?.dataset.customValue || '');
        })(),
        table_max_rows_per_batch: intVal('cfgTableMaxRowsPerBatch') || 15,
        table_max_rows: intVal('cfgTableMaxRows') || 120,
      },
    },
  };

  // Don't overwrite masked keys
  if (data.llm.google_gemini.api_key.includes('***')) delete data.llm.google_gemini.api_key;
  if (data.llm.openai.api_key.includes('***')) delete data.llm.openai.api_key;
  if (data.llm.claude.api_key.includes('***')) delete data.llm.claude.api_key;

  await API.saveConfig(data);
  showToast('設定已儲存', 'success');
  if (data.llm?.enabled) {
    if (data.llm.provider === 'ollama') {
      showToast('⚠️ LLM 已啟用（Ollama 本地模式）：轉換速度取決於模型大小和 GPU 效能。', 'warning');
    } else {
      showToast('⚠️ LLM 已啟用：轉換會呼叫雲端 API，路徑最長可能需數十分鐘。建議使用 gemini-2.0-flash 並調高 max_concurrency。', 'warning');
    }
  }
  loadConfig();
}

async function resetConfig() {
  if (!confirm('確定要恢復所有設定為預設值嗎？此操作無法復原。')) return;
  const data = await fetch('/api/config/reset', {method: 'POST'}).then(r => r.json());
  populateConfigForm(data.config);
  showToast('設定已恢復為預設值', 'success');
}

function getVal(id) { return document.getElementById(id)?.value || ''; }
function getChecked(id) { return document.getElementById(id)?.checked || false; }
function intVal(id) { const v = parseInt(getVal(id)); return isNaN(v) ? null : v; }

// ── File Browser (Local) ──
async function browsePath(path) {
  if (!path) path = document.getElementById('browsePathInput')?.value;
  if (!path) { showToast('請輸入路徑', 'warning'); return; }

  const res = await API.browse(path);
  if (res.error) { showToast(res.error, 'error'); return; }

  document.getElementById('browsePathInput').value = res.current_path;
  const list = document.getElementById('fileList');
  list.innerHTML = '';

  // Parent directory
  if (res.parent_path && res.parent_path !== res.current_path) {
    const item = makeFileItem('📁', '..', res.parent_path, '', '', true);
    item.addEventListener('click', () => browsePath(res.parent_path));
    list.appendChild(item);
  }

  res.items.forEach(f => {
    if (f.type === 'directory') {
      const item = makeFileItem('📁', f.name, f.path, '', '', true);
      item.addEventListener('click', () => browsePath(f.path));
      list.appendChild(item);
    } else {
      const sizeStr = formatSize(f.size);
      const item = makeFileItem('📄', f.name, f.path, sizeStr, f.modified, false);
      list.appendChild(item);
    }
  });
}

function makeFileItem(icon, name, path, size, date, isDir) {
  const div = document.createElement('div');
  div.className = `file-item ${isDir ? 'directory' : ''}`;

  if (isDir) {
    div.innerHTML = `<span class="file-icon">${icon}</span><span class="file-name">${name}</span>`;
  } else {
    const checked = selectedFiles.includes(path) ? 'checked' : '';
    div.innerHTML = `<input type="checkbox" class="form-check-input me-2" data-path="${path}" ${checked}>
      <span class="file-icon">${icon}</span><span class="file-name">${name}</span>
      <span class="file-size">${size}</span><span class="file-date">${date}</span>`;
    div.querySelector('input').addEventListener('change', (e) => {
      if (e.target.checked) {
        if (!selectedFiles.includes(path)) selectedFiles.push(path);
      } else {
        selectedFiles = selectedFiles.filter(f => f !== path);
      }
      updateSelectedCount();
    });
  }
  return div;
}

function selectAllFiles() {
  document.querySelectorAll('#fileList input[type=checkbox]').forEach(cb => {
    cb.checked = true;
    const p = cb.dataset.path;
    if (!selectedFiles.includes(p)) selectedFiles.push(p);
  });
  updateSelectedCount();
}

function deselectAllFiles() {
  document.querySelectorAll('#fileList input[type=checkbox]').forEach(cb => {
    cb.checked = false;
  });
  selectedFiles = [];
  updateSelectedCount();
}

function updateSelectedCount() {
  const el = document.getElementById('selectedCount');
  if (el) el.textContent = `已選 ${selectedFiles.length} 個檔案`;
}

// ── Upload (Remote) ──
function setupUploadZone() {
  const zone = document.getElementById('uploadZone');
  if (!zone) return;

  zone.addEventListener('dragover', (e) => { e.preventDefault(); zone.classList.add('dragover'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('dragover'));
  zone.addEventListener('drop', (e) => {
    e.preventDefault();
    zone.classList.remove('dragover');
    if (e.dataTransfer.files.length) uploadFile(e.dataTransfer.files[0]);
  });
  zone.addEventListener('click', () => {
    const inp = document.createElement('input');
    inp.type = 'file';
    inp.accept = '.pdf,.png,.jpg,.jpeg,.gif,.bmp,.tiff,.webp,.pptx,.docx,.xlsx,.html,.epub';
    inp.addEventListener('change', () => { if (inp.files.length) uploadFile(inp.files[0]); });
    inp.click();
  });
}

async function uploadFile(file) {
  showToast(`上傳中: ${file.name}...`, 'info');
  const res = await API.upload(file);
  if (res.error) { showToast(res.error, 'error'); return; }
  showToast(`上傳完成: ${res.name}`, 'success');

  if (IS_LOCAL) {
    // Local mode: populate selectedFiles for manual Convert button
    selectedFiles = [res.path];
    document.getElementById('uploadFileName').textContent = res.name;
    document.getElementById('uploadFileInfo').style.display = 'block';
  } else {
    // Remote mode: same as local — wait for user to click 開始轉換
    selectedFiles = [res.path];
    document.getElementById('uploadFileName').textContent = res.name;
    document.getElementById('uploadFileInfo').style.display = 'block';
    showToast(`${res.name} 上傳完成，請按「開始轉換」`, 'success');
  }
}

// ── Add LLM concurrency field to saveConfig ──
function getLlmConcurrency() {
  return intVal('cfgLlmMaxConcurrency') || 5;
}

// ── Engine Selection Helpers ──
function getSelectedEngine() {
  const el = document.querySelector('input[name="engineSelect"]:checked');
  return el ? el.value : 'marker';
}

function getSelectedBackend() {
  const el = document.getElementById('mineruBackend');
  return el ? el.value : 'pipeline';
}

// Toggle MinerU options panel and Marker LLM settings visibility
document.addEventListener('change', (e) => {
  if (e.target.name === 'engineSelect') {
    const isMinerU = e.target.value === 'mineru';
    const mineruOpts = document.getElementById('mineruOptions');
    if (mineruOpts) mineruOpts.classList.toggle('d-none', !isMinerU);
  }
});

// ── Convert ──
async function startConvert() {
  if (selectedFiles.length === 0) { showToast('請先選擇檔案', 'warning'); return; }

  const pageRange = (getVal('cfgPageRange') || '').trim();
  if (pageRange) {
    const ok = confirm(
      `目前已設定 Page Range: ${pageRange}\n` +
      '本次只會轉換該頁碼範圍，可能看起來像「中途自動停止」。\n\n' +
      '若要轉換整份 PDF，請先清空 Page Range 並儲存設定。\n' +
      '確定仍要繼續嗎？'
    );
    if (!ok) return;
  }

  const btn = document.getElementById('btnConvert');
  btn.disabled = true;

  const engine = getSelectedEngine();
  const backend = getSelectedBackend();
  const res = await API.convert(selectedFiles, engine, backend);
  if (res.error) { showToast(res.error, 'error'); btn.disabled = false; return; }

  activeTaskIds = [];
  const queueEl = document.getElementById('conversionQueue');
  queueEl.innerHTML = '';

  res.tasks.forEach(t => {
    const displayName = t.file_name || t.file || '未知檔案';
    if (t.error && t.status !== 'pending' && t.status !== 'running') {
      showToast(`轉換失敗: ${displayName} — ${t.error.split('\n')[0]}`, 'error');
      return;
    }
    activeTaskIds.push(t.task_id);
    appendQueueItem(t);
    watchTask(t.task_id);
  });

  showToast(`已加入 ${activeTaskIds.length} 個轉換任務`, 'info');
}

function appendQueueItem(t) {
  const queueEl = document.getElementById('conversionQueue');
  const div = document.createElement('div');
  div.className = 'queue-item flex-column align-items-start';
  div.id = `queue-${t.task_id}`;
  div.innerHTML = `
    <div class="d-flex align-items-center w-100">
      <span class="queue-status ${t.status}"></span>
      <span class="queue-name" title="${t.file_name}">${t.file_name}</span>
      <span class="queue-elapsed ms-2" style="font-size:0.78rem;color:#888;white-space:nowrap"></span>
      <span class="queue-progress ms-2" style="font-size:0.8rem;color:#999;white-space:nowrap">等待中</span>
      <button class="btn btn-sm btn-outline-danger ms-auto queue-cancel-btn py-0 px-1"
        style="font-size:0.72rem" onclick="cancelTask('${t.task_id}')">&#x2715; 取消</button>
    </div>
    <div class="queue-item-bar-wrap w-100" style="display:none">
      <div class="progress mt-1" style="height:6px">
        <div class="queue-item-bar progress-bar progress-bar-striped progress-bar-animated"
             role="progressbar" style="width:0%"></div>
      </div>
      <div class="queue-stage mt-1" style="font-size:0.75rem;color:#6c757d"></div>
    </div>
    <div class="queue-log-wrap w-100" style="display:none">
      <pre class="queue-log mb-0"></pre>
    </div>`;
  queueEl.appendChild(div);
  updateOllamaTestBtn();
}

// ── Client-side per-task elapsed timer ──
function startClientTimer(taskId, startedAt) {
  stopClientTimer(taskId);
  const base = startedAt ? Math.round((Date.now() - new Date(startedAt).getTime()) / 1000) : 0;
  const startMs = Date.now() - base * 1000;
  clientTimers[taskId] = setInterval(() => {
    const el = document.getElementById(`queue-${taskId}`);
    if (!el) { stopClientTimer(taskId); return; }
    const elapsedEl = el.querySelector('.queue-elapsed');
    if (elapsedEl) {
      const secs = Math.round((Date.now() - startMs) / 1000);
      elapsedEl.textContent = formatElapsed(secs);
    }
  }, 1000);
}

function stopClientTimer(taskId) {
  if (clientTimers[taskId]) {
    clearInterval(clientTimers[taskId]);
    delete clientTimers[taskId];
  }
}

/**
 * 追蹤任務進度。
 * Pending 任務：以 2s 輪詢為主，不持有 SSE 連線，避免瀏覽器 HTTP/1.1 每 origin
 * 最多 6 條連線的限制（可排隊至 10 個）。
 * Running 任務：自動切換為 SSE 即時串流，取得精確進度。
 */
function watchTask(taskId) {
  startPollingFallback(taskId, true);
}

/**
 * 輪詢任務狀態，每 2s 查詢一次。
 * @param {string} taskId
 * @param {boolean} switchToSse - 當任務變為 running 時自動切換到 SSE（預設 false）
 */
function startPollingFallback(taskId, switchToSse = false) {
  if (pollingTimers[taskId]) return; // already polling
  pollingTimers[taskId] = setInterval(async () => {
    try {
      const data = await API.taskStatus(taskId);
      updateQueueItem(taskId, data);
      updateMainProgress(data);
      if (data.status === 'running') {
        if (!clientTimers[taskId]) startClientTimer(taskId, data.started_at);
        if (switchToSse) {
          clearInterval(pollingTimers[taskId]);
          delete pollingTimers[taskId];
          _openSseForTask(taskId);
          return;
        }
      }
      if (['completed', 'failed', 'cancelled'].includes(data.status)) {
        clearInterval(pollingTimers[taskId]);
        delete pollingTimers[taskId];
        stopClientTimer(taskId);
        onTaskDone(taskId, data);
      }
    } catch (e) { /* ignore transient errors */ }
  }, 2000);
}

/** 為正在執行中的任務開啟 SSE 即時串流；失敗則降回純輪詢。 */
function _openSseForTask(taskId) {
  if (eventSources[taskId]) return;
  const es = new EventSource(`/api/convert/${taskId}/progress`);
  eventSources[taskId] = es;

  es.onmessage = (event) => {
    const data = JSON.parse(event.data);
    updateQueueItem(taskId, data);
    updateMainProgress(data);
    if (data.status === 'running' && !clientTimers[taskId]) {
      startClientTimer(taskId, data.started_at);
    }
    if (['completed', 'failed', 'cancelled'].includes(data.status)) {
      es.close();
      delete eventSources[taskId];
      stopClientTimer(taskId);
      onTaskDone(taskId, data);
    }
  };

  es.onerror = () => {
    es.close();
    delete eventSources[taskId];
    stopClientTimer(taskId);
    // SSE 失敗 — 降回純輪詢（不再嘗試 SSE）
    startPollingFallback(taskId, false);
  };
}

/** 根據是否有進行中任務，啟用/停用 Ollama 測試連線按鈕。*/
function updateOllamaTestBtn() {
  const btn = document.getElementById('btnOllamaTest');
  if (!btn) return;
  const busy = activeTaskIds.length > 0;
  btn.disabled = busy;
  btn.title = busy ? '轉換進行中，請完成後再測試連線' : '';
}

function _classifyError(errorMsg) {
  if (!errorMsg) return '轉換失敗（未知原因）';
  const msg = errorMsg.toLowerCase();
  if (msg.includes('pdfiumerror') || msg.includes('data format error') || msg.includes('failed to load document'))
    return '⚠️ PDF 檔案損壞或格式不支援，請確認文件是否完整';
  if (msg.includes('out of memory') || msg.includes('outofmemoryerror'))
    return '⚠️ GPU 記憶體不足，請降低批次大小後重試';
  if (msg.includes('未找到有效的輸出'))
    return '⚠️ 轉換結果遺失，請重新提交轉換';
  if ((msg.includes('cuda-capable device') && msg.includes('busy or unavailable')) ||
      msg.includes('cudaerrordevicesunavailable') || msg.includes('error code 46'))
    return '⚠️ GPU 暫時不可用（已等待 15 秒自動重試仍失敗），請稍候 30 秒後再重新提交';
  if (msg.includes('engine core initialization failed') || msg.includes('failed core proc'))
    return '⚠️ MinerU VLM 引擎初始化失敗，建議改用 Pipeline 後端或切換至 Marker 引擎';
  return '⚠️ 轉換失敗，請查看詳細記錄';
}

function updateQueueItem(taskId, data) {
  const el = document.getElementById(`queue-${taskId}`);
  if (!el) return;

  el.querySelector('.queue-status').className = `queue-status ${data.status}`;

  const pct = Math.round((data.progress || 0) * 100);
  const pctText = data.status === 'running'
    ? `${pct}%`
    : data.status === 'completed' ? '✅'
    : data.status === 'failed'    ? '❌'
    : data.status === 'cancelled' ? '⏹️'
    : (data.queue_position ? `排隊第 ${data.queue_position} 位` : '等待中');
  el.querySelector('.queue-progress').textContent = pctText;

  // Per-item mini progress bar
  const barWrap = el.querySelector('.queue-item-bar-wrap');
  const bar = el.querySelector('.queue-item-bar');
  const stageEl = el.querySelector('.queue-stage');
  if (barWrap && bar) {
    if (data.status === 'running') {
      barWrap.style.display = '';
      bar.style.width = pct + '%';
      if (pct > 0) bar.classList.remove('progress-bar-animated');
      else bar.classList.add('progress-bar-animated');
      // Stage + detail + speed
      let stageText = data.stage || '';
      // VLM init special indicator
      if (data.engine === 'mineru' && data.stage && data.stage.includes('VLM 初始化')) {
        stageText = `<span class="text-warning">${data.stage}</span>`;
        if (stageEl) { stageEl.innerHTML = stageText; return; }
      }
      if (data.detail) stageText += ` 第 ${data.detail} 頁`;
      if (data.speed) stageText += ` @ ${data.speed}`;
      if (stageEl) stageEl.textContent = stageText;
    } else if (data.status === 'completed') {
      barWrap.style.display = '';
      bar.style.width = '100%';
      bar.className = 'queue-item-bar progress-bar bg-success';
      if (stageEl) {
        if (data.quality_warnings && data.quality_warnings.length > 0) {
          stageEl.textContent = '⚠️ 轉換完成，但偵測到品質問題';
          stageEl.className = 'queue-stage quality-warning';
        } else {
          stageEl.textContent = '轉換完成';
          stageEl.className = 'queue-stage';
        }
      }
    } else {
      barWrap.style.display = 'none';
    }
  }

  // Log tail display (show when running to help diagnose large files)
  const logWrap = el.querySelector('.queue-log-wrap');
  const logEl = el.querySelector('.queue-log');
  if (logWrap && logEl && data.log_tail && data.log_tail.length > 0) {
    if (data.status === 'running') {
      logWrap.style.display = '';
      logEl.textContent = data.log_tail.join('\n');
    } else {
      logWrap.style.display = 'none';
    }
  }

  // Hide cancel button when no longer cancellable
  const cancelBtn = el.querySelector('.queue-cancel-btn');
  if (cancelBtn) {
    const cancellable = ['pending', 'running'].includes(data.status);
    cancelBtn.style.display = cancellable ? '' : 'none';
  }

  if (data.status === 'failed' && data.error) {
    el.querySelector('.queue-name').title = data.error;
    if (barWrap && stageEl) {
      barWrap.style.display = '';
      stageEl.textContent = _classifyError(data.error);
      stageEl.style.color = '#dc3545';
    }
  }
}

function updateMainProgress(data) {
  if (!['running', 'completed', 'pending'].includes(data.status)) return;
  const bar = document.getElementById('progressBarFill');
  const stageEl = document.getElementById('progressStage');
  if (bar) {
    const pct = Math.round((data.progress || 0) * 100);
    if (data.status === 'completed') {
      bar.style.width = '100%';
      bar.textContent = '100%';
      bar.className = 'progress-bar bg-success';
    } else {
      bar.style.width = (pct || 5) + '%'; // show at least 5% to indicate running
      bar.textContent = pct > 0 ? pct + '%' : '';
      bar.className = pct > 0
        ? 'progress-bar progress-bar-striped'
        : 'progress-bar progress-bar-striped progress-bar-animated';
    }
  }
  if (stageEl) {
    let parts = [];
    if (data.stage) parts.push(data.stage);
    if (data.pages_total > 0) parts.push(`第 ${data.pages_done}/${data.pages_total} 頁`);
    else if (data.detail) parts.push(data.detail);
    if (data.speed) parts.push(`@ ${data.speed}`);
    stageEl.textContent = parts.join('  ');
  }
}

function onTaskDone(taskId, data) {
  if (data.status === 'completed') {
    if (data.quality_warnings && data.quality_warnings.length > 0) {
      showToast(`⚠️ 轉換完成（含品質警告）: ${data.file_name}`, 'warning');
    } else {
      showToast(`轉換完成: ${data.file_name} (耗時 ${formatElapsed(data.elapsed)})`, 'success');
    }
  } else if (data.status === 'cancelled') {
    showToast(`已取消: ${data.file_name}`, 'warning');
  } else {
    const friendlyMsg = _classifyError(data.error || '');
    showToast(`轉換失敗: ${data.file_name} — ${friendlyMsg}`, 'error');
    console.error(`[Conversion Error] ${data.file_name}:\n`, data.error);
  }

  activeTaskIds = activeTaskIds.filter(id => id !== taskId);
  updateOllamaTestBtn();

  // Check if all tasks in current batch are done
  const allDone = activeTaskIds.length === 0 || activeTaskIds.every(id => {
    const el = document.getElementById(`queue-${id}`);
    const status = el?.querySelector('.queue-status');
    return status && ['completed', 'failed', 'cancelled'].some(s => status.classList.contains(s));
  });

  if (allDone) {
    document.getElementById('btnConvert').disabled = false;
    const bar = document.getElementById('progressBarFill');
    if (bar) { bar.style.width = '100%'; bar.textContent = '全部完成'; }

    // Clear queue after a short delay so the user can briefly see the finished task.
    setTimeout(() => {
      document.getElementById('conversionQueue').innerHTML = '';
      const stage = document.getElementById('progressStage');
      if (stage) stage.textContent = '';
      loadHistory();
    }, 3000);
  } else {
    // Partial done — reload history to stay in sync immediately
    loadHistory();
  }

  // Auto-download for remote: use hidden anchor to avoid page navigation
  if (data.status === 'completed' && !IS_LOCAL) {
    const a = document.createElement('a');
    a.href = `/api/convert/${taskId}/download`;
    a.download = '';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }
}

// ── Cancel Task ──
async function cancelTask(taskId) {
  const res = await fetch(`/api/convert/${taskId}`, {method: 'DELETE'}).then(r => r.json());
  if (res.error) showToast(res.error, 'error');
  else showToast('取消請求已發送', 'warning');
}

// ── History ──
async function loadHistory() {
  const items = await API.history();
  const el = document.getElementById('historyList');
  if (!el) return;

  if (items.length === 0) {
    el.innerHTML = '<div class="p-3 text-muted text-center">暫無記錄</div>';
    return;
  }

  el.innerHTML = '';
  items.slice().reverse().forEach(t => {
    const statusIcon = t.status === 'completed' ? '✅' : '❌';
    const dur = t.duration ? `${t.duration}s` : '';
    const engineBadge = t.engine === 'mineru'
      ? `<span class="badge bg-success ms-1" style="font-size:.7em">MinerU</span>`
      : '';
    const errSummary = (t.status === 'failed' && t.error)
      ? `<span class="history-error-hint" title="${t.error.replace(/"/g, "'")}">${_classifyError(t.error)}</span>`
      : '';
    const warnSummary = (t.status === 'completed' && t.quality_warnings && t.quality_warnings.length > 0)
      ? `<span class="history-quality-warn" title="${t.quality_warnings[0].replace(/"/g, "'")}">⚠️ 品質警告</span>`
      : '';
    const div = document.createElement('div');
    div.className = 'history-item';
    div.innerHTML = `<span class="history-status">${statusIcon}</span>
      <span class="history-name" title="${t.file_name}">${t.file_name}${engineBadge}</span>${errSummary}${warnSummary}
      <span class="history-duration">${dur}</span>
      <div class="history-actions">
        ${t.status === 'completed' ? `<a href="/api/convert/${t.task_id}/download" class="btn btn-sm btn-outline-primary me-1">下載</a>` : ''}
        <button class="btn btn-sm btn-outline-danger" onclick="deleteHistory('${t.task_id}')">刪除</button>
      </div>`;
    el.appendChild(div);
  });
}

async function deleteHistory(taskId) {
  await API.deleteHistory(taskId);
  showToast('已刪除', 'success');
  loadHistory();
}

// ── Helpers ──
function formatSize(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1048576) return (bytes/1024).toFixed(1) + ' KB';
  return (bytes/1048576).toFixed(1) + ' MB';
}

function formatElapsed(seconds) {
  if (seconds == null) return '';
  const s = Math.round(seconds);
  if (s < 60) return `${s}秒`;
  if (s < 3600) return `${Math.floor(s/60)}分${s%60}秒`;
  return `${Math.floor(s/3600)}時${Math.floor((s%3600)/60)}分${s%60}秒`;
}

// ── Ollama Helpers ──

/** Set model dropdown value, adding an option if needed */
function _setOllamaModelValue(modelName) {
  const sel = document.getElementById('cfgOllamaModel');
  if (!sel || !modelName) return;
  // Check if option exists
  const exists = Array.from(sel.options).some(o => o.value === modelName);
  if (!exists) {
    const opt = document.createElement('option');
    opt.value = modelName;
    opt.textContent = modelName;
    sel.appendChild(opt);
  }
  sel.value = modelName;
}

/** Fetch available Ollama models and populate the dropdown */
async function fetchOllamaModels(selectModel) {
  const sel = document.getElementById('cfgOllamaModel');
  if (!sel) return;
  const currentVal = selectModel || sel.value;

  try {
    const resp = await fetch('/api/ollama/models');
    const data = await resp.json();
    sel.innerHTML = '';

    if (data.models && data.models.length > 0) {
      data.models.forEach(m => {
        const opt = document.createElement('option');
        opt.value = m.name;
        const sizeMB = m.size ? (m.size / 1e9).toFixed(1) + 'GB' : '';
        opt.textContent = `${m.name} ${sizeMB ? '(' + sizeMB + ')' : ''}`;
        sel.appendChild(opt);
      });
      // Restore selection
      if (currentVal) {
        const exists = Array.from(sel.options).some(o => o.value === currentVal);
        if (exists) sel.value = currentVal;
      }
      showToast(`已取得 ${data.models.length} 個模型`, 'success');
    } else {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = data.error || '未找到模型';
      sel.appendChild(opt);
      showToast(data.error || '未找到任何 Ollama 模型', 'warning');
    }
  } catch (e) {
    showToast('取得模型列表失敗: ' + e.message, 'danger');
  }
}

/** Test Ollama connection */
async function testOllamaConnection() {
  // 轉換進行中禁止測試，避免 Ollama VRAM 競爭造成轉換失敗
  if (activeTaskIds.length > 0) {
    showToast('轉換進行中，無法測試 Ollama 連線，請等候所有任務完成後再試', 'warning');
    return;
  }

  const resultEl = document.getElementById('ollamaTestResult');
  if (resultEl) resultEl.innerHTML = '<span class="text-muted">測試中...</span>';

  const sel = document.getElementById('cfgOllamaModel');
  const selectedModel = sel ? sel.value : '';

  try {
    const resp = await fetch('/api/ollama/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: selectedModel }),
    });
    const data = await resp.json();
    if (data.connected) {
      const modelStatus = data.model_found
        ? `<span class="text-success">✓ 模型 ${data.current_model} 可用</span>`
        : `<span class="text-warning">⚠ 模型 ${data.current_model} 未安裝</span>`;
      if (resultEl) resultEl.innerHTML = `<span class="text-success">✓ 已連線</span> · ${modelStatus}`;
      showToast('Ollama 連線成功', 'success');
    } else {
      if (resultEl) resultEl.innerHTML = `<span class="text-danger">✗ ${data.error}</span>`;
      showToast(data.error || '連線失敗', 'danger');
    }
  } catch (e) {
    if (resultEl) resultEl.innerHTML = `<span class="text-danger">✗ 連線失敗</span>`;
    showToast('連線測試失敗: ' + e.message, 'danger');
  }
}

// num_gpu custom field toggle
document.addEventListener('change', (e) => {
  if (e.target.id === 'cfgOllamaNumGpu') {
    const customEl = document.getElementById('cfgOllamaNumGpuCustom');
    if (customEl) customEl.style.display = e.target.value === '999' ? '' : 'none';
  }
});

// Restore engine selection from config on page load
function _restoreEngineSelection() {
  // Fetch default engine from API to sync UI with server config
  fetch('/api/mineru/status').then(r => r.json()).then(data => {
    if (!data || !data.enabled) return;
    const def = data.default_engine || 'marker';
    const radio = document.getElementById(def === 'mineru' ? 'engineMineru' : 'engineMarker');
    if (radio) {
      radio.checked = true;
      radio.dispatchEvent(new Event('change', {bubbles: true}));
    }
    const defBackend = data.default_backend || 'pipeline';
    const backendSel = document.getElementById('mineruBackend');
    if (backendSel) backendSel.value = defBackend;
  }).catch(() => {});
}

// Init: restore engine selection after page load
document.addEventListener('DOMContentLoaded', _restoreEngineSelection);
