import {heading, panel} from '../components/common/heading.js';
import {records} from '../components/common/records.js';
import {topic} from '../constants/project.js';
import {date, el, esc} from '../utils/dom.js';
import {submit} from '../hooks/submit.js';

const statusLabels = {active:'值班中', sealed:'已封存'};

function shiftRows(state) {
  return state.shifts.map(row=>[
    row.current ? `<strong>${esc(row.name)}</strong>` : esc(row.name),
    `<span class="status" data-state="${esc(row.status)}">${esc(statusLabels[row.status] || row.status)}</span>`,
    String(row.signature_count),
    esc(date(row.opened_at)),
    esc(date(row.closed_at)),
    esc(date(row.sealed_at)),
  ]);
}

export function shiftsPage(state, identity) {
  const current = state.shifts.find(row=>row.id===state.currentShiftId);
  const selected = state.shifts.find(row=>row.id===identity) || current;
  const reviewer = state.session.role==='reviewer';
  const handover = current && reviewer
    ? `<form id="handover-form"><label>下一班名称<input name="name" maxlength="80" placeholder="留空则自动命名" /></label><button>交班并封存本班</button></form>`
    : '<p class="note">当前班次由复核员交班封存。</p>';
  const seal = selected && selected.seal_digest
    ? `<div class="actions"><button id="seal-download" data-id="${selected.id}">导出留底封签</button></div>`
    : '<p class="note">该班次尚未封存，尚无可导出的封签。</p>';
  const held = state.heldSeal
    ? esc(JSON.stringify(state.heldSeal, null, 2))
    : '';
  const result = state.sealCheck
    ? panel('核对结果', `<p data-testid="seal-status" data-state="${esc(state.sealCheck.code)}">${esc(state.sealCheck.status)}</p>
        <p>${esc(state.sealCheck.messages.join(' '))}</p>
        ${state.sealCheck.differences.length ? records(['类型','签署','说明'], state.sealCheck.differences.map(x=>[
          esc(x.kind), esc(x.evidence_id ?? '—'), esc(x.detail)])) : ''}`)
    : '';
  const detail = selected ? `<h2>${esc(selected.name)}</h2>
    <dl><dt>状态</dt><dd>${esc(statusLabels[selected.status] || selected.status)}</dd>
    <dt>签署数</dt><dd>${selected.signature_count}</dd>
    <dt>封签校验码</dt><dd><code class="digest">${esc(selected.seal_digest || '—')}</code></dd></dl>${seal}
    ${selected.seal_digest ? '<p class="note">已封存班次不再接受新的签署。</p>' : ''}` : '';
  return `${heading(topic.modules[4], '交班时封存本班签署记录，并凭库外留底封签核对库内记录。')}
    <div class="spread"><section aria-label="班次目录">${records(['班次','状态','签署数','开班','交班','封存时间'], shiftRows(state), '尚未建立班次。')}</section>
    <aside class="brief">${detail}${handover}</aside></div>
    ${result}
    <section class="panel"><h2>稽核核对</h2>
      <p class="note">选择留底封签文件核对库内签署记录；不选文件时核对库内保存的封签。未封存的班次显示“未封存”。</p>
      <form id="verify-form"><input type="hidden" name="shift_id" value="${selected ? selected.id : ''}" />
      <label>留底封签文件（可选）<input type="file" id="seal-file" accept="application/json,.json" /></label>
      <label>封签内容（载入文件后自动填入，可粘贴）<textarea id="held-seal" rows="12" spellcheck="false" placeholder="粘贴库外留底封签 JSON">${held}</textarea></label>
      <button>核对封签</button></form></section>`;
}

export function bindShifts(state, api, update, fail) {
  submit('handover-form', async data=>{
    const name = (data.get('name') || '').trim();
    try {
      await api('/shifts/handover', {method:'POST', data:{name: name || null}});
    } finally {
      await update();
    }
  }, fail);
  const button = document.getElementById('seal-download');
  button?.addEventListener('click', async()=>{
    try {
      const response = await api(`/shifts/${button.dataset.id}/seal/download`, {response:true});
      const url = URL.createObjectURL(await response.blob());
      const link = el('a');
      link.href = url;
      link.download = `shift-seal-${button.dataset.id}.json`;
      link.click();
      setTimeout(()=>URL.revokeObjectURL(url), 1000);
    } catch (error) { fail(error); }
  });
  const file = document.getElementById('seal-file');
  file?.addEventListener('change', async()=>{
    const loaded = file.files && file.files[0];
    if (!loaded) return;
    try {
      const seal = JSON.parse(await loaded.text());
      state.heldSeal = seal;
      update();
    } catch {
      fail(new Error('封签文件不是有效的 JSON。'));
    }
  });
  submit('verify-form', async data=>{
    const raw = (document.getElementById('held-seal')?.value || '').trim();
    let seal = null;
    if (raw) {
      try { seal = JSON.parse(raw); }
      catch { throw new Error('封签内容不是有效的 JSON。'); }
    }
    const shiftId = Number(data.get('shift_id'));
    state.heldSeal = seal;
    state.sealCheck = await api('/shifts/verify', {method:'POST',
      data:{seal, shift_id: Number.isInteger(shiftId) && shiftId > 0 ? shiftId : null}});
    update();
  }, fail);
}
