'use strict'

// A pair belongs to a specific historical final, in the same order as data.files.
function pairEvidence(data, path, selected, requireApproval, reload) {
  const panel = $('#pairPanel')
  const {available, files, result, approved} = data.paired
  const draft = data.state === 'draft'
  const complete = files.filter(f => f.sources.length).length
  const reset = () => {
    if (selected.size) {
      selected.clear()
      for (const box of panel.querySelectorAll('[data-pair-select]')) box.checked = false
      $('#pairChosen').textContent = '已选 0 条'
      if ($('#pairFilter').value === 'chosen') $('#pairFilter').onchange()
    }
    requireApproval()
  }
  if (!available) {
    panel.innerHTML = '<summary>配对原始资料</summary><small>当前版本未保存可配对的终稿信息。要发现取数规则，请新建模板并重新导入历史终稿。</small>'
    return reset
  }
  panel.innerHTML = `<summary>配对原始资料　${complete} / ${files.length} 份终稿${draft ? ' · 可选' : ` · 已批准 ${approved.length} 条规则`}</summary>
    ${draft ? '<small>为每份终稿上传同一项目的原始资料，可多选 DOCX、XLSX、PPTX、PDF。请勿上传新项目或盲测资料。跳过此步也可发布模板。</small>' : ''}
    <div class="scroll pairFiles">
      ${files.map((sample,i) => `<div class="pairSample" data-pair-sample="${i}">
        <div class="line"><b>${i+1}. ${esc(sample.name)}</b>
          ${badge(sample.sources.length ? 'approved' : 'fixed', `${sample.sources.length} 份资料`)}
        </div>
        ${sample.sources.map(source => `<div class="line pairSource">
          <span>${esc(source.name)}　${esc(source.count)} 条记录</span>
          ${draft ? `<button class="push plain" data-pair-remove="${esc(source.digest)}" aria-label="移除 ${esc(source.name)}">移除</button>` : ''}
        </div>${warnings(source.warnings)}`).join('')}
        ${draft ? `<div class="line learnMore">
          <input type="file" multiple accept=".docx,.xlsx,.pptx,.pdf" aria-label="为 ${esc(sample.name)} 选择原始资料" data-pair-files="${i}">
          <button data-pair-add="${i}" disabled>上传资料</button>
          <button data-pair-clear="${i}" class="plain" hidden>清空待上传</button>
        </div>
        ${sample.figures ? `<div hidden><label class="publish"><input type="checkbox" data-pair-pdf="${i}">
          比对 PDF 整页图片</label><small>仅在上传这批历史资料时处理有单一题名的页面。长文件会增加等待时间。</small></div>` : ''}` : ''}
      </div>`).join('')}
    </div>
    ${draft ? `<div class="line pairTools">
      <button id="pairDiscover" ${complete === files.length ? '' : 'disabled'}>发现取数规则</button>
      ${features.llm ? '<label class="publish"><input type="checkbox" id="pairModel">模型复核字段含义</label>' : ''}
      <span id="pairProgress" role="status">${complete < files.length ? '每份终稿至少上传一份资料后可发现规则。' : ''}</span>
    </div>` : ''}
    <div id="pairResults"></div>`
  if (result) pairResults(result, draft, draft ? selected : new Set(approved), requireApproval)
  if (!draft) return

  // Keep unsubmitted files in the other rows when the server advances the sequence.
  function refresh(next, sample) {
    const pending = [...panel.querySelectorAll('[data-pair-files]')].filter(input =>
      input.files.length && Number(input.dataset.pairFiles) !== sample)
    reload(next)
    $('#pairPanel').open = true
    for (const input of pending) {
      const index = input.dataset.pairFiles
      $(`[data-pair-files="${index}"]`).files = input.files
      $(`[data-pair-files="${index}"]`).onchange()
      const pages = $(`[data-pair-pdf="${index}"]`)
      if (pages) pages.checked = input.closest('.pairSample').querySelector('[data-pair-pdf]').checked
    }
    $(sample === undefined ? '#pairResults' : `[data-pair-sample="${sample}"]`).scrollIntoView({block:'nearest'})
  }
  for (const [sample, row] of panel.querySelectorAll('[data-pair-sample]').entries()) {
    const input = row.querySelector('[data-pair-files]')
    const add = row.querySelector('[data-pair-add]')
    const clear = row.querySelector('[data-pair-clear]')
    const pages = row.querySelector('[data-pair-pdf]')
    clear.onclick = () => {
      input.value = ''
      input.onchange()
    }
    input.onchange = () => {
      clear.hidden = add.disabled = !input.files.length
      if (pages) {
        pages.checked = false
        pages.closest('div').hidden = ![...input.files].some(file => /\.pdf$/i.test(file.name))
      }
      reset()
    }
    add.onclick = () => run(async () => {
      const batch = [...input.files]
      if (batch.some(f => !f.size || f.size > 128 * 1024 * 1024 || !/\.(docx|xlsx|pptx|pdf)$/i.test(f.name))) {
        throw Error('请选择非空的 DOCX、XLSX、PPTX 或 PDF，每份不超过 128 MB。')
      }
      let next = data
      for (const [i,file] of batch.entries()) {
        $('#pairProgress').textContent = `正在读取 ${i+1} / ${batch.length}　${file.name}`
        try {
          const query = new URLSearchParams({sample, seq:next.seq, file:file.name})
          if (pages?.checked && /\.pdf$/i.test(file.name)) query.set('pages', '1')
          next = await request(path + '/evidence?' + query, file)
        } catch (error) {
          refresh(next, sample)
          throw Error(`本批已保存 ${i} 份。${file.name} 未能导入，后续文件未处理。${error.message}`)
        }
      }
      refresh(next, sample)
    })
    for (const button of row.querySelectorAll('[data-pair-remove]')) button.onclick = () => run(async () => {
      const digest = button.dataset.pairRemove
      const file = files[sample].sources.find(f => f.digest === digest)
      if (!confirm(`从「${files[sample].name}」移除「${file.name}」？已有回放结果将清除。`)) return
      reset()
      refresh(await request(path + '/remove', {seq:data.seq, sample, digest}), sample)
    })
  }
  $('#pairDiscover').onclick = () => run(async () => {
    if ($('#moreSamples').files.length || panel.querySelector('[data-pair-add]:enabled')) {
      throw Error('还有已选文件未上传。请先上传或清空待上传的文件，再发现规则。')
    }
    const model = $('#pairModel')?.checked === true
    if (model && !confirm('允许向已配置的内网模型网关发起最多 1 次请求？仅发送最多 20 组可回放候选的目标字段名或表头、来源标签或表头、文件格式、工作表名和单位。不会另发文件名、正文、行键或具体取值。表头本身可能含敏感信息，请核实后继续。')) return
    reset()
    $('#pairProgress').textContent = '正在对照原始资料并逐份回放…'
    try {
      refresh(await request(path + '/discover', {seq:data.seq, model}))
    } finally {
      $('#pairProgress').textContent = ''
    }
  })
  return reset
}

