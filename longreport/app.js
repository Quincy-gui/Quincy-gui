'use strict'

const $ = selector => document.querySelector(selector)
const esc = text => String(text ?? '').replace(/[&<>"']/g, ch =>
  ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' })[ch])
const enc = encodeURIComponent
const path = () => '/api/jobs/' + enc(job.id)
const part = id => path() + '/chapters/' + enc(id)
const asset = id => path() + '/assets/' + enc(id)
const stateNames = { pending:'待生成', draft:'待审批', approved:'已批准' }
const modes = { fixed:'沿用', missing:'缺项', auto:'建议', conflict:'冲突', edit:'人工修订', blank:'申请留空' }
const badge = (key, label) => `<span class="tag ${key}">${label}</span>`
const unresolved = block => ['missing','conflict'].includes(block.mode)
const warnings = list => list.length ? `<details class="warning">
  <summary>${list.length} 条核对提示</summary>
  <ul>${list.map(line => `<li>${esc(line)}</li>`).join('')}</ul></details>` : ''
const dialog = $('#dialog')
const PAGE = 24
let features, job, chapter, page, filter, busy = false, pause = false, unsaved = false

async function request(url, data, download = false) {
  const file = data instanceof File
  const options = data === undefined ? {} : {
    method:'POST',
    headers:{'Content-Type': file ? 'application/octet-stream' : 'application/json'},
    body: file ? data : JSON.stringify(data)
  }
  const response = await fetch(url, options)
  if (!response.ok) {
    const result = await response.json().catch(() => ({}))
    throw Error(result.error || '请求失败，请检查本机服务后重试。')
  }
  return download ? response.blob() : response.json()
}

function report(error) {
  const box = dialog.open ? $('.error') : $('#notice')
  box.textContent = error.message
  box.hidden = false
}

function progress(text) {
  $('#progress span').textContent = text
  $('#progress').hidden = !text
}

// Changing chapter or project while an upload or write is pending risks showing stale results.
async function run(action, text = '') {
  if (busy) return
  busy = $('#app').inert = dialog.inert = true
  $('#notice').hidden = $('.error').hidden = true
  progress(text)
  try {
    await action()
  } catch (error) {
    report(error)
  } finally {
    busy = $('#app').inert = dialog.inert = false
    progress('')
    $('#pause').hidden = true
  }
}

function modal(title, body, label, action) {
  $('#dialogTitle').textContent = title
  $('#content').innerHTML = body
  $('#content').scrollTop = 0
  $('#actions').innerHTML = `<button id="cancel">取消</button><button class="primary" id="accept">${label}</button>`
  $('#cancel').onclick = closeDialog
  $('#accept').onclick = () => run(action)
  dialog.oninput = null
  $('.error').hidden = false
  $('.error').textContent = ''
  unsaved = false
  dialog.showModal()
}

function closeDialog() {
  if (busy || (unsaved && !confirm('放弃这次未保存的修改？'))) return
  dialog.close()
}
dialog.oncancel = event => { event.preventDefault(); closeDialog() }
dialog.onclose = () => {
  unsaved = false
  if ($('#layoutResult')) $('#content').replaceChildren()
}
$('#close').onclick = closeDialog
$('#notice').onclick = () => { $('#notice').hidden = true }
window.onbeforeunload = event => {
  if (unsaved || busy) {
    event.preventDefault()
    event.returnValue = ''
  }
}

async function home() {
  const data = await request('/api/jobs')
  features = data.features
  $('#config').disabled = false
  $('#switch').hidden = $('#work').hidden = true
  $('#home').hidden = false
  $('#projects').innerHTML = data.jobs.map(item => `<button data-job="${esc(item.id)}">
    <b>${esc(item.name)}</b><small>${esc(item.lab)}　已生成 ${item.generated}/${item.total} 章　已批准 ${item.reviewed}</small>
    </button>`).join('') || '<p>导入参考报告后，可以在这里继续上次的工作。</p>'
}

async function openJob(id) {
  const item = await request('/api/jobs/' + enc(id))
  $('#find').value = ''
  $('#status').value = 'all'
  const last = Number(localStorage.getItem('lastChapter.' + id))
  const active = item.chapters.find(c => c.id === last) || item.chapters.find(c => c.state !== 'approved') || item.chapters[0]
  job = item
  await selectChapter(active.id)
  $('#switch').hidden = $('#work').hidden = false
  $('#home').hidden = true
}

async function upload(files) {
  let completed = 0
  for (const file of files) {
    progress(`正在读取 ${completed + 1} / ${files.length}　${file.name}`)
    try {
      job = await request(path() + '/sources?file=' + enc(file.name), file)
      completed++
    } catch (error) {
      throw Error(`已添加 ${completed} 份资料。${file.name} 导入失败，后续文件未上传。${error.message}`)
    }
  }
}

$('#switch').onclick = () => run(home)
$('#config').onclick = () => {
  const entries = [
    ['llm', '模型辅助', '经确认后，将本章少量候选原文发送到模型网关。'],
    ['embedding', '向量检索', '在本机按语义查找文字来源。'],
    ['reranker', '候选重排', '在本机按相关性调整检索结果顺序。'],
    ['ocr', '图片识字', '在本机识别所选图片，人工核对后填入文字。']
  ]
  modal('配置状态', `
    <small>显示服务启动时读取的开关。尚未检测模型或接口是否可用。</small>
    ${entries.map(([key, title, detail]) => `<div class="line feature">
      <div><b>${title}</b><small>${detail}</small></div>
      <span class="tag push ${features[key] ? 'approved' : 'fixed'}">${features[key] ? '已启用' : '未启用'}</span>
    </div>`).join('')}
    <p>首次配置时，在项目根目录将 <code>config.example.json</code> 复制为 <code>config.local.json</code>。修改本地配置后请重启服务，再刷新页面。</p>
    <small>请勿将本地配置或密钥提交到代码仓库。</small>`, '关闭', () => dialog.close())
  $('#cancel').hidden = true
}
$('#layout').onclick = () => {
  modal('版式核对', `
    <p>请在同一台电脑、同一 Word 环境中，将参考报告和本次生成的报告分别另存为 PDF。</p>
    <label>参考报告 PDF<input id="refPdf" type="file" accept=".pdf"></label>
    <label>生成报告 PDF<input id="outputPdf" type="file" accept=".pdf"></label>
    <p>每份 PDF 不超过 128 MB。两份文件仅在本机内存中核对，不写入项目库。</p>
    <div id="layoutResult" role="status"></div>`, '开始核对', async () => {
    const ref = $('#refPdf').files[0]
    const out = $('#outputPdf').files[0]
    if (!ref || !out) throw Error('请选择参考报告和生成报告的 PDF。')
    if ([ref, out].some(file => !file.size || file.size > 128 * 1024 * 1024 || !/\.pdf$/i.test(file.name))) {
      throw Error('请分别选择不超过 128 MB 的非空 PDF 文件。')
    }
    const result = $('#layoutResult')
    $('#accept').textContent = '逐页核对中…'
    result.textContent = ''
    try {
      const data = await request('/api/layout?split=' + ref.size, new File([ref, out], 'layout.bin'))
      const pages = data.manualPages
      result.innerHTML = `<h3>参考 ${esc(data.referencePages)} 页　输出 ${esc(data.generatedPages)} 页</h3>
        <p>按页核对尺寸与方向、字体与字号、文字行和图片位置。${esc(data.scope)}</p>
        <strong id="manualPages" class="scroll ${pages.length ? 'warning' : ''}">
          ${pages.length ? `需复核 ${pages.length} 页，页号为 ${esc(pages.join('、'))}` : '在检查范围和容差内，未发现需复核的页面。'}
        </strong>
        <div id="differences" class="scroll">${data.differences.map(row => `<div>
          <b>第 ${esc(row.page)} 页</b><span>${esc(row.reasons.join('、'))}</span></div>`).join('')}</div>
        <small>结果不能证明逐像素一致，仍需在 Word 中复核。</small>`
      result.scrollIntoView({block:'nearest'})
    } finally {
      $('#accept').textContent = '开始核对'
    }
  })
  $('#cancel').textContent = '关闭'
  $('#refPdf').onchange = $('#outputPdf').onchange = () => {
    $('#layoutResult').textContent = ''
    $('.error').hidden = true
  }
}
$('#projects').onclick = event => {
  const row = event.target.closest('[data-job]')
  if (row) run(() => openJob(row.dataset.job), '正在恢复章节…')
}
$('#create').onsubmit = event => {
  event.preventDefault()
  run(async () => {
    const file = $('#template').files[0]
    const query = new URLSearchParams({name:$('#name').value.trim(), lab:$('#lab').value, file:file.name})
    job = await request('/api/jobs?' + query, file)
    try {
      await upload($('#sources').files)
    } finally {
      $('#create').reset()
      await openJob(job.id)
    }
  }, '正在读取参考 Word…')
}
$('#files').onclick = () => {
  modal('报告与项目资料', `
    <p>参考报告　<b>${esc(job.template)}</b></p>
    ${warnings(job.warnings)}
    <h3>已添加 ${job.sources.length} 份项目资料</h3>
    ${job.sources.map(file => `<div class="file"><b>${esc(file.name)}</b>
      <small>提取 ${file.count} 项　其中图片 ${file.images} 项</small></div>`).join('')}
    <label>补充资料
      <input id="more" type="file" accept=".docx,.xlsx,.pptx,.pdf" multiple>
    </label>
    <p>可多选 .docx、.xlsx、.pptx 和 .pdf。请确认文件均属于本项目。</p>
    ${job.generated ? '<p class="warning">补充资料后，已审批的章节需要重新生成和复核。人工选择会保留。</p>' : ''}`,
    '添加资料', async () => {
      const files = $('#more').files
      if (!files.length) throw Error('请先选择要添加的资料。')
      dialog.close()
      try { await upload(files) }
      finally { await refresh() }
    })
}

function header() {
  $('#title').textContent = job.name
  $('#tag').textContent = job.lab
  $('#files').textContent = `项目资料 ${job.sources.length}` + (job.warnings.length ? ` / ${job.warnings.length} 条提示` : '')
  $('#files').classList.toggle('attention', Boolean(job.warnings.length))
  const ready = job.generated === job.total
  $('#generate').disabled = ready
  $('#generate').textContent = ready ? '已全部生成' : job.generated ? '继续生成' : '逐章生成'
  $('#export').classList.toggle('primary', ready)
  $('#export').disabled = !ready
  $('#export').title = ready ? '' : '全部章节生成后可导出核对稿'
  $('#stats').innerHTML = `<div class="line"><h2>章节</h2><small class="push">共 ${job.total} 章</small></div>
    <progress value="${job.generated}" max="${job.total}" aria-label="已生成章节"></progress>
    <div class="line"><span>已生成 ${job.generated}</span><span class="push">已批准 ${job.reviewed}</span></div>`
  navigation()
}

function navigation() {
  const query = $('#find').value.trim().toLowerCase()
  const status = $('#status').value
  $('#chapters').innerHTML = job.chapters.filter(c =>
    (status === 'all' || (status === 'flags' ? c.flags > 0 : status === c.state)) &&
    (String(c.id).includes(query) || c.title.toLowerCase().includes(query))
  ).map(c => `<button data-id="${c.id}" aria-current="${chapter.id === c.id}">
    <span class="index">${String(c.id).padStart(2,'0')}</span>
    <span title="${esc(c.title)}">${esc(c.title)}</span>
    <span class="state ${c.state}">${c.flags ? '<b title="有核对提示">!</b>' : ''}${stateNames[c.state]}</span>
    </button>`).join('') || '<p>没有匹配的章节。请调整筛选条件。</p>'
}
$('#find').oninput = $('#status').onchange = navigation
$('#chapters').onclick = event => {
  const row = event.target.closest('[data-id]')
  if (row) run(() => selectChapter(Number(row.dataset.id)))
}
$('#prev').onclick = () => run(() => selectChapter(chapter.id - 1))
$('#next').onclick = () => run(() => selectChapter(chapter.id + 1))

async function selectChapter(id) {
  chapter = await request(part(id))
  localStorage.setItem('lastChapter.' + job.id, String(chapter.id))
  page = 0
  filter = 'all'
  header()
  $('#chapters [aria-current=true]')?.scrollIntoView({block:'nearest'})
  drawChapter()
}

async function refresh() {
  job = await request(path())
  await selectChapter(chapter.id)
}

function byCategory(block) {
  if (filter === 'issues') return unresolved(block)
  if (filter === 'image') return block.kind === 'image'
  return true
}
function drawChapter(stay = false) {
  const {blocks, title, id, state, flags} = chapter
  const pending = state === 'pending'
  const open = blocks.filter(unresolved).length
  const images = blocks.filter(b => b.kind === 'image').length
  const count = blocks.filter(byCategory).length
  const pages = Math.max(1, Math.ceil(count / PAGE))
  page = Math.min(page, pages - 1)
  $('#chapterHead').innerHTML = `
    <div class="line">
      <h2 title="${esc(title)}">${esc(title)}</h2>
      ${badge(state, stateNames[state])}
      ${features.llm && job.sources.length && state !== 'approved' ? '<button class="push" id="local">模型辅助</button>' : ''}
    </div>
    ${warnings(flags)}
    ${pending ? '' : `<div class="line filters">
      <button data-filter="all">全部 ${blocks.length}</button>
      <button data-filter="issues">待处理 ${open}</button>
      <button data-filter="image">图片 ${images}</button>
      ${pages > 1 ? `<div class="line push">
        <button id="before" aria-label="上一页" ${page ? '' : 'disabled'}>‹</button>
        <small>${page + 1} / ${pages}</small>
        <button id="after" aria-label="下一页" ${page + 1 < pages ? '' : 'disabled'}>›</button>
      </div>` : ''}
    </div>`}`
  $('#prev').disabled = id === 1
  $('#next').disabled = id === job.total
  $('#approve').disabled = state === 'approved'
  $('#approve').textContent = pending ? '生成本章' : state === 'approved' ? '本章已批准' : open ? '处理剩余 ' + open + ' 项' : '审批本章'
  $('#saved').textContent = pending ? '' : '本章已保存'
  const paper = $('#paper')
  if (!stay) paper.scrollTop = 0
  if (pending) {
    paper.innerHTML = `<div class="intro"><h2>本章共 ${blocks.length} 项，含 ${images} 张图片</h2>
      <p>${job.sources.length ? '选择「生成本章」先检查这一章，或从顶部逐章生成。每完成一章自动保存，暂停后可以接着生成。' : '请先添加当前项目的资料，用于查找参考报告中待替换的文字和图片。'}</p>
      ${job.sources.length ? '' : '<button id="add">添加项目资料</button>'}</div>`
    return
  }
  $(`[data-filter="${filter}"]`).setAttribute('aria-pressed','true')
  const rows = []
  let position = 0
  for (let i = 0; i < blocks.length && rows.length < PAGE; i++) {
    const block = blocks[i]
    if (byCategory(block) && position++ >= page * PAGE) rows.push(blockRow(block, i))
  }
  paper.innerHTML = rows.join('') || '<p>本章没有符合此条件的内容。</p>'
}

function picture(url, label) {
  return `<button class="picture" data-zoom="${esc(url)}" title="放大核对">
    <img src="${esc(url)}" alt="${esc(label)}" loading="lazy"></button>`
}
function blockRow(b, index) {
  const image = b.kind === 'image'
  const left = image ? picture(path() + '/original?block=' + enc(b.id), '参考图片') + esc(b.caption) : esc(b.text)
  let right
  if (b.mode === 'fixed') right = '<span class="muted">沿用参考内容，请核对是否适用</span>'
  else if (b.mode === 'blank') right = '<span class="muted">此处留空</span>'
  else if (unresolved(b)) right = '<span class="attention">请核对来源并处理</span>'
  else right = image ? picture(asset(b.source), '拟用图片') : esc(b.value)
  const e = b.evidence
  const label = b.mode === 'blank' && chapter.state === 'approved' ? '批准留空' : modes[b.mode]
  return `<article>
    <div class="line meta">
      ${badge(b.mode, label)}
      <small>${esc(b.location)}</small>
      <button class="plain push" data-edit="${index}">${unresolved(b) ? '处理' : '调整'}</button>
    </div>
    <div class="compare">
      <div><small>参考报告</small><div class="copy">${left}</div></div>
      <div><small>本次报告</small><div class="copy">${right}</div>
      ${b.reason ? `<p class="note">${esc(b.reason)}</p>` : ''}
      ${e ? `<details><summary>${esc(e.name)}　${esc(e.location)}</summary>
        ${!image && e.kind === 'image' ? picture(asset(e.id), '识字来源') : ''}<div class="copy">${esc(e.text)}</div></details>` : ''}
      </div>
    </div></article>`
}

$('#chapterHead').onclick = event => {
  const target = event.target.closest('button')
  if (!target) return
  if (target.id === 'local') {
    if (confirm('将把章名、未匹配的字段名和少量当前项目候选原文发往已配置的模型网关。请确认单位允许发送这些内容。推荐结果仍需人工核对。继续吗？')) {
      run(() => generate([chapter], true))
    }
    return
  }
  if (target.dataset.filter) {
    filter = target.dataset.filter
    page = 0
  } else {
    page += target.id === 'after' ? 1 : -1
  }
  drawChapter()
}

$('#paper').onclick = event => {
  const edit = event.target.closest('[data-edit]')
  if (edit) openEditor(chapter.blocks[Number(edit.dataset.edit)])
  if (event.target.id === 'add') $('#files').click()
}

$('#pause').onclick = () => {
  pause = true
  $('#pause').disabled = true
  $('#pause').textContent = '正在暂停…'
}
$('#generate').onclick = () => {
  if (!job.sources.length) return $('#files').click()
  run(() => generate(job.chapters.filter(c => c.state === 'pending')))
}

async function generate(queue, model = false) {
  pause = false
  $('#pause').disabled = false
  $('#pause').textContent = '本章后暂停'
  $('#pause').hidden = queue.length < 2
  try {
    for (let i = 0; i < queue.length && !pause; i++) {
      const item = queue[i]
      progress(`${model ? '模型查找证据' : '逐章生成'}　${i + 1} / ${queue.length}　${item.title}`)
      await request(part(item.id) + '/generate', {model})
    }
  } finally {
    await refresh()
  }
}

async function save(patches, approve = false) {
  const result = await request(part(chapter.id), {seq:chapter.seq, approve, patches})
  chapter = result
  unsaved = false
  dialog.close()
  drawChapter(true)
  job = await request(path())
  header()
  if (approve) {
    const next = job.chapters.find(c => c.id > chapter.id && c.state === 'draft') ||
      job.chapters.find(c => c.state === 'draft')
    if (next) await selectChapter(next.id)
  }
}

$('#approve').onclick = () => {
  if (chapter.state === 'pending') {
    if (!job.sources.length) return $('#files').click()
    return run(() => generate([chapter]))
  }
  if (chapter.blocks.some(unresolved)) {
    filter = 'issues'
    page = 0
    return drawChapter()
  }
  const count = mode => chapter.blocks.filter(b => b.mode === mode).length
  modal('审批本章', `<h3>${esc(chapter.title)}</h3>
    <p>沿用参考内容 ${count('fixed')} 项，接受建议 ${count('auto')} 项，人工修订 ${count('edit')} 项，批准留空 ${count('blank')} 项。</p>
    ${warnings(chapter.flags)}
    <p>确认已逐项核对本章的项目、数值、单位及图表注释。沿用的内容会保留在报告中。</p>
    <small>本机使用模拟身份审批。后续修改需重新审批。</small>`,
    '确认批准', () => save([], true))
}

function openEditor(block) {
  const image = block.kind === 'image'
  const conflict = block.lockedConflict || block.mode === 'conflict'
  const semantic = !image && (features.embedding || features.reranker)
  const canRead = !image && features.ocr && !conflict
  const original = image ? picture(path() + '/original?block=' + enc(block.id), '原图') + esc(block.caption) : esc(block.text)
  let source = block.evidence
  modal(image ? '核对配图' : '核对文字', `
    <small>参考报告　${esc(block.location)}</small>
    <div class="copy original">${original}</div>
    ${image ? '<p>纵向整页放入横框后会等比缩小。请优先选择原图，核对图题、图注及清晰度。</p>' : ''}
    ${conflict ? '<p class="warning">存在来源冲突。请选择有效来源并说明处理依据。</p>' : ''}
    ${block.reason && !['blank','edit'].includes(block.mode) ? `<p>${esc(block.reason)}</p>` : ''}
    <label>处理方式
      <select id="editorMode">
        <option value="edit">${image ? '从资料选图' : '修订内容'}</option>
        ${conflict ? '' : '<option value="fixed">确认沿用参考内容</option><option value="blank">申请留空</option>'}
      </select>
    </label>
    <div id="editing">
      <div id="selected"></div>
      ${semantic || canRead ? `<select id="lookupMode" aria-label="查找方式">
        <option value="text">关键词查找</option>
        ${semantic ? '<option value="semantic">本地语义查找</option>' : ''}
        ${canRead ? '<option value="ocr">选图识字</option>' : ''}
      </select>
      <small id="lookupHint"></small>` : ''}
      <div class="line">
        <input id="query" type="search" aria-label="查找资料" placeholder="输入关键词，留空查看全部">
        <button id="lookup">查找来源</button>
      </div>
      <div id="results"></div>
      <label ${image ? 'hidden' : ''}>写入本次报告的完整文字（单段）
        <textarea id="value" rows="3">${esc(block.value)}</textarea>
      </label>
    </div>
    <p id="keep" class="warning">请确认历史报告的原内容适用于当前项目。</p>
    <label id="explanation">处理说明
      <textarea id="reason" rows="2" placeholder="留空、冲突处理、图片识字和无来源修订均需说明原因">${['edit','blank'].includes(block.mode) ? esc(block.reason) : ''}</textarea>
    </label>
    ${chapter.state === 'approved' ? '<p class="warning">保存后，本章需要重新审批。</p>' : ''}`,
    '保存修改', async () => {
      const mode = $('#editorMode').value
      const reason = mode === 'fixed' ? '' : $('#reason').value.trim()
      const value = !image && mode === 'edit' ? $('#value').value : ''
      const id = mode === 'edit' && source ? source.id : ''
      if (mode === 'edit' && $('#ocrReview')) throw Error('请先核对并填入识别文字，或取消本次识别。')
      if (mode === 'edit' && !id && (image || conflict)) throw Error('请选择有效来源。')
      if (mode === 'edit' && !image && !value.trim()) throw Error('请填写完整文字，或申请留空。')
      const needsReason = !id || conflict || (!image && source.kind === 'image')
      if (mode !== 'fixed' && needsReason && !reason) throw Error('请填写处理说明。')
      await save([{id:block.id, mode, reason, value, source:id}])
    })
  function showSource() {
    $('#selected').innerHTML = source ? `<div class="file">
      <b>${esc(source.name)}　${esc(source.location)}</b>
      ${source.kind === 'image' ? picture(asset(source.id), image ? '已选配图' : '识字来源') : ''}
      ${!image && source.kind === 'image' ? '<small>已选识字来源。请在处理说明中记录人工核对结果。</small>' : ''}
      <div class="copy">${esc(source.text)}</div>
      <button class="plain" id="clear">取消选用</button></div>` : '<small>尚未指定来源</small>'
    if (source) $('#clear').onclick = () => {
      source = null
      unsaved = true
      showSource()
    }
  }
  const mode = $('#editorMode')
  mode.value = ['blank','edit'].includes(block.mode) ? block.mode : 'edit'
  mode.onchange = () => {
    $('#editing').hidden = mode.value !== 'edit'
    $('#keep').hidden = mode.value !== 'fixed'
    $('#explanation').hidden = mode.value === 'fixed'
  }
  mode.onchange()
  showSource()
  dialog.oninput = event => { if (!['query','lookupMode'].includes(event.target.id)) unsaved = true }
  const results = $('#results')
  const method = $('#lookupMode')
  if (method) method.onchange = () => {
    results.replaceChildren()
    $('.error').hidden = true
    const ocr = method.value === 'ocr'
    $('#lookupHint').textContent = ocr ? '按文件名或页码查找图片。选择一张在本机识别，核对后手动填入。' :
      method.value === 'semantic' ? '首次加载本地模型可能较慢。检索结果仅供选源，请核对内容。' : ''
    $('#lookup').textContent = ocr ? '查找图片' : '查找来源'
    $('#query').placeholder = ocr ? '文件名或页码，留空查看全部' : '输入关键词，留空查看全部'
  }
  async function fetchResults(message, url, data) {
    results.textContent = message
    try {
      return await request(url, data)
    } finally {
      results.replaceChildren()
    }
  }
  async function reviewOcr(item) {
    const {text} = await fetchResults('正在本机识别所选图片…', path() + '/ocr', {source:item.id})
    results.innerHTML = `<div id="ocrReview">
      <b>${esc(item.name)}　${esc(item.location)}</b>
      ${picture(asset(item.id), '识字原图')}
      <label>识别结果（请对照原图，修正并只保留要填入的文字）
        <textarea id="ocrText" rows="4">${esc(text)}</textarea>
      </label>
      <p>填入后将替换下方的完整文字和来源。请填写人工核对说明。</p>
      <div class="line"><button id="cancelOcr">取消识别</button>
        <button id="useOcr" class="primary">已核对，填入文字</button></div>
    </div>`
    $('#cancelOcr').onclick = () => {
      results.replaceChildren()
      $('.error').hidden = true
    }
    $('#useOcr').onclick = () => {
      const value = $('#ocrText').value.trim().replace(/\s*[\r\n\t]+\s*/g, ' ')
      if (!value) return report(Error('请核对识别结果并保留需要填写的文字。'))
      source = item
      unsaved = true
      results.replaceChildren()
      $('.error').hidden = true
      showSource()
      $('#value').value = value
      if ($('#reason').value === block.reason) $('#reason').value = ''
      $('#value').focus()
    }
    $('#ocrReview').scrollIntoView({block:'nearest'})
  }
  const lookup = (offset = 0) => run(async () => {
    const ocr = method?.value === 'ocr'
    const useSemantic = method?.value === 'semantic'
    const q = $('#query').value.trim()
    if (useSemantic && !q) throw Error('请输入要查找的内容。')
    const query = new URLSearchParams({kind:ocr ? 'image' : block.kind, offset, q})
    if (useSemantic) query.set('semantic', '1')
    const message = useSemantic ? '正在本机检索，首次加载模型可能较慢…' : '正在查找来源…'
    const {items, total, warning} = await fetchResults(message, path() + '/search?' + query)
    results.innerHTML = `${warning ? `<p class="warning">${esc(warning)}</p>` : ''}<div class="line">
      <small>共 ${total} 条${items.length ? `，显示 ${offset+1}–${offset+items.length}` : ''}</small>
      ${offset ? '<button id="earlier">上页</button>' : ''}
      ${offset + items.length < total ? '<button id="later">下页</button>' : ''}</div>
      <div class="matches scroll">${items.map((item, index) => `<div class="file">
        <b>${esc(item.name)}　${esc(item.location)}</b>
        ${image || ocr ? picture(asset(item.id), '候选图') : ''}
        <div class="copy">${esc(item.text)}</div>
        ${ocr ? `<button data-recognize="${index}">识别此图</button>` :
          `<button data-use="${index}">${image ? '选用此图' : '指定来源'}</button>`}
      </div>`).join('')}</div>`
    results.onclick = event => {
      if (event.target.id === 'earlier') lookup(offset - 30)
      if (event.target.id === 'later') lookup(offset + 30)
      if (event.target.hasAttribute('data-recognize')) {
        return run(() => reviewOcr(items[Number(event.target.dataset.recognize)]))
      }
      if (!event.target.hasAttribute('data-use')) return
      source = items[Number(event.target.dataset.use)]
      unsaved = true
      showSource()
      if (!image) {
        if (!$('#value').value.trim() && !/[\x00-\x1f]/.test(source.text)) $('#value').value = source.text
        else if ($('#value').value !== source.text) {
          $('#selected').insertAdjacentHTML('beforeend','<p class="warning">已更新来源，写入文字未变。请根据新来源核对并修订。</p>')
        }
      }
      results.innerHTML = ''
      $('#selected').scrollIntoView({block:'nearest'})
      if (!image) $('#value').focus()
    }
  }, '正在查找来源…')
  $('#lookup').onclick = () => lookup()
  $('#query').onkeydown = event => { if (event.key === 'Enter') lookup() }
}

document.addEventListener('click', event => {
  const picture = event.target.closest('[data-zoom]')
  if (!picture) return
  $('#viewer img').src = picture.dataset.zoom
  $('#viewer').showModal()
})
$('#viewer button').onclick = () => $('#viewer').close()
$('#viewer img').onclick = event => event.target.classList.toggle('actual')
$('#viewer').onclose = () => $('#viewer img').classList.remove('actual')

$('#export').onclick = () => {
  const complete = job.reviewed === job.total
  modal('导出 Word', `<h3>${esc(job.name)}</h3>
    <p>共 ${job.total} 章，已批准 ${job.reviewed} 章。</p>
    ${warnings(job.warnings)}
    <label class="line"><input type="checkbox" id="draft" ${complete ? '' : 'checked disabled'}>导出待核草稿</label>
    <p>${complete ? '全部章节已批准，可导出审批稿。' : '待核草稿仅用于核对。缺项与冲突将留空，全部章节审批通过后才能导出审批稿。'}</p>
    <p class="warning">沿用内容可能含历史数据。请在 Word 中复核旧值、图表和注释、页眉页脚、目录、字体及实际分页。</p>`,
    '下载 Word', async () => {
      const draft = $('#draft').checked
      const file = await request(path() + '/export', {draft}, true)
      const link = document.createElement('a')
      link.href = URL.createObjectURL(file)
      link.download = job.name.replace(/[<>:"/\\|?*]/g, '_') + (draft ? '-待核草稿.docx' : '-审批稿.docx')
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 60000)
      dialog.close()
    })
}

run(home, '正在载入本机报告…')
