/* 工作台只请求固定合成案例，所有卡片读取同一份后端响应。 */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '—').replace(/[&<>"']/g, c =>
    ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));

  function appendCard(id, title, meta, content) {
    const card = document.createElement('section');
    card.className = 'card';
    card.id = id;
    card.innerHTML = `<div class="card-head"><span class="ct">${esc(title)}</span>
      <span class="meta">${esc(meta)}</span></div>${content}`;
    $('chatBody').appendChild(card);
  }

  function renderEvidencePanel(report, path, events, memory) {
    const rows = items => items.map(item => `<div class="mem-row">${esc(item)}</div>`).join('');
    const group = (title, lines) => `<div class="evidence-group mem-block">
      <div class="evidence-h">${title}</div>${rows(lines)}</div>`;
    const edges = path ? path.edge_summaries.map((line, i) =>
      `${path.edge_ids[i]} · ${path.entity_names[i]} → ${path.entity_names[i+1]} · ${line}`) : [];
    const trace = report.financial_metrics.traces.find(t =>
      t.name === 'net_cash_profit_ratio' && t.period === report.analysis_period);
    const refs = report.evidence.filter(e => trace?.evidence_refs.includes(e.artifact_id));
    const amounts = trace?.raw_inputs;
    const calculation = trace?.value == null ? '未判定' :
      `${amounts.numerator.toLocaleString()} 元 ÷ ${amounts.denominator.toLocaleString()} 元 = ${trace.value.toFixed(2)}`;
    const notes = report.context_evidence.filter(n => n.status === 'available' && n.text)
      .map(n => `${n.evidence_refs.join('、')} · ${n.disclosed_at} · ${n.probe.section} · ${n.text}`);
    const evidence = group('股权穿透', edges) +
      group('公告披露', events.map(e => `${e.event_id} · ${e.disclosed_at} · ${e.title}`)) +
      group('净现比 · 经营现金流量净额 / 归母净利润', [calculation, ...refs.map(e => e.locator.span)]) +
      group('附注原文', notes.length ? notes : ['暂无可用附注']) +
      group('下一步核查', report.next_checks);
    const memories = group('研究记忆', memory.map(m => `${m.observed_at.slice(0,10)} · ${m.content}`));
    function select(showMemory) {
      $('memory').classList.toggle('active', showMemory);
      $('evidence').classList.toggle('active', !showMemory);
      $('railBody').innerHTML = showMemory ? memories : evidence;
      $('railBody').scrollTop = 0;
    }
    $('evidence').onclick = () => select(false);
    $('memory').onclick = () => select(true);
    select(false);
  }

  function render(data) {
    const path = data.graph_reports.ownership_query.paths[0];
    const events = data.graph_reports.event_query.events;
    const report = data.task3.progressive_report;
    const hits = report.risk_matrix.evaluations.filter(e => e.triggered);
    $('chatBody').innerHTML = `<div class="msg user"><div class="bubble">${esc($('msgInput').value)}</div></div>`;
    appendCard('ownership', '股权穿透 · ' + report.company_name,
      path ? '间接持股 ' + path.indirect_holding_ratio + '%' : '未发现路径',
      '<div class="sankey-wrap" id="sk"></div>');
    if (path) Sankey.renderSankeyFlow($('sk'), path);
    appendCard('events', '事件脉络', events.length + ' 条公告',
      '<div class="timeline">' + events.map(e =>
        `<div class="tl-item"><div class="tl-date">${esc(e.disclosed_at)}</div>
         <div class="tl-title">${esc(e.title)}</div></div>`).join('') + '</div>');
    const items = hits.map(e => {
      const cls = e.severity.includes('高') ? 'high' : 'alert';
      return `<div class="risk-item ${cls}"><div class="rh">${esc(e.rule_id)} · ${esc(e.label)}
        <span class="rl ${cls}">${esc(e.severity)}</span></div>
        <div class="formula">阈值　${esc(e.threshold)} ｜ 实测　${esc(e.result?.toLocaleString('zh-CN', {maximumFractionDigits:4}))}</div></div>`;
    }).join('');
    appendCard('audit', '财报排雷 · ' + report.analysis_period + ' 年报',
      '命中 ' + hits.length + ' 项规则', items +
      `<div class="sankey-note">${esc(report.attribution.fraud_hypothesis)}</div>`);
    renderEvidencePanel(report, path, events, data.task1.memory_search);
    const target = $(location.hash.slice(1));
    if (target) target.scrollIntoView({block:'start'});
    else $('chatBody').scrollTop = 0;
  }

  async function doSend() {
    $('sendBtn').disabled = true;
    $('chatBody').textContent = '正在核查…';
    $('railBody').replaceChildren();
    $('memory').onclick = $('evidence').onclick = null;
    try {
      const response = await fetch('/api/research');
      if (!response.ok) throw new Error();
      render(await response.json());
    } catch {
      $('chatBody').textContent = '未取得完整结果，请检查本机服务和合成数据后重试。';
    } finally {
      $('sendBtn').disabled = false;
    }
  }
  $('sendBtn').onclick = doSend;
  doSend();
})();
