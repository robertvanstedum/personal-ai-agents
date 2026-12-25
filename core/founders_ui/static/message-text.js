/* Deliberately small Markdown vocabulary. Never parse agent output as HTML.
   One backtick run on a single line is inline code, including a run inside bold,
   so a model word such as **`name`** or ```name``` does not keep literal ticks. */
(() => {
  function pieces(text) {
    const out = [];
    let i = 0;
    while (i < text.length) {
      if (text.startsWith('**', i)) {
        const close = text.indexOf('**', i + 2);
        const line = text.indexOf('\n', i + 2);
        if (close > i + 2 && (line === -1 || close < line)) {
          const strong = document.createElement('strong');
          strong.append(...pieces(text.slice(i + 2, close)));
          out.push(strong);
          i = close + 2;
          continue;
        }
      }
      if (text[i] === '`') {
        let marks = 0;
        while (text[i + marks] === '`') marks += 1;
        const fence = '`'.repeat(marks);
        const rest = text.slice(i + marks);
        const lineEnd = rest.indexOf('\n');
        const scope = lineEnd === -1 ? rest : rest.slice(0, lineEnd);
        const close = scope.indexOf(fence);
        if (close > 0) {
          let inner = scope.slice(0, close);
          if (inner.startsWith(' ') && inner.endsWith(' ') && inner.trim()) inner = inner.slice(1, -1);
          const code = document.createElement('code');
          code.textContent = inner;
          out.push(code);
          i += marks + close + marks;
          continue;
        }
      }
      if (text[i] === '[') {
        const link = markdownLink(text, i);
        if (link) {
          out.push(link.node);
          i = link.end;
          continue;
        }
      }
      let j = i + 1;
      while (j < text.length && text[j] !== '`' && text[j] !== '[' && !text.startsWith('**', j)) j += 1;
      out.push(...linked(text.slice(i, j)));
      i = j;
    }
    return out;
  }

  // [words](address) on one line. An http(s) address, or one of the read-only pages the platform's own text links to
  // (Master Craftsman's chat /guild-next/guild/build?c=…, a Board note, Chief of Staff's page /app/cos, a read-only agent report), becomes a
  // new-tab link. Any other address (another site path, another API or action route, javascript:, data:, //host, …) shows the
  // words alone, never the raw Markdown. The words are text only, so no markup and no link inside a link. The page list
  // is the same as Master Craftsman's (markdown_render.py _BOARD_NOTE_HREF and _SITE_PAGE_HREF): the partners are twins.
  const HTTP_HREF = /^https?:\/\/[^\s\/\\][^\s]*$/i;
  const SITE_PAGE_HREF = /^(?:\/guild-next\/guild\/build(?:\?c=[A-Za-z0-9._:-]{1,96})?|\/guild-next\/guild\/board\?note=[1-9][0-9]{0,18}|\/app\/cos|\/guild-next\/api\/v1\/conversations\/(?:shop-floor-thread|c-[0-9a-f]{12})\/agent-requests\/r-[0-9a-f]{20,40}\/report)$/;
  function markdownLink(text, i) {
    const lineEnd = text.indexOf('\n', i) === -1 ? text.length : text.indexOf('\n', i);
    const close = text.indexOf('](', i + 1);
    if (close <= i + 1 || close >= lineEnd) return null;
    const words = text.slice(i + 1, close);
    if (words.includes('[') || words.includes(']')) return null;
    let end = close + 2, depth = 0;                    // the address may hold balanced (…), as Markdown allows
    for (; end < lineEnd; end += 1) {
      if (text[end] === '(') depth += 1;
      else if (text[end] === ')') { if (!depth) break; depth -= 1; }
    }
    if (end >= lineEnd) return null;
    const href = text.slice(close + 2, end).trim();
    if (!href || /\s/.test(href)) return null;
    if (!HTTP_HREF.test(href) && !SITE_PAGE_HREF.test(href)) return { node: document.createTextNode(words), end: end + 1 };
    const a = document.createElement('a');
    a.setAttribute('href', href);
    a.setAttribute('target', '_blank');
    a.setAttribute('rel', 'noopener noreferrer');
    a.textContent = words;
    return { node: a, end: end + 1 };
  }

  // A bare http(s) address is a link that opens in a new tab (Robert, 11 Nov: the job links CoS sent could not be
  // clicked). Only plain text is scanned, never code; the href is the address itself, so nothing else becomes a link.
  const URL_RE = /https?:\/\/[^\s<>"'`]+/gi;
  function trimUrl(url) {
    for (;;) {
      const last = url.slice(-1);
      const opens = ch => url.split(ch).length - 1;
      if (".,;:!?'\"*_".includes(last) && last) { url = url.slice(0, -1); continue; }
      if (last === ')' && opens('(') < opens(')')) { url = url.slice(0, -1); continue; }
      if (last === ']' && opens('[') < opens(']')) { url = url.slice(0, -1); continue; }
      return url;
    }
  }
  function linked(text) {
    const out = [];
    let pos = 0;
    for (const match of text.matchAll(URL_RE)) {
      const url = trimUrl(match[0]);
      if (!/^https?:\/\/[^\s/\\]/i.test(url)) continue;
      if (match.index > pos) out.push(document.createTextNode(text.slice(pos, match.index)));
      const a = document.createElement('a');
      a.setAttribute('href', url);
      a.setAttribute('target', '_blank');
      a.setAttribute('rel', 'noopener noreferrer');
      a.textContent = url;
      out.push(a);
      pos = match.index + url.length;
    }
    if (pos < text.length || !out.length) out.push(document.createTextNode(text.slice(pos)));
    return out;
  }

  // A simple Markdown table (GitHub's form: a header row, a dashes row with the same number of cells, then rows with
  // a pipe) becomes a real table, drawn like Master Craftsman's. Every cell goes through pieces(), so a cell holds only
  // text, bold, code and links: never HTML. Lines inside a ``` fence are never read as a table.
  const DASHES = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
  function cells(line) {
    let row = line.trim();
    if (row.startsWith('|')) row = row.slice(1);
    if (row.endsWith('|') && !row.endsWith('\\|')) row = row.slice(0, -1);
    const out = [];
    let word = '';
    for (let i = 0; i < row.length; i += 1) {
      if (row[i] === '\\' && row[i + 1] === '|') { word += '|'; i += 1; continue; }
      if (row[i] === '|') { out.push(word.trim()); word = ''; continue; }
      word += row[i];
    }
    out.push(word.trim());
    return out;
  }
  function aligned(spec) {
    const s = spec.trim();
    if (s.startsWith(':') && s.endsWith(':')) return 'center';
    if (s.endsWith(':')) return 'right';
    return '';
  }
  function cell(tag, words, align) {
    const node = document.createElement(tag);
    if (align) node.setAttribute('data-align', align);
    node.append(...pieces(words));
    return node;
  }
  function table(lines) {
    const head = cells(lines[0]);
    const aligns = cells(lines[1]).map(aligned);
    const node = document.createElement('table');
    node.className = 'mm-md-table';
    const thead = document.createElement('thead');
    const top = document.createElement('tr');
    top.append(...head.map((words, i) => cell('th', words, aligns[i])));
    thead.append(top);
    node.append(thead);
    if (lines.length > 2) {
      const tbody = document.createElement('tbody');
      for (const line of lines.slice(2)) {
        const row = cells(line);
        const tr = document.createElement('tr');
        tr.append(...head.map((_, i) => cell('td', row[i] || '', aligns[i])));
        tbody.append(tr);
      }
      node.append(tbody);
    }
    return node;
  }
  function blocks(text) {
    const lines = text.split('\n');
    const out = [];
    let prose = [];
    let fenced = false;
    const flush = () => {
      if (prose.length) out.push(...pieces(prose.join('\n')));
      prose = [];
    };
    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      if (/^\s*```/.test(line)) fenced = !fenced;
      const next = lines[i + 1];
      if (!fenced && line.includes('|') && next !== undefined && DASHES.test(next) && next.includes('-')
          && cells(line).length === cells(next).length && (line.trim().startsWith('|') || next.includes('|'))) {
        let end = i + 2;
        while (end < lines.length && lines[end].trim() && lines[end].includes('|')) end += 1;
        // The message keeps its line breaks (pre-wrap): blank lines at the table's edges are its margin's job.
        while (prose.length && !prose[prose.length - 1].trim()) prose.pop();
        flush();
        out.push(table(lines.slice(i, end)));
        i = end - 1;
        while (i + 1 < lines.length && !lines[i + 1].trim()) i += 1;
        continue;
      }
      prose.push(line);
    }
    flush();
    return out;
  }

  function render(node, text) {
    node.textContent = '';
    node.append(...blocks(String(text || '')));
  }

  window.MiniMoiMessageText = { render };
})();
