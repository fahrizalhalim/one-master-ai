"use client";
import React, { useState } from "react";

function renderInline(text: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  const rx = /(`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__|\[[^\]]+\]\((https?:\/\/[^\s)]+)\)|\*[^*\n]+\*)/g;
  let last = 0, m: RegExpExecArray | null, k = 0;
  while ((m = rx.exec(text)) !== null) {
    if (m.index > last) nodes.push(text.slice(last, m.index));
    const tok = m[0];
    if (tok.startsWith("`") && tok.endsWith("`")) {
      nodes.push(<code key={k++} className="rounded bg-black/50 px-1.5 py-0.5 font-mono text-[0.85em] text-amber-200">{tok.slice(1, -1)}</code>);
    } else if ((tok.startsWith("**") && tok.endsWith("**")) || (tok.startsWith("__") && tok.endsWith("__"))) {
      nodes.push(<strong key={k++} className="font-semibold text-white">{tok.slice(2, -2)}</strong>);
    } else if (tok.startsWith("[") && m[2]) {
      nodes.push(<a key={k++} href={m[2]} target="_blank" rel="noopener noreferrer" className="text-blue-400 underline hover:text-blue-300">{tok.slice(1, tok.indexOf("]"))}</a>);
    } else if (tok.startsWith("*") && tok.endsWith("*")) {
      nodes.push(<em key={k++} className="italic text-gray-200">{tok.slice(1, -1)}</em>);
    } else {
      nodes.push(tok);
    }
    last = rx.lastIndex;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try { await navigator.clipboard.writeText(code); setCopied(true); setTimeout(() => setCopied(false), 1800); } catch {}
  }
  return (
    <div className="my-2 overflow-hidden rounded-xl border border-gray-700 bg-black/80">
      <div className="flex items-center justify-between border-b border-gray-800 bg-gray-900/90 px-3 py-1.5 text-[11px] text-gray-400">
        <span className="font-mono uppercase">{lang || "kode"}</span>
        <button type="button" onClick={() => void copy()} className="rounded px-2 py-0.5 text-xs text-gray-300 hover:bg-gray-800 hover:text-white">
          {copied ? "✓ Disalin" : "Salin"}
        </button>
      </div>
      <pre className="overflow-x-auto p-3 font-mono text-xs leading-relaxed text-gray-100"><code>{code}</code></pre>
    </div>
  );
}

const splitRow = (r: string) => r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
const isSep = (l: string) => l.includes("|") && splitRow(l).length > 0 && splitRow(l).every((c) => /^:?-{2,}:?$/.test(c));

export default function ChatMarkdown({ content }: { content: string }) {
  const lines = (content || "").replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0, key = 0;
  let lastOlNum = 0;

  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(/^```([^\n]*)$/);
    if (fence) {
      const lang = fence[1].trim().split(/\s+/)[0] || "";
      const buf: string[] = [];
      i++;
      while (i < lines.length && !/^```\s*$/.test(lines[i])) { buf.push(lines[i]); i++; }
      if (i < lines.length) i++;
      lastOlNum = 0; blocks.push(<CodeBlock key={key++} lang={lang} code={buf.join("\n")} />);
      continue;
    }
    if (!line.trim()) { i++; continue; }
    if (/^\s*(?:---+|___+|\*\*\*+)\s*$/.test(line)) { lastOlNum = 0; blocks.push(<hr key={key++} className="my-3 border-gray-700" />); i++; continue; }
    const h = line.match(/^(#{1,6})\s+(.+)$/);
    if (h) {
      const cls = h[1].length <= 2 ? "mt-3 mb-1 text-[15px] font-bold text-white" : "mt-2.5 mb-1 text-sm font-semibold text-gray-100";
      lastOlNum = 0; blocks.push(<div key={key++} className={cls}>{renderInline(h[2].trim())}</div>);
      i++; continue;
    }
    if (line.includes("|") && i + 1 < lines.length && isSep(lines[i + 1])) {
      const headers = splitRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim() !== "") { rows.push(splitRow(lines[i])); i++; }
      blocks.push(
        <div key={key++} className="my-2 overflow-x-auto [-webkit-overflow-scrolling:touch] rounded-lg border border-gray-700">
          <table className="min-w-full border-collapse text-left text-xs">
            <thead className="bg-gray-900 text-gray-200">
              <tr>{headers.map((hd, hi) => <th key={hi} className="border-b border-gray-700 px-3 py-2 font-semibold">{renderInline(hd)}</th>)}</tr>
            </thead>
            <tbody className="divide-y divide-gray-800 bg-black/30">
              {rows.map((r, ri) => <tr key={ri}>{headers.map((_, ci) => <td key={ci} className="px-3 py-2 align-top text-gray-200">{renderInline(r[ci] ?? "")}</td>)}</tr>)}
            </tbody>
          </table>
        </div>
      );
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      const q: string[] = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) { q.push(lines[i].replace(/^\s*>\s?/, "")); i++; }
      blocks.push(<blockquote key={key++} className="my-2 border-l-2 border-blue-500/70 bg-black/30 py-1.5 pl-3 pr-2 text-gray-300">{q.map((ql, qi) => <p key={qi} className="leading-relaxed">{renderInline(ql)}</p>)}</blockquote>);
      continue;
    }
    if (/^\s*[-*•]\s+/.test(line)) {
      const it: string[] = [];
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) { it.push(lines[i].replace(/^\s*[-*•]\s+/, "")); i++; }
      blocks.push(<ul key={key++} className="my-1.5 list-disc space-y-1 pl-5">{it.map((x, xi) => <li key={xi} className="leading-relaxed">{renderInline(x)}</li>)}</ul>);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const firstMatch = line.match(/^\s*(\d+)\.\s+/);
      const rawStart = firstMatch ? parseInt(firstMatch[1], 10) : 1;
      const startNum = rawStart === 1 && lastOlNum > 0 ? lastOlNum + 1 : rawStart;
      const it: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) { it.push(lines[i].replace(/^\s*\d+\.\s+/, "")); i++; }
      lastOlNum = startNum + it.length - 1;
      blocks.push(<ol key={key++} start={startNum} className="my-1.5 list-decimal space-y-1 pl-5">{it.map((x, xi) => <li key={xi} className="leading-relaxed">{renderInline(x)}</li>)}</ol>);
      continue;
    }
    const p: string[] = [];
    while (i < lines.length && lines[i].trim() !== "" && !/^```/.test(lines[i]) && !/^(#{1,6})\s+/.test(lines[i]) && !/^\s*(?:---+|___+|\*\*\*+)\s*$/.test(lines[i]) && !/^\s*>\s?/.test(lines[i]) && !/^\s*[-*•]\s+/.test(lines[i]) && !/^\s*\d+\.\s+/.test(lines[i]) && !(lines[i].includes("|") && i + 1 < lines.length && isSep(lines[i + 1]))) {
      p.push(lines[i]); i++;
    }
    if (p.length === 0) { p.push(lines[i]); i++; }
    blocks.push(<p key={key++} className="my-1.5 whitespace-pre-wrap leading-relaxed first:mt-0 last:mb-0">{p.map((pl, pi) => <React.Fragment key={pi}>{pi > 0 && <br />}{renderInline(pl)}</React.Fragment>)}</p>);
  }
  return <div className="space-y-1 whitespace-normal break-words [overflow-wrap:anywhere]">{blocks}</div>;
}
