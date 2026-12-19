'use strict'

// Use the same single modal and network lock as the chapter workbench.
function sectionEvidence(info) {
  if (!info) return ''
  const kind = info.conditional ? '条件章节，须核对本项目是否适用' : '共用章节'
  const appendix = info.appendix ? ' · 附录需核对图表与注释' : ''
  return `<div class="sectionEvidence"><small>${kind} · 历史覆盖 ${esc(info.support)} / ${esc(info.total)} 份${appendix}</small>
    ${warnings(info.notes)}</div>`
}

function templateLibrary(list, selected = '') {
  const pick = $('#blueprint')
  const available = list.filter(t => t.state === 'published')
  const title = t => `${t.lab} · ${t.topic} · ${t.name}`
  pick.innerHTML = '<option value="">上传单份参考报告</option>' + available.map(t =>
    `<option value="${esc(t.id)}">${esc(title(t))} · v${esc(t.version)}</option>`).join('')
  $('#blueprintPick').hidden = !available.length
  pick.value = selected
  pick.onchange = () => {
    const chosen = available.find(t => t.id === pick.value)
    $('#lab').disabled = $('#topic').disabled = $('#template').disabled = Boolean(chosen)
    $('#scopeHint').hidden = $('#uploadTemplate').hidden = Boolean(chosen)
    $('#template').required = $('#blueprintHint').hidden = !chosen
    if (chosen) {
      $('#lab').value = chosen.lab
      $('#topic').value = chosen.topic
      $('#blueprintHint').textContent = `来自 ${chosen.count} 份历史报告，版式取自 ${chosen.base}。仅添加本次项目资料。`
    }
  }
  pick.onchange()
  $('#learnTemplate').onclick = () => run(async () => {
    // A draft may have been saved and closed since the report form opened.
    const {templates: list} = await request('/api/templates')
    modal('学习模板', `
      <div id="learnIntro">
        ${list.length ? `<h3>本机模板 · ${list.length}</h3>
          <div class="scroll mapList" id="learnHistory">${list.map(t =>
            `<button data-resume="${esc(t.id)}"><b>${esc(title(t))}</b>
              <small>${t.state === 'draft' ? '继续草稿' : '查看已发布版本 v'+esc(t.version)} · ${esc(t.count)} 份 · ${esc(t.base)}</small></button>`
          ).join('')}</div>` : ''}
        <h3>从多份 Word 学习</h3>
        <small>请选同一实验室、同种课题、不同项目的历史终稿。保留母版的版式与章节。请勿上传本次项目资料或盲测答案。</small>
        <div class="fields">
          <label>实验室<select id="learnLab">${$('#lab').innerHTML}</select></label>
          <label>课题类型<input id="learnTopic" maxlength="60" value="${esc($('#topic').value)}" placeholder="例如单次给药分析"></label>
          <label>模板名称<input id="learnName" maxlength="80" placeholder="例如标准中文版"></label>
        </div>
        <label class="drop">版式母版 · 1 份 DOCX
          <input id="learnBase" type="file" accept=".docx">
        </label>
        <label class="drop">其他历史终稿 · 至少 1 份 DOCX
          <input id="learnOthers" type="file" accept=".docx" multiple>
        </label>
        <small>按文件依次保存到本机。相同实验室和课题下，同名模板再次发布会创建新版本。</small>
        <div id="learnStatus" role="status"></div>
      </div>`, '开始学习', async () => {
        const name = $('#learnName').value.trim()
        const topic = $('#learnTopic').value.trim()
        const base = $('#learnBase').files[0]
        const others = [...$('#learnOthers').files]
        if (!name || !topic) throw Error('请填写课题类型和模板名称。')
        if (!base || !others.length) throw Error('请选择一份版式母版和至少一份其他历史终稿。')
        checkReports([base, ...others])
        const query = new URLSearchParams({lab:$('#learnLab').value, topic, name, file:base.name})
        $('#learnStatus').textContent = '正在读取版式母版…'
        let first
        try {
          first = await request('/api/templates?' + query, base)
        } finally {
          $('#learnStatus').textContent = ''
        }
        await appendReports(first, others)
      })
    $('#learnLab').value = $('#lab').value
    if ($('#learnHistory')) $('#learnHistory').onclick = event => {
      const button = event.target.closest('[data-resume]')
      if (button) run(async () => showLearning(await request('/api/templates/' + enc(button.dataset.resume))))
    }
  })
}

