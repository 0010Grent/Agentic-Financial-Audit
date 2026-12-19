/* 从原桑基图保留单条持股链的节点、贝塞尔流带和比例标注。 */
(function (global) {
  'use strict';

  // 节点层级色板：起点深蓝 → 中间青蓝 → 终点金黄，层级对比更鲜明
  const PALETTE = ['#052F5F', '#0B4F8C', '#1A73E8', '#42A5F5', '#F39C12'];

  function fmtRatio(r) {
    const v = typeof r === 'number' ? r : parseFloat(r);
    if (isNaN(v)) return r || '';
    return (v % 1 === 0 ? Math.round(v) : v.toFixed(2)) + '%';
  }

  function layerColor(i, total) {
    if (total <= 1) return PALETTE[0];
    if (i === total - 1) return PALETTE[PALETTE.length - 1];
    const t = i / (total - 1);
    const idx = Math.min(PALETTE.length - 2, Math.floor(t * (PALETTE.length - 1)));
    return PALETTE[idx];
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }

  function renderSankeyFlow(container, path) {
    const names = path.entity_names;
    const ratios = path.edge_holding_ratios;
    if (!ratios.length || ratios.length !== names.length - 1) {
      container.textContent = '缺少逐层持股比例';
      return;
    }
    const W = 20 + 210 * (names.length - 1) + 140;
    const H = 158;
    const scale = (H - 42) / 100;
    const nodes = names.map((name, i) => {
      const h = Math.max(46, scale * Math.max(ratios[i-1] || 0, ratios[i] || 0));
      return { name, layer: i, x: 10 + i * 210, y: (H - h) / 2, h, w: 140 };
    });
    const edgePaths = ratios.map((ratio, i) => ({
      from: nodes[i], to: nodes[i+1], idx: i, ew: Math.max(2, ratio * scale),
      fromY: H / 2, toY: H / 2, ratio
    }));
    const svgStyle = `width:100%;max-width:${W}px;margin:auto;display:block`;
    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="股权穿透桑基图" style="${svgStyle}">`;

    // defs gradients
    edgePaths.forEach(ep => {
      const c1 = layerColor(ep.from.layer, names.length);
      const c2 = layerColor(ep.to.layer, names.length);
      svg += `<defs><linearGradient id="sg${ep.idx}" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="${c1}" stop-opacity="0.72"/><stop offset="1" stop-color="${c2}" stop-opacity="0.72"/></linearGradient></defs>`;
    });

    // 流带
    edgePaths.forEach(ep => {
      const x1 = ep.from.x + ep.from.w;
      const y1 = ep.fromY;
      const x2 = ep.to.x;
      const y2 = ep.toY;
      const midX = (x1 + x2) / 2;
      const ew = ep.ew;
      const path = `M ${x1} ${y1 - ew/2}` +
                   ` C ${midX} ${y1 - ew/2}, ${midX} ${y2 - ew/2}, ${x2} ${y2 - ew/2}` +
                   ` L ${x2} ${y2 + ew/2}` +
                   ` C ${midX} ${y2 + ew/2}, ${midX} ${y1 + ew/2}, ${x1} ${y1 + ew/2} Z`;
      svg += `<path d="${path}" fill="url(#sg${ep.idx})" stroke="none" />`;

      // 边上比例标签
      if (ew > 12 && ep.ratio > 0.5) {
        svg += `<text x="${midX}" y="${(y1 + y2)/2 + 5}" text-anchor="middle" font-size="14" font-weight="800" fill="#fff" stroke="rgba(5,47,95,.45)" stroke-width="2.5" paint-order="stroke">${fmtRatio(ep.ratio)}</text>`;
      }
    });

    nodes.forEach(n => {
      const col = layerColor(n.layer, nodes.length);
      svg += `<rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="10" fill="${col}" stroke="#fff" stroke-width="2" style="filter:drop-shadow(0 3px 8px rgba(5,47,95,.22))"/>`;
      svg += `<text x="${n.x+n.w/2}" y="${H/2+5}" fill="#fff" text-anchor="middle" font-size="15" font-weight="700">${escapeHtml(n.name)}</text>`;
    });
    container.innerHTML = svg + '</svg>';
  }

  global.Sankey = { renderSankeyFlow };
})(window);
