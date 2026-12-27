/* Prompt 图书馆 · 轻量 Markdown 渲染器（零依赖、先转义后排版，杜绝正文注入 HTML）
 * 支持：标题、段落、换行、粗体/斜体/删除线、行内代码、围栏代码块、引用、
 *      无序/有序/嵌套列表、任务清单、表格、分隔线、链接。
 * 不执行也不透传原始 HTML。
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.FolioMarkdown = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function escapeAttr(value) {
    return escapeHtml(value).replace(/\n/g, ' ');
  }

  function sanitizeUrl(url) {
    var clean = String(url || '').trim();
    if (/^(https?:\/\/|mailto:|#)/i.test(clean)) return clean;
    return null;
  }

  function stripInline(text) {
    return String(text || '')
      .replace(/`+([^`]+?)`+/g, '$1')
      .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
      .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
      .replace(/[*_~]/g, '')
      .trim();
  }

  function inline(text) {
    var codeSpans = [];
    var s = String(text == null ? '' : text).replace(/`+([^`\n]+?)`+/g, function (_m, code) {
      codeSpans.push(code);
      return '\u0000CODE' + (codeSpans.length - 1) + '\u0000';
    });
    s = escapeHtml(s);

    // 图片不加载远程资源，只保留文字说明
    s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+&quot;[^&]*?&quot;)?\)/g, function (_m, alt) {
      return alt ? '［图：' + alt + '］' : '';
    });

    // 链接
    s = s.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;[^&]*?&quot;)?\)/g, function (m, label, url) {
      var clean = sanitizeUrl(url.replace(/&amp;/g, '&'));
      if (!clean) return label;
      var external = /^https?:\/\//i.test(clean) ? ' target="_blank" rel="noopener noreferrer"' : '';
      return '<a href="' + escapeAttr(clean) + '"' + external + '>' + label + '</a>';
    });

    // 强调
    s = s.replace(/\*\*\*(?=\S)([\s\S]*?\S)\*\*\*/g, '<strong><em>$1</em></strong>');
    s = s.replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/(^|[^*\w])\*(?=\S)([^*\n]*?\S)\*(?!\*)/g, '$1<em>$2</em>');
    s = s.replace(/~~(?=\S)([\s\S]*?\S)~~/g, '<del>$1</del>');

    // 还原行内代码
    s = s.replace(/\u0000CODE(\d+)\u0000/g, function (_m, idx) {
      return '<code>' + escapeHtml(codeSpans[Number(idx)]) + '</code>';
    });
    return s;
  }

  function isHr(line) {
    return /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(line);
  }

  function isFenceStart(line) {
    return /^\s{0,3}(`{3,}|~{3,})/.test(line);
  }

  function isHeading(line) {
    return /^\s{0,3}(#{1,6})\s+/.test(line);
  }

  function isQuote(line) {
    return /^\s{0,3}>\s?/.test(line);
  }

  function listInfo(line) {
    var m = String(line).match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
    if (!m) return null;
    return {
      indent: m[1].replace(/\t/g, '    ').length,
      ordered: /\d/.test(m[2]),
      marker: m[2],
      text: m[3],
      num: /\d/.test(m[2]) ? parseInt(m[2], 10) : null,
    };
  }

  function isBlockStart(line) {
    return isHeading(line) || isFenceStart(line) || isQuote(line) || isHr(line) || !!listInfo(line);
  }

  function splitTableRow(line) {
    var s = String(line).trim();
    if (s.charAt(0) === '|') s = s.slice(1);
    if (s.charAt(s.length - 1) === '|') s = s.slice(0, -1);
    return s.split('|').map(function (cell) { return cell.trim(); });
  }

  function isTableSeparator(line) {
    if (!line || line.indexOf('-') === -1) return false;
    var cells = splitTableRow(line);
    if (!cells.length) return false;
    return cells.every(function (cell) {
      return /^:?-{1,}:?$/.test(cell.replace(/\s+/g, ''));
    });
  }

  function isTableStart(lines, i) {
    if (i + 1 >= lines.length) return false;
    if (String(lines[i]).indexOf('|') === -1) return false;
    if (!isTableSeparator(lines[i + 1])) return false;
    return splitTableRow(lines[i]).length === splitTableRow(lines[i + 1]).length;
  }

  function trimBlank(lines) {
    var start = 0;
    var end = lines.length;
    while (start < end && !lines[start].trim()) start++;
    while (end > start && !lines[end - 1].trim()) end--;
    return lines.slice(start, end);
  }

  function codeBlock(code, lang) {
    var label = (lang || 'code').toUpperCase();
    return '<div class="code-block"><div class="code-head"><span class="code-lang">' +
      escapeHtml(label) + '</span><button class="code-copy" type="button">复制</button></div><pre><code>' +
      escapeHtml(code) + '</code></pre></div>';
  }

  function tableBlock(lines, i) {
    var header = splitTableRow(lines[i]);
    var sep = splitTableRow(lines[i + 1]);
    var aligns = sep.map(function (cell) {
      var c = cell.replace(/\s+/g, '');
      if (c.charAt(0) === ':' && c.charAt(c.length - 1) === ':') return 'center';
      if (c.charAt(c.length - 1) === ':') return 'right';
      return 'left';
    });
    var rows = [];
    i += 2;
    while (i < lines.length && lines[i].trim() && lines[i].indexOf('|') !== -1 && !isBlockStart(lines[i])) {
      var cells = splitTableRow(lines[i]);
      while (cells.length < header.length) cells.push('');
      rows.push(cells.slice(0, header.length));
      i++;
    }
    var html = '<div class="table-wrap"><table><thead><tr>';
    header.forEach(function (cell, idx) {
      html += '<th style="text-align:' + (aligns[idx] || 'left') + '">' + inline(cell) + '</th>';
    });
    html += '</tr></thead><tbody>';
    rows.forEach(function (row) {
      html += '<tr>';
      row.forEach(function (cell, idx) {
        html += '<td style="text-align:' + (aligns[idx] || 'left') + '">' + inline(cell) + '</td>';
      });
      html += '</tr>';
    });
    html += '</tbody></table></div>';
    return { html: html, next: i };
  }

  function parseList(lines, start, ctx) {
    var first = listInfo(lines[start]);
    var baseIndent = first.indent;
    var ordered = first.ordered;
    var items = [];
    var i = start;

    while (i < lines.length) {
      var info = listInfo(lines[i]);
      if (!info || info.indent !== baseIndent || info.ordered !== ordered) break;
      var text = info.text;
      var subLines = [];
      i++;

      while (i < lines.length) {
        var raw = lines[i];
        if (!raw.trim()) {
          var j = i + 1;
          while (j < lines.length && !lines[j].trim()) j++;
          if (j >= lines.length) { i = j; break; }
          var nextInfo = listInfo(lines[j]);
          var nextIndentRaw = (lines[j].match(/^\s*/) || [''])[0].replace(/\t/g, '    ').length;
          if (nextInfo && nextInfo.indent === baseIndent && nextInfo.ordered === ordered) {
            i = j;
            break; // 下一个同级条目
          }
          if (nextIndentRaw > baseIndent) {
            subLines.push('');
            i++;
            continue;
          }
          break;
        }
        var curInfo = listInfo(raw);
        if (curInfo && curInfo.indent === baseIndent) break;
        var indentRaw = (raw.match(/^\s*/) || [''])[0];
        var indentLen = indentRaw.replace(/\t/g, '    ').length;
        if (indentLen > baseIndent) {
          var cut = Math.min(indentLen, baseIndent + (curInfo ? 2 : 2));
          subLines.push(raw.replace(/\t/g, '    ').slice(cut));
          i++;
          continue;
        }
        // 顶格但不是列表：若为新的块级结构则结束列表，否则视为上一项的续行
        if (isBlockStart(raw)) break;
        subLines.push(raw.trim());
        i++;
      }
      items.push({ text: text, subLines: subLines });
    }

    var html = ordered ? '<ol' + (first.num && first.num !== 1 ? ' start="' + first.num + '"' : '') + '>' : '<ul>';
    items.forEach(function (item) {
      var text = item.text;
      var prefix = '';
      var cls = '';
      var tm = text.match(/^\[([ xX])\]\s+(.*)$/);
      if (tm) {
        var checked = tm[1].toLowerCase() === 'x';
        prefix = '<span class="task-box' + (checked ? ' is-checked' : '') + '" aria-hidden="true"></span>';
        text = tm[2];
        cls = ' class="task-item"';
      }
      var subHtml = '';
      if (item.subLines.length) {
        var cleaned = trimBlank(item.subLines);
        if (cleaned.length) {
          var minIndent = Infinity;
          cleaned.forEach(function (l) {
            if (l.trim()) {
              var n = (l.match(/^\s*/) || [''])[0].length;
              if (n < minIndent) minIndent = n;
            }
          });
          if (!isFinite(minIndent)) minIndent = 0;
          var dedented = cleaned.map(function (l) { return l.slice(Math.min(minIndent, l.length - l.trimStart().length)); });
          subHtml = blocks(dedented, ctx, false);
        }
      }
      var content = inline(text);
      if (prefix) content = prefix + '<span class="li-text">' + content + '</span>';
      html += '<li' + cls + '>' + content + subHtml + '</li>';
    });
    html += ordered ? '</ol>' : '</ul>';
    return { html: html, next: i };
  }

  function blocks(lines, ctx, allowHeadings) {
    var out = [];
    var i = 0;

    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) { i++; continue; }

      // 围栏代码块
      var fm = line.match(/^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]*)\s*$/);
      if (fm) {
        var fenceChar = fm[1].charAt(0);
        var fenceLen = fm[1].length;
        var lang = fm[2] || '';
        var buf = [];
        i++;
        while (i < lines.length) {
          var close = lines[i].match(/^\s{0,3}(`{3,}|~{3,})\s*$/);
          if (close && close[1].charAt(0) === fenceChar && close[1].length >= fenceLen) { i++; break; }
          buf.push(lines[i]);
          i++;
        }
        out.push(codeBlock(buf.join('\n'), lang));
        continue;
      }

      // 标题
      var hm = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
      if (hm) {
        var level = hm[1].length;
        var raw = hm[2].replace(/\s+#+\s*$/, '');
        var id = ctx.nextHeadingId();
        if (allowHeadings && ctx.headings && level <= 3) {
          ctx.headings.push({ id: id, level: level, text: stripInline(raw) });
        }
        out.push('<h' + level + ' id="' + id + '">' + inline(raw) + '</h' + level + '>');
        i++;
        continue;
      }

      // 分隔线
      if (isHr(line)) { out.push('<hr>'); i++; continue; }

      // 引用
      if (isQuote(line)) {
        var qbuf = [];
        while (i < lines.length && isQuote(lines[i])) {
          qbuf.push(lines[i].replace(/^\s{0,3}>\s?/, ''));
          i++;
        }
        out.push('<blockquote>' + blocks(qbuf, ctx, false) + '</blockquote>');
        continue;
      }

      // 表格
      if (isTableStart(lines, i)) {
        var tb = tableBlock(lines, i);
        out.push(tb.html);
        i = tb.next;
        continue;
      }

      // 列表
      if (listInfo(line)) {
        var lr = parseList(lines, i, ctx);
        out.push(lr.html);
        i = lr.next;
        continue;
      }

      // 段落（段内换行保留为 <br>）
      var pbuf = [];
      while (i < lines.length) {
        var cur = lines[i];
        if (!cur.trim()) break;
        if (isHeading(cur) || isFenceStart(cur) || isQuote(cur) || isHr(cur) || listInfo(cur)) break;
        if (isTableStart(lines, i)) break;
        pbuf.push(cur.trim());
        i++;
      }
      if (pbuf.length) {
        out.push('<p>' + pbuf.map(inline).join('<br>') + '</p>');
      } else {
        // 理论上不会到这里；保险起见吞掉一行，避免死循环
        out.push('<p>' + inline(line.trim()) + '</p>');
        i++;
      }
    }
    return out.join('\n');
  }

  function renderMarkdown(source, options) {
    options = options || {};
    var text = String(source == null ? '' : source).replace(/\r\n?/g, '\n').replace(/^\ufeff/, '');
    if (!text.trim()) return { html: '', headings: [] };

    // 去除 frontmatter，只渲染正文
    if (text.indexOf('---\n') === 0) {
      var lines0 = text.split('\n');
      for (var k = 1; k < Math.min(lines0.length, 80); k++) {
        if (lines0[k].trim() === '---' || lines0[k].trim() === '...') {
          text = lines0.slice(k + 1).join('\n');
          break;
        }
      }
    }

    var lines = text.split('\n');
    var headings = [];
    var seq = 0;
    var ctx = {
      headings: options.collectHeadings === false ? null : headings,
      nextHeadingId: function () { seq += 1; return 'md-sec-' + seq; },
    };

    // 阅读视图/预览：隐藏与书名重复的第一个 H1（若后面还有正文）
    if (options.skipFirstH1) {
      var firstIdx = 0;
      while (firstIdx < lines.length && !lines[firstIdx].trim()) firstIdx++;
      if (firstIdx < lines.length && /^\s{0,3}#\s+/.test(lines[firstIdx])) {
        var rest = lines.slice(firstIdx + 1).some(function (l) { return l.trim().length > 0; });
        if (rest) {
          lines = lines.slice(0, firstIdx).concat(lines.slice(firstIdx + 1));
        }
      }
    }

    var html = blocks(lines, ctx, true);
    return { html: html, headings: headings };
  }

  return { renderMarkdown: renderMarkdown, escapeHtml: escapeHtml };
});
