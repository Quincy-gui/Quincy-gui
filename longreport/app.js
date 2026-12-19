'use strict'

const $ = selector => document.querySelector(selector)
const esc = text => String(text ?? '').replace(/[&<>"']/g, ch =>
  ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' })[ch])
const enc = encodeURIComponent
const path = () => '/api/jobs/' + enc(job.id)
const part = id => path() + '/chapters/' + enc(id)
const asset = id => path() + '/assets/' + enc(id)
const stateNames = { pending:'待生成', draft:'待审批', approved:'已批准' }
const modes = { fixed:'沿用', missing:'缺项', auto:'建议', conflict:'冲突', edit:'人工修订', blank:'申请留空', review:'分析待核对' }
const badge = (key, label) => `<span class="tag ${key}">${label}</span>`
const unresolved = block => ['missing','conflict','review'].includes(block.mode)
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
  if ($('#layoutResult') || $('#learnOverview') || $('#learnBase')) {
    $('#content').replaceChildren()
    $('#actions').replaceChildren()
    dialog.oninput = null
  }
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
  const [data, library] = await Promise.all([request('/api/jobs'), request('/api/templates')])
  templateLibrary(library.templates)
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
    ['llm', '模型辅助', '模板复核仅发送章节标题与结构统计。选源使用少量候选原文，分析起草使用遮盖后的句式和事实占位符。纠正取数时可发送业务意见和候选规则。各项均须手动确认。'],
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
    const scope = {name:$('#name').value.trim(), lab:$('#lab').value, topic:$('#topic').value.trim()}
    const blueprint = $('#blueprint').value
    if (blueprint) {
      job = await request('/api/templates/' + enc(blueprint) + '/jobs', scope)
    } else {
      const file = $('#template').files[0]
      job = await request('/api/jobs?' + new URLSearchParams({...scope, file:file.name}), file)
    }
    try {
      await upload($('#sources').files)
    } finally {
      $('#create').reset()
      $('#blueprint').onchange()
      await openJob(job.id)
    }
  }, '正在读取参考 Word…')
}
$('#files').onclick = () => {
  modal('报告与项目资料', `
    <p>参考报告　<b>${esc(job.template)}</b></p>
    ${job.blueprint ? `<p>共用模板　${esc(job.blueprint.name)} · v${esc(job.blueprint.version)}</p>` : ''}
    <p>课题类型　${esc(job.topic || '未填写，仅用于本报告')}</p>
    ${warnings(job.warnings)}
    <h3>已添加 ${job.sources.length} 份项目资料</h3>
    ${job.sources.map(file => `<div class="file"><b>${esc(file.name)}</b>
      <small>提取 ${file.count} 项　其中图片 ${file.images} 项</small></div>`).join('')}
    <label>补充资料
      <input id="more" type="file" accept=".docx,.xlsx,.pptx,.pdf" multiple>
    </label>
    <p>可多选 .docx、.xlsx、.pptx 和 .pdf。请确认文件均属于本项目。</p>
    ${job.generated ? '<p class="warning">补充资料后，请重新生成和复核各章。结果分析需要重新核对。</p>' : ''}`,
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
  $('#generate').disabled = ready || job.unsafe
  $('#files').disabled = Boolean(job.unsafe)
  $('#generate').textContent = ready ? '已全部生成' : job.generated ? '继续生成' : '逐章生成'
  $('#export').classList.toggle('primary', ready)
  $('#export').disabled = !ready || job.unsafe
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
    (status === 'all' || status === c.state || (status === 'flags' && c.flags) || (status === 'samples' && c.samples)) &&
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
  if (filter === 'mapping') return Boolean(block.mapping || block.figureRule)
  if (filter === 'analysis') return Boolean(block.analysis)
  if (filter === 'image') return block.kind === 'image'
  return true
}
function drawChapter(stay = false) {
  const {blocks, title, id, state, flags} = chapter
  const pending = state === 'pending'
  const open = blocks.filter(unresolved).length
  const mapped = blocks.filter(b => b.mapping || b.figureRule).length
  if (!mapped && filter === 'mapping') filter = 'all'
  const analyses = blocks.filter(b => b.analysis).length
  const images = blocks.filter(b => b.kind === 'image').length
  const count = blocks.filter(byCategory).length
  const pages = Math.max(1, Math.ceil(count / PAGE))
  page = Math.min(page, pages - 1)
  $('#chapterHead').innerHTML = `
    <div class="line">
      <h2 title="${esc(title)}">${esc(title)}</h2>
      ${badge(state, stateNames[state])}
      ${!job.unsafe && features.llm && job.sources.length && state !== 'approved' ? '<button class="push" id="local">模型辅助</button>' : ''}
    </div>
    ${sectionEvidence(chapter.templateInfo)}
    ${warnings(flags)}
    ${job.unsafe ? '<p class="warning">此报告仅供查阅，历史分析结论尚未核查。请点击「切换报告」，重新导入参考报告与本次资料。</p>' : ''}
    ${pending ? '' : `<div class="line filters">
      <button data-filter="all">全部 ${blocks.length}</button>
      <button data-filter="issues">待处理 ${open}</button>
      ${mapped ? `<button data-filter="mapping">取数规则 ${mapped}</button>` : ''}
      ${analyses ? `<button data-filter="analysis">分析 ${analyses}</button>` : ''}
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
  if (job.unsafe) {
    $('#approve').disabled = true
    $('#approve').textContent = '需重新导入'
    $('#saved').textContent = ''
    if (pending) {
      paper.innerHTML = '<p class="intro">本章尚未生成，请重新导入。</p>'
      return
    }
  }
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
const ruleCandidate = b => b.mapping?.status === 'corrected' && b.mapping.reuse

function mappingDetails(b, index) {
  const m = b.mapping
  const state = {applied:'已按规则取数', missing:'规则未命中', conflict:'规则取数冲突',
    corrected:ruleCandidate(b) ? '已提交规则候选' : '仅本次纠正', published:'规则已发布'}
  const version = m.version ? ` · ${m.status === 'corrected' ? '基于 ' : ''}v${esc(m.version)}` : ''
  return `<div class="mapStatus">
    <b>${state[m.status]}${version}</b>
    <div>${esc(m.label)}</div>
    ${m.message ? `<small>${esc(m.message)}</small>` : ''}
    ${ruleCandidate(b) && chapter.state === 'approved' && !job.unsafe ?
      `<button data-replay="${index}">回放并审核规则</button>` : ''}
  </div>`
}

function blockRow(b, index) {
  const image = b.kind === 'image'
  const left = image ? picture(path() + '/original?block=' + enc(b.id), '参考图片') + esc(b.caption) : esc(b.text)
  let right
  if (b.mode === 'fixed') right = '<span class="muted">沿用参考内容，请核对是否适用</span>'
  else if (b.mode === 'blank') right = '<span class="muted">此处留空</span>'
  else if (b.mode === 'review') right = esc(b.value)
  else if (unresolved(b)) right = `<span class="attention">${esc(b.analysis?.message || '请核对来源并处理')}</span>`
  else right = image ? picture(asset(b.source), '拟用图片') : esc(b.value)
  const e = b.evidence
  let label = b.mode === 'blank' && chapter.state === 'approved' ? '批准留空' : modes[b.mode]
  if (b.analysis && b.mode === 'edit') label = b.analysis.status === 'ok' ? '分析已核对' : '人工补写'
  return `<article${b.analysis ? ' class="analysis"' : ''}>
    <div class="line meta">
      ${badge(b.mode, label)}
      <small>${esc(b.location)}</small>
      ${job.unsafe || (b.mapping && b.lockedConflict) ? '' : `<button class="plain push" data-edit="${index}">${b.analysis ? '核对分析' : unresolved(b) ? '处理' : '调整'}</button>`}
      ${b.canMap && !job.unsafe ? `<button class="plain ${b.mapping && b.lockedConflict ? 'push' : ''}" data-map="${index}">纠正取数</button>` : ''}
    </div>
    <div class="compare">
      <div><small>参考报告</small><div class="copy">${left}</div></div>
      <div><small>本次报告</small><div class="copy">${right}</div>
      ${b.templateHint ? `<p class="note">${esc(b.templateHint)}</p>` : ''}
      ${b.analysis ? analysisDetails(b.analysis) : ''}
      ${b.mapping ? mappingDetails(b, index) : ''}
      ${b.figureRule ? `<div class="note">模板配图　${esc(pairSource(b.figureRule))}</div>` : ''}
      ${b.reason ? `<p class="note">${esc(b.reason)}</p>` : ''}
      ${e ? `<details><summary>${esc(e.name)}　${esc(e.location)}</summary>
        ${!image && !b.figureNote && e.kind === 'image' ? picture(asset(e.id), '识字来源') : ''}<div class="copy">${esc(e.text)}</div></details>` : ''}
      </div>
    </div></article>`
}

$('#chapterHead').onclick = event => {
  const target = event.target.closest('button')
  if (!target) return
  if (target.id === 'local') {
    if (confirm('查找证据时将向已配置的模型网关发送章名、未匹配的字段名和少量当前项目候选原文。起草分析时最多另发一次请求，发送段落编号、遮盖后的句式、事实占位符和分析类型，不含历史正文或实际数值。请确认单位允许发送这些内容。结果仍需人工核对。继续吗？')) {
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
  const button = event.target.closest('button')
  if (!button) return
  if (button.hasAttribute('data-map')) return run(() => openMapping(chapter.blocks[Number(button.dataset.map)]), '正在查找候选来源…')
  if (button.hasAttribute('data-replay')) return run(() => replayRule(chapter.blocks[Number(button.dataset.replay)]), '正在回放已审批项目…')
  const edit = event.target.closest('[data-edit]')
  if (edit) {
    const b = chapter.blocks[Number(edit.dataset.edit)]
    if (b.analysis) openAnalysis(b)
    else openEditor(b)
  }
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
      progress(`${model ? '模型辅助起草' : '逐章生成'}　${i + 1} / ${queue.length}　${item.title}`)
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
  const publications = chapter.blocks.filter(b => b.analysis?.publish).length
  const candidates = chapter.blocks.filter(ruleCandidate).length
  modal('审批本章', `<h3>${esc(chapter.title)}</h3>
    ${sectionEvidence(chapter.templateInfo)}
    <p>沿用参考内容 ${count('fixed')} 项，接受建议 ${count('auto')} 项，人工修订或确认 ${count('edit')} 项，批准留空 ${count('blank')} 项。</p>
    ${publications ? `<p class="warning">批准后将向 ${esc(job.lab)} 的「${esc(job.topic)}」课题发布 ${publications} 条分析规则与句式，不含本次取值。</p>` : ''}
    ${candidates ? `<p class="warning">本章有 ${candidates} 条取数规则候选，审批本章不会发布规则。全部章节批准后，可从目录筛选「取数样本」，在章内「取数规则」中回放并审核。</p>` : ''}
    ${warnings(chapter.flags)}
    <p>确认已逐项核对本章的项目、数值、单位及图表注释。沿用的内容会保留在报告中。</p>
    <small>本机使用模拟身份审批。后续修改需重新审批。</small>`,
    '确认批准', () => save([], true))
}

function mappingRequest(b, action, params = {}) {
  return request(part(chapter.id) + '/mapping', {action, id:b.id, seq:chapter.seq, ...params})
}

function ruleDiff(data, change) {
  return `<div class="ruleFields mapDiff">
    <div><small>现行规则${data.version ? ' · v' + esc(data.version) : ''}</small>${esc(data.previous)}</div>
    <div><small>候选规则</small>${esc(change)}</div>
  </div>`
}

async function openMapping(b) {
  const options = (q, offset, model = false, reason = '') => mappingRequest(b, 'options', {q, offset, model, reason})
  const initial = await options('', 0)
  const reusable = job.topic && initial.reusable
  let selected
  const reason = () => {
    const text = $('#mapReason').value.trim()
    if (!text) throw Error('请填写业务意见，说明正确来源和判断依据。')
    return text
  }
  modal('纠正取数', `
    <small>${esc(b.location)}　${esc(b.path.slice(1).join(' / '))}</small>
    <div class="mapDiff ruleFields">
      <div><small>当前内容</small><div class="copy">${esc(b.mode === 'blank' ? '已申请留空' : b.value || modes[b.mode])}</div>
        ${b.evidence ? `<small>${esc(b.evidence.name)}　${esc(b.evidence.location)}</small>` : ''}</div>
      <div id="mapPreview" aria-live="polite"></div>
    </div>
    ${b.lockedConflict ? '<p class="warning">来源冲突，请从冲突所涉的来源中选择，并在业务意见中说明裁决依据。</p>' : ''}
    <label>业务意见（必填）
      <textarea rows="2" id="mapReason" maxlength="600" placeholder="请说明应从哪里取数及原因"></textarea>
    </label>
    <div class="line">
      <input id="mapQuery" type="search" maxlength="200" aria-label="查找候选来源" placeholder="文件名、工作表或字段，多个词用空格分隔">
      <button id="mapSearch">查找候选</button>
    </div>
    <div id="mapOptions"></div>
    <div id="mapDiff"></div>
    <label class="publish"><input type="checkbox" id="mapReuse" ${reusable ? '' : 'disabled'}>
      <span>提交为同类课题规则候选</span></label>
    ${reusable ? `<small>全部章节批准后，勾选的字段可用于 ${esc(job.lab)}「${esc(job.topic)}」的历史回放。至少还需一个已全部批准、也勾选该字段的项目。回放通过后再人工发布。盲测请勿勾选。</small>` : ''}
    ${chapter.state === 'approved' ? '<p class="warning">保存后，本章需要重新审批。修改已发布的取数项会停用对应规则。</p>' : ''}`,
    '保存纠正', async () => {
      if (!selected) throw Error('请先选择一条候选并核对预览。')
      await save([{id:b.id, mode:'map', token:selected.token, reason:reason(), reuse:$('#mapReuse').checked}])
    })
  const panel = $('#mapOptions')
  const query = $('#mapQuery')
  dialog.oninput = event => { if (event.target !== query) unsaved = true }
  function display(data, q, offset) {
    const {choices, total, recommended, message} = data
    panel.innerHTML = `<div class="line">
      <small>共 ${total} 项${choices.length ? `，显示 ${offset+1}–${offset+choices.length}` : ''}</small>
      ${offset ? '<button id="mapEarlier">上页</button>' : ''}
      ${offset + choices.length < total ? '<button id="mapLater">下页</button>' : ''}
      ${features.llm && choices.length ? '<button class="push" id="mapSuggest">模型推荐本页规则</button>' : ''}
      </div>
      ${message ? `<p class="warning">${esc(message)}</p>` : ''}
      <div class="scroll mapList" ${choices.length ? '' : 'hidden'}>${choices.map((item, i) => `
        <button data-choice="${i}" aria-pressed="false">
          <span>${item.token === recommended ? badge('auto', '模型推荐') : ''} ${esc(item.label)}</span>
          <strong class="copy">${esc(item.value)}</strong>
          <small>${esc(item.name)}　${esc(item.location)}</small>
        </button>`).join('')}</div>`
    function preview(item) {
      selected = item
      $('#accept').disabled = !item
      $('#mapPreview').innerHTML = '<small>纠正后</small>' + (item ?
        `<div class="copy">${esc(item.value)}</div><small>${esc(item.name)}　${esc(item.location)}</small>` : '选择下方候选预览')
      $('#mapDiff').innerHTML = ruleDiff(data, item ? item.label : '尚未选择')
    }
    preview(null)
    if (recommended) panel.querySelector('.tag')?.scrollIntoView({block:'nearest'})
    panel.onclick = event => {
      const choice = event.target.closest('[data-choice]')
      if (!choice) return
      for (const row of panel.querySelectorAll('[data-choice]')) row.setAttribute('aria-pressed', row === choice)
      preview(choices[Number(choice.dataset.choice)])
      unsaved = true
    }
    if ($('#mapEarlier')) $('#mapEarlier').onclick = () => search(q, offset - 20)
    if ($('#mapLater')) $('#mapLater').onclick = () => search(q, offset + 20)
    if ($('#mapSuggest')) $('#mapSuggest').onclick = () => run(async () => {
      const opinion = reason()
      if (!confirm('将向已配置的模型网关发送完整业务意见、本页规则的字段、表头、行键、文件类型、工作表名和单位。系统不另发文件名或结果值。请先检查意见中有无敏感信息。模型只做推荐，仍需您手动选择。继续吗？')) return
      $('#mapSuggest').textContent = '正在请求模型…'
      try {
        display(await options(q, offset, true, opinion), q, offset)
      } finally {
        if ($('#mapSuggest')) $('#mapSuggest').textContent = '模型推荐本页规则'
      }
    })
  }
  const search = (q, offset) => run(async () => display(await options(q, offset), q, offset))
  $('#mapSearch').onclick = () => search(query.value.trim(), 0)
  query.onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) $('#mapSearch').click() }
  display(initial, '', 0)
}

async function replayRule(b) {
  const result = await mappingRequest(b, 'replay')
  const {results, message, canPublish, stamp} = result
  modal('回放并审核规则', `
    <h3>${esc(job.lab)} · ${esc(job.topic)}</h3>
    <small>${esc(chapter.title)}　${esc(b.path.slice(1).join(' / '))}</small>
    ${ruleDiff(result, result.label)}
    <details class="proof"><summary>查看候选映射 JSON</summary><pre class="copy">${esc(JSON.stringify(result.proposal, null, 2))}</pre></details>
    <p>业务意见　${esc(b.reason)}</p>
    <h3>历史项目回放 · ${results.length} 项</h3>
    <small>仅核对同实验室、同类课题中已勾选、全章批准且章名和字段一致的记录。回放结果仅供回归检查。</small>
    ${results.map(row => `<div class="file">
      <b>${row.status === 'pass' ? badge('approved','通过') : badge('conflict','未通过')}　${esc(row.name)}</b>
      <span>${esc(row.message)}</span>
    </div>`).join('')}
    ${message ? `<p class="${canPublish ? '' : 'warning'}">${esc(message)}</p>` : ''}
    ${canPublish ? '<small>本机使用模拟身份审批。发布后同实验室、同类课题可按本规则重新取数。</small>' : ''}`,
    '批准发布规则', async () => {
      if (!canPublish) return
      await mappingRequest(b, 'publish', {stamp})
      dialog.close()
      await refresh()
    })
  if (!canPublish) {
    $('#accept').hidden = true
    $('#cancel').textContent = '关闭'
  }
}

const methods = {compare:'首尾比较', ratio:'计算倍数', trend:'按序看趋势'}
const styles = {direct:'直接描述', summary:'先写概括', ratio_first:'先写倍数'}

function analysisDetails(a, open = false) {
  const rule = a.rule
  const operations = rule.operations.map(op => methods[op]).join('、')
  return `<details class="proof" ${open ? 'open' : ''}>
    <summary>复算与出处 · ${a.sources.length} 条资料</summary>
    <small>${a.learned ? '已复用同类课题规则　' : ''}${esc(a.origin || a.template)}</small>
    ${a.protected ? '' : `<small>${esc(operations)} · ${esc(styles[rule.style])}${a.publish ? ' · 已申请发布' : ''}</small>`}
    ${a.steps.map(step => `<div class="copy">${esc(step)}</div>`).join('')}
    ${a.sources.map(s => `<div class="file">
      <b>${esc(s.key.replace('|',' · '))}${s.selected ? '　已选用' : ''}</b>
      <span>${esc(s.name)}　${esc(s.location)}</span>
      <div class="copy">${esc(s.text)}</div></div>`).join('')}
    ${a.rationale ? `<p class="note">选源依据　${esc(a.rationale)}</p>` : ''}
  </details>`
}

function sourceChoices(a) {
  const groups = new Map()
  for (const s of a.sources) {
    if (!groups.has(s.key)) groups.set(s.key, [])
    groups.get(s.key).push(s)
  }
  return [...groups].filter(([, rows]) => rows.length > 1).map(([key, rows]) => `
    <label>${esc(key.replace('|',' · '))} 的正式来源
      <select data-key="${esc(key)}"><option value="">请选择来源</option>
        ${rows.map(s => `<option value="${esc(s.id)}" ${s.selected ? 'selected' : ''}>
          ${esc(s.name)}　${esc(s.location)}　${esc(s.text.slice(0,64))}</option>`).join('')}
      </select>
    </label>`).join('')
}

function ruleEditor(rule, locked) {
  return `<fieldset id="rule" ${locked ? 'disabled' : ''}>
    <legend>分析规则</legend>
    <div class="ruleFields">
      <label>组别（按比较顺序）<input id="groups" value="${esc(rule.groups.join('、'))}" placeholder="甲组、乙组"></label>
      <label>指标<input id="metrics" value="${esc(rule.metrics.join('、'))}" placeholder="均值"></label>
    </div>
    <small>用顿号分隔各项。组名与指标名称应与资料一致。</small>
    <div class="line operations">${Object.entries(methods).map(([op,title]) => `
      <label class="line"><input type="checkbox" name="operation" value="${op}" ${rule.operations.includes(op) ? 'checked' : ''}>${title}</label>`).join('')}
    </div>
    <small>两组时用首组除以末组。三组及以上须按顺序查看趋势，倍数用末组除以首组。</small>
    <div class="ruleFields">
      <label>倍数保留小数位<input id="precision" type="number" min="0" max="4" value="${esc(rule.precision)}"></label>
      <label>句式<select id="style">${Object.entries(styles).map(([id,title]) =>
        `<option value="${id}" ${rule.style === id ? 'selected' : ''}>${title}</option>`).join('')}</select></label>
    </div>
  </fieldset>`
}

function readRule() {
  const values = id => $(id).value.split(/[、,，]/).map(s => s.trim()).filter(Boolean)
  const operations = [...document.querySelectorAll('[name="operation"]:checked')].map(el => el.value)
  const precision = $('#precision').valueAsNumber
  if (!Number.isInteger(precision) || precision < 0 || precision > 4) throw Error('小数位数请填 0 至 4 的整数。')
  return {groups:values('#groups'), metrics:values('#metrics'), operations, precision, style:$('#style').value}
}

function openAnalysis(b) {
  const a = b.analysis
  const conflict = a.status === 'conflict'
  if (a.protected && !conflict) return openEditor(b)
  const ready = a.status === 'ok' && b.value && b.mode !== 'blank'
  const choices = sourceChoices(a)
  modal('核对结果分析', `
    <small>历史原文　${esc(b.location)}</small>
    <div class="copy original">${esc(b.text)}</div>
    ${b.value ? `<div class="draftText"><b>本次报告</b><div class="copy">${esc(b.value)}</div></div>` : ''}
    ${a.message ? `<p class="warning">${esc(a.message)}</p>` : ''}
    ${analysisDetails(a,true)}
    <label>处理方式
      <select id="editorMode">
        ${ready ? '<option value="confirm">已核对比较方向、数值和单位，确认本段</option>' : ''}
        <option value="recalculate">${conflict ? '指定来源并重新起草' : '调整分析规则并重新起草'}</option>
        ${conflict ? '' : '<option value="blank">申请留空</option>'}
      </select>
    </label>
    <div id="recompute">
      ${conflict ? '<p class="warning">先解决来源冲突并说明依据。若没有可用来源，请补充更正资料后重新生成，或重新导入项目。</p>' : ''}
      ${choices}
      ${ruleEditor(a.rule,conflict)}
      ${a.status === 'missing' ? '<button id="manualAnalysis">引用本项目的分析原文</button>' : ''}
    </div>
    <div id="confirmation">
      <small>当前句式　${esc(styles[a.rule.style])}。需要改动时请先调整规则并重新起草。</small>
      ${job.topic && ready ? `<label class="publish"><input id="publish" type="checkbox" ${a.publish ? 'checked' : ''}>
        <span>本章批准后，向 ${esc(job.lab)} 的「${esc(job.topic)}」课题发布规则和句式，不包含本次取值。</span></label>` : ''}
    </div>
    <label>处理说明<textarea id="reason" rows="2" placeholder="解决冲突、申请留空或发布规则时须填写依据">${esc(b.mode === 'edit' ? b.reason : '')}</textarea></label>
    ${chapter.state === 'approved' ? '<p class="warning">保存后，本章需要重新审批。</p>' : ''}`,
    '确认本段', async () => {
      const mode = $('#editorMode').value
      const reason = $('#reason').value.trim()
      const patch = {id:b.id, mode, reason}
      if (mode === 'confirm') {
        patch.value = b.value
        patch.publish = Boolean($('#publish')?.checked)
      } else if (mode === 'recalculate') {
        patch.rule = conflict ? a.rule : readRule()
        patch.selections = {}
        for (const select of document.querySelectorAll('#recompute [data-key]')) {
          if (!select.value) throw Error('请逐项指定正式来源。')
          patch.selections[select.dataset.key] = select.value
        }
      }
      if ((mode === 'blank' || conflict || patch.publish || (mode === 'recalculate' && choices)) && !reason) {
        throw Error('请填写处理依据。')
      }
      await save([patch])
    })
  const mode = $('#editorMode')
  mode.onchange = () => {
    $('#recompute').hidden = mode.value !== 'recalculate'
    $('#confirmation').hidden = mode.value !== 'confirm'
    $('#accept').disabled = conflict && !choices
    $('#accept').textContent = {confirm:'确认本段',recalculate:'重新起草',blank:'申请留空'}[mode.value]
  }
  mode.onchange()
  dialog.oninput = () => { unsaved = true }
  if ($('#manualAnalysis')) $('#manualAnalysis').onclick = () => {
    if (!unsaved || confirm('放弃未保存的规则修改，改为人工补写？')) openEditor(b)
  }
}

function openEditor(block) {
  const image = block.kind === 'image'
  const analysis = block.analysis
  const conflict = block.lockedConflict || block.mode === 'conflict'
  const semantic = !image && (features.embedding || features.reranker)
  const canRead = !image && features.ocr && !conflict && !analysis
  const original = image ? picture(path() + '/original?block=' + enc(block.id), '原图') + esc(block.caption) : esc(block.text)
  let source = block.figureNote ? null : block.evidence
  modal(analysis ? '核对分析依据' : image ? '核对配图' : '核对文字', `
    <small>参考报告　${esc(block.location)}</small>
    <div class="copy original">${original}</div>
    ${block.templateHint ? `<p class="warning">${esc(block.templateHint)}</p>` : ''}
    ${block.role === 'paragraph' && block.mode === 'fixed' && !block.path
      ? '<button id="markAnalysis">标为结果分析，按新数据起草</button>' : ''}
    ${image ? '<p>纵向整页放入横框后会等比缩小。请优先选择原图，核对图题、图注及清晰度。</p>' : ''}
    ${block.figureRule || block.figureNote ? '<p class="warning">此图与注释关联。手动修改请填写处理说明，并核对图题、来源和组别。</p>' : ''}
    ${conflict ? '<p class="warning">存在来源冲突。请选择有效来源并说明处理依据。</p>' : ''}
    ${analysis ? `<p class="warning">请完整引用本项目的分析记录，保留原始条件和否定词。请填写处理说明，依据不足可申请留空。</p>` : ''}
    ${block.reason && !['blank','edit'].includes(block.mode) ? `<p>${esc(block.reason)}</p>` : ''}
    <label>处理方式
      <select id="editorMode">
        <option value="edit">${image ? '从资料选图' : '修订内容'}</option>
        ${conflict || analysis || block.templateDynamic ? '' : '<option value="fixed">确认沿用参考内容</option>'}
        ${conflict ? '' : '<option value="blank">申请留空</option>'}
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
      if (mode === 'edit' && !id && (image || conflict || analysis)) throw Error('请选择有效来源。')
      if (mode === 'edit' && !image && !value.trim()) throw Error('请填写完整文字，或申请留空。')
      const needsReason = analysis || !id || conflict || block.figureRule || block.figureNote || (!image && source.kind === 'image')
      if (mode !== 'fixed' && needsReason && !reason) throw Error('请填写处理说明。')
      await save([{id:block.id, mode, reason, value, source:id}])
    })
  if ($('#markAnalysis')) $('#markAnalysis').onclick = () => {
    if (!confirm('标记后将停止沿用旧文，以当前资料重新分析。未保存的修改会丢弃，需重新核对本段。')) return
    run(async () => {
      await save([{id:block.id, mode:'mark_analysis'}])
      openAnalysis(chapter.blocks.find(b => b.id === block.id))
    })
  }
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
    <p>${complete ? '全部章节已批准，可导出审批稿。' : '待核草稿可能包含尚未确认的结果分析，缺项与冲突将留空。请逐段核对分析，全部章节审批通过后才能导出审批稿。'}</p>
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