function pairSource(rule) {
  const [kind, key, value, column] = rule.path
  if (kind === 'figure') return [rule.format === 'pdf' ? 'PDF 整页' : rule.format.toUpperCase() + ' 原图',
    key, rule.noteId ? '含同源注释' : '无独立注释'].join(' · ')
  const label = kind === 'field' ? `字段 ${key}` : `${key} = ${value} · 列 ${column}`
  return [rule.format.toUpperCase(), rule.sheet && `工作表 ${rule.sheet}`, label,
    rule.unit && `单位 ${rule.unit}`].filter(Boolean).join(' · ')
}

function pairResults(result, draft, chosen, requireApproval) {
  const states = {
    ready:['回放通过','approved'], missing:['未找到','missing'], ambiguous:['多处命中','blank'],
    conflict:['证据冲突','conflict'], insufficient:['依据不足','pending']
  }
  const {rows} = result
  const counts = {}
  for (const row of rows) counts[row.status] = (counts[row.status] || 0) + 1
  const choice = () => `${draft ? '已选' : '已批准'} ${chosen.size} 条`
  $('#pairResults').innerHTML = `<div class="line">
    <b id="pairSummary">共 ${rows.length} 项 · 回放通过 ${counts.ready || 0} 项</b>
    <span id="pairChosen" role="status">${choice()}</span>
    <select class="push" id="pairFilter" aria-label="筛选回放状态">
      <option value="">全部状态</option>
      ${Object.keys(states).filter(key => counts[key]).map(key =>
        `<option value="${key}">${states[key][0]} · ${counts[key]}</option>`).join('')}
      <option value="chosen">${draft ? '仅看已选' : '仅看已批准'}</option>
    </select>
  </div>
  ${result.message ? `<p class="warning">${esc(result.message)}</p>` : ''}
  <small>历史回放不能替代新项目验证。${draft ? '勾选项随模板批准，仅用于本版本。改标签、变更资料、重新复核或关闭草稿都会清空勾选。' : ''}</small>
  ${draft && rows.some(r => r.kind === 'image' && r.rule) ? '<small>采用配图前，请在下方「核对题注」中确认保留一致题注。配图及注释均取自新项目。</small>' : ''}
  <div id="pairRows" class="scroll"></div>
  <div id="pairPages" class="line"></div>`
  const list = $('#pairRows')
  const filter = $('#pairFilter')
  function render(start = 0) {
    const match = filter.value === 'chosen' ? rows.filter(row => chosen.has(row.id)) :
      filter.value ? rows.filter(row => row.status === filter.value) : rows
    if (start >= match.length && start) start -= PAGE
    const page = match.slice(start, start + PAGE)
    list.innerHTML = page.map(row => {
      const rule = row.rule
      const [status, style] = states[row.status]
      const select = draft && row.status === 'ready'
      return `<div class="pairItem" data-pair-status="${esc(row.status)}">
        <div class="line">
          ${badge(style,status)}<b>${esc(row.label)}</b>
          ${select ? `<label class="push publish"><input type="checkbox" data-pair-select="${esc(row.id)}"
            ${chosen.has(row.id) ? 'checked' : ''} aria-label="采用 ${esc(row.label)}">采用</label>` : ''}
          ${!draft && chosen.has(row.id) ? '<b class="push" data-pair-approved>已批准</b>' : ''}
        </div>
        <small>${esc(row.title)}　${esc(row.location)}</small>
        ${rule ? `<div>来源　${esc(pairSource(rule))}</div>` : ''}
        <div>${esc(row.message)}</div>
        ${row.caution ? `<p class="warning">${esc(row.caution)}</p>` : ''}
        ${row.proof.length ? `<details data-pair-proof>
          <summary>查看 ${row.proof.length} 份回放依据</summary>
          ${row.proof.map(p => `<div class="pairProof"><b>${esc(p.name)}</b>
            <div>${esc([p.file, p.location].filter(Boolean).join(' · '))}</div>${esc(p.message)}</div>`).join('')}
        </details>` : ''}
      </div>`
    }).join('') || '<small>没有符合条件的记录。</small>'
    list.scrollTop = 0
    $('#pairPages').innerHTML = match.length <= PAGE ? '' : `<button id="pairPrev" ${start ? '' : 'disabled'}>上页</button>
      <small>${start + 1}–${start + page.length} / ${match.length}</small>
      <button id="pairNext" class="push" ${start + PAGE >= match.length ? 'disabled' : ''}>下页</button>`
    if ($('#pairPrev')) $('#pairPrev').onclick = () => render(start - PAGE)
    if ($('#pairNext')) $('#pairNext').onclick = () => render(start + PAGE)
    list.onchange = event => {
      const box = event.target
      if (!box.matches('[data-pair-select]')) return
      const id = box.dataset.pairSelect
      if (box.checked) chosen.add(id)
      else chosen.delete(id)
      $('#pairChosen').textContent = choice()
      requireApproval()
      if (filter.value === 'chosen') render(start)
    }
  }
  filter.onchange = () => render()
  render()
}