function checkReports(files) {
  if (files.some(file => !file.size || file.size > 128 * 1024 * 1024 || !/\.docx$/i.test(file.name))) {
    throw Error('请使用非空的 DOCX，每份不超过 128 MB。')
  }
}

async function appendReports(data, files, edits) {
  for (let i = 0; i < files.length; i++) {
    const file = files[i]
    $('#learnStatus').textContent = `正在对照 ${i+1} / ${files.length}　${file.name}`
    try {
      const query = new URLSearchParams({seq:data.seq, file:file.name})
      data = await request('/api/templates/' + enc(data.id) + '/samples?' + query, file)
    } catch (error) {
      showLearning(data, edits)
      throw Error(`已保存 ${data.count} 份。${file.name} 未能导入，后续文件未处理。${error.message}`)
    }
  }
  showLearning(data, edits)
}

function showLearning(data, edits, current = 0) {
  const path = '/api/templates/' + enc(data.id)
  const draft = data.state === 'draft'
  const enough = data.count >= 2
  const selected = new Set()
  const {sections, advice} = data
  const items = sections.flatMap(s => s.items)
  const saved = new Map(items.filter(t => t.binding).map(t => [t.id,t.binding]))
  edits ??= new Map(saved)
  const captions = items.filter(t => t.canKeep)
  const changed = () => edits.size !== saved.size || [...edits].some(([id,v]) => saved.get(id) !== v)
  const total = key => sections.reduce((n, s) => n + (s.id ? s[key] : 0), 0)
  const tags = s => [
    !s.id ? badge('missing','母版外') : s.conditional ? badge('blank','条件章') : '',
    s.appendix ? badge('auto','附录') : '',
    s.review ? badge('pending', `待核 ${esc(s.review)}`) : ''
  ].join('')
  // A newly appended sample may change the set of editable blocks.
  if (edits.size) {
    const allowed = new Set()
    for (const section of sections) {
      for (const item of section.items) if (item.editable) allowed.add(item.id)
    }
    for (const id of edits.keys()) if (!allowed.has(id)) edits.delete(id)
  }
  const title = `${data.name} · ${draft ? '模板草稿' : '已发布 v'+data.version}`
  modal(title, `<div id="learnOverview">
    <div class="line"><b>${esc(data.lab)} · ${esc(data.topic)}</b>
      <small>${esc(data.count)} 份历史报告</small>
      ${draft && enough && features.llm ? '<button id="reviewTemplate" class="push">模型复核结构</button>' : ''}
    </div>
    <details class="proof"><summary>版式母版　${esc(data.base)}</summary>
      <ul>${data.files.map(file => `<li>${esc(file)}</li>`).join('')}</ul>
    </details>
    ${draft ? `<div class="line learnMore">
      <input type="file" multiple accept=".docx" id="moreSamples" aria-label="补充其他历史报告">
      <button id="appendSamples">补充历史报告</button>
      <button id="clearSamples" class="plain" hidden>清空待补充</button>
    </div><small>样本已保存。补充历史报告会重新对照，离开前请保存修改的标签。</small>` : ''}
    <div id="learnStatus" role="status"></div>
    ${warnings(data.warnings)}
    ${advice?.message ? `<p class="${advice.status === 'ok' ? 'draftText' : 'warning'}">${esc(advice.message)}</p>` : ''}
    ${enough ? '<details class="proof" id="pairPanel"></details>' : ''}
    ${enough ? `<div class="learnCounts">${[['fixed','固定文字'],['fields','字段'],['tables','表格'],['images','图片'],['analyses','分析'],['review','待核对']].map(([key,name]) =>
      `<span><b>${total(key)}</b>${name}</span>`).join('')}</div>
      <div class="learnGrid">
        <div class="scroll mapList" id="learnSections" aria-label="历史章节">
          ${sections.map((s,i) => `<button data-section="${i}">
            <b>${esc(s.title)}</b>
            <span>${esc(s.support)} / ${esc(data.count)} 份　${tags(s)}${advice.flags?.some(row => row.id === s.id) ? badge('approved','模型建议') : ''}</span>
          </button>`).join('')}
        </div>
        <div class="scroll" id="sectionItems" aria-live="polite"></div>
      </div>` : '<p class="warning">目前只有版式母版，请至少补充一份其他项目的历史终稿。</p>'}
    ${draft && captions.length ? `<details class="proof captionSamples">
      <summary>核对 ${captions.length} 条各份报告完全相同的图表题注</summary>
      <div class="scroll mapList">${captions.map(c => `<div class="file">${esc(c.preview)}<small>${esc(c.location)}</small></div>`).join('')}</div>
      <label class="publish"><input type="checkbox" id="keepCaptions"><span>已逐项核对，同意在本模板中保留以上题注。图片和注释仍需核对本次资料。</span></label>
    </details>` : ''}
    ${draft && enough ? `<label class="publish">
      <input id="confirmTemplate" type="checkbox">
      <span>以本机模拟身份确认发布。<b id="pairApproval"></b>条件章保留到新报告逐章审批，母版外的章节和内容不会自动添加。未绑定的变化段落须逐项复核。</span>
    </label>` : ''}
  </div>`, draft ? '批准发布并使用' : '使用此模板', async () => {
    if (draft) {
      if (!$('#confirmTemplate')?.checked) throw Error('请先核对并确认发布。')
      if (!$('#keepCaptions')?.checked && data.paired.result?.rows.some(r => r.kind === 'image' && selected.has(r.id))) {
        $('.captionSamples').open = true
        $('.captionSamples').scrollIntoView({block:'center'})
        throw Error('请核对并确认一致题注，或取消勾选配图规则。')
      }
      await request(path + '/publish', {seq:data.seq, confirmed:true, bindings:Object.fromEntries(edits),
        selection:[...selected], stamp:data.paired.result?.stamp || '',
        keepCaptions:$('#keepCaptions')?.checked === true})
      unsaved = false
    }
    const library = await request('/api/templates')
    templateLibrary(library.templates, data.id)
    dialog.close()
    $('#name').focus()
  })
  $('#cancel').textContent = '关闭'
  $('#accept').hidden = draft && !enough
  $('#accept').disabled = draft
  if ($('#confirmTemplate')) $('#confirmTemplate').onchange = () => {
    $('#accept').disabled = !$('#confirmTemplate').checked
  }
  if (draft && items.some(t => t.editable)) {
    $('#accept').insertAdjacentHTML('beforebegin','<button id="saveBindings">保存标签草稿</button>')
    $('#saveBindings').disabled = !changed()
    $('#saveBindings').onclick = () => run(async () => {
      const next = await request(path + '/draft', {seq:data.seq,bindings:Object.fromEntries(edits)})
      showLearning(next, undefined, current)
      $('#learnStatus').textContent = '标签草稿已保存，可关闭后继续。'
    })
  }
  unsaved = changed()
  function requireApproval() {
    const evidence = !!$('#pairPanel [data-pair-add]:enabled')
    const samples = !!$('#moreSamples').files.length
    const pending = evidence || samples
    $('#moreSamples').disabled = $('#appendSamples').disabled = evidence
    $('#clearSamples').hidden = !samples
    for (const input of document.querySelectorAll('#pairPanel [data-pair-files],#pairPanel [data-pair-remove]')) {
      input.disabled = samples
    }
    if ($('#reviewTemplate')) $('#reviewTemplate').disabled = pending
    if ($('#saveBindings')) $('#saveBindings').disabled = pending || !changed()
    unsaved = changed() || selected.size > 0 || pending
    $('#pairApproval').textContent = pending ? '请先上传或清空待上传的终稿或配对资料。' :
      selected.size ? `同时批准所选的 ${selected.size} 条取数规则，仅用于本模板版本。` : ''
    $('#confirmTemplate').disabled = pending
    $('#confirmTemplate').checked = false
    $('#accept').disabled = true
  }
  if ($('#keepCaptions')) $('#keepCaptions').onchange = requireApproval
  if (draft) $('#appendSamples').onclick = () => run(async () => {
    const files = [...$('#moreSamples').files]
    if (!files.length) throw Error('请先选择要补充的其他历史终稿。')
    checkReports(files)
    await appendReports(data, files, edits)
  })
  if ($('#reviewTemplate')) $('#reviewTemplate').onclick = () => run(async () => {
    if (!confirm('仅向已配置的模型网关发送章编号与标题、出现次数、结构统计及工具说明，最多请求两次。不会另发文件名、报告正文或项目值。请核对章名中是否含敏感信息，确认允许发送后继续。')) return
    resetSelection()
    $('#learnStatus').textContent = '正在复核章节结构…'
    try {
      const next = await request(path + '/review', {seq:data.seq})
      showLearning(next, edits, current)
    } finally {
      $('#learnStatus').textContent = ''
    }
  })
  if (!enough) return
  const resetSelection = pairEvidence(data, path, selected, requireApproval, next => showLearning(next, edits, current))
  if (draft) {
    $('#moreSamples').onchange = resetSelection
    $('#clearSamples').onclick = () => {
      $('#moreSamples').value = ''
      resetSelection()
    }
  }
  const panel = $('#sectionItems')
  const kinds = {field:'取数字段',table:'表格',image:'配图',analysis:'分析',review:'变化待核'}
  const menu = $('#learnSections')
  function selectSection(index, start = 0) {
    current = index
    const s = sections[index]
    const entries = s.items.slice(start, start+PAGE)
    const suggestions = advice?.flags?.filter(row => row.id === s.id) || []
    menu.querySelector('[aria-pressed=true]')?.setAttribute('aria-pressed','false')
    menu.children[index].setAttribute('aria-pressed','true')
    panel.innerHTML = `<h3>${esc(s.title)}</h3>
      <small>${s.id ? `固定 ${s.fixed}　字段 ${s.fields}　表格 ${s.tables}　配图 ${s.images}　分析 ${s.analyses}　待核 ${s.review}` : '仅见于其他样本，母版无对应章节。'}</small>
      ${s.notes.map(n => `<p class="warning">${esc(n)}</p>`).join('')}
      ${suggestions.map(row => `<p class="draftText">模型建议　${esc(row.reason)}</p>`).join('')}
      ${s.fixedExamples?.length ? `<details class="proof"><summary>查看母版固定文字示例</summary>
        ${s.fixedExamples.map(t => `<div class="file">${esc(t)}</div>`).join('')}</details>` : ''}
      ${draft && entries.some(item => item.editable) ? '<p class="note">可绑定本次资料中的标签，取到的内容将替换整段。请确认来源提供完整新段落。留空则保留待核。</p>' : ''}
      ${entries.map(item => `<div class="file templateItem">
        <div>${badge(item.kind === 'review' ? 'blank' : 'fixed', kinds[item.kind])}　<b>${esc(item.label)}</b> · ${esc(item.support)}/${esc(data.count)} 份</div>
        ${item.preview ? `<div class="copy">${esc(item.preview)}</div>` : ''}
        <small>${esc(item.location)}　${esc(item.reason)}</small>
        ${draft && item.editable ? `<input data-bind="${esc(item.id)}" value="${esc(edits.get(item.id))}" maxlength="70" aria-label="绑定取数标签" placeholder="取数标签（选填）">` : ''}
        ${item.kept ? '<b>已确认保留题注</b>' : ''}
        ${!draft && item.binding ? `<b>已绑定　${esc(item.binding)}</b>` : ''}
      </div>`).join('')}
      ${s.items.length > PAGE ? `<div class="line"><button id="prevItems" ${start ? '' : 'disabled'}>上页</button>
        <small>${start + 1}–${start + entries.length} / ${s.items.length}</small>
        <button class="push" id="nextItems" ${start + PAGE >= s.items.length ? 'disabled' : ''}>下页</button></div>` : ''}`
    panel.scrollTop = 0
    if ($('#prevItems')) $('#prevItems').onclick = () => selectSection(index, start-PAGE)
    if ($('#nextItems')) $('#nextItems').onclick = () => selectSection(index, start+PAGE)
  }
  panel.oninput = event => {
    const input = event.target
    if (!input.dataset.bind) return
    const text = input.value.trim()
    if (text) edits.set(input.dataset.bind, text)
    else edits.delete(input.dataset.bind)
    resetSelection()
  }
  menu.onclick = event => {
    const button = event.target.closest('[data-section]')
    if (button) selectSection(Number(button.dataset.section))
  }
  if (sections.length) selectSection(current)
}
