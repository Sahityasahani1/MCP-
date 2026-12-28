"use client";

import React, { useState } from "react";
import { Copy, Check } from "lucide-react";

interface MarkdownRendererProps {
  content: string;
}

function isSafeHref(url: string): boolean {
  const lower = url.trim().toLowerCase();
  return lower.startsWith("https://") || lower.startsWith("http://");
}

function renderInline(text: string): React.ReactNode[] {
  // Parse inline links [label](url), inline code `code`, **bold**, and *italic*
  const tokenRegex = /(\[[^\]]+\]\([^)]+\)|`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)/g;
  const parts = text.split(tokenRegex);

  return parts.map((part, idx) => {
    if (!part) return null;

    if (part.startsWith("[") && part.includes("](") && part.endsWith(")")) {
      const mid = part.indexOf("](");
      const label = part.slice(1, mid);
      const href = part.slice(mid + 2, -1);
      if (isSafeHref(href)) {
        return (
          <a
            key={idx}
            href={href}
            target="_blank"
            rel="noopener noreferrer"
            className="text-[#0000FF] underline font-black hover:bg-[#FFFF00] px-0.5"
          >
            {label}
          </a>
        );
      }
      return <span key={idx}>{label}</span>;
    }

    if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
      return (
        <code
          key={idx}
          className="font-mono text-xs bg-slate-100 border border-black px-1.5 py-0.5 font-black text-black"
        >
          {part.slice(1, -1)}
        </code>
      );
    }

    if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
      return (
        <strong key={idx} className="font-black text-black">
          {part.slice(2, -2)}
        </strong>
      );
    }

    if (part.startsWith("*") && part.endsWith("*") && part.length >= 2) {
      return (
        <em key={idx} className="italic">
          {part.slice(1, -1)}
        </em>
      );
    }

    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

const CodeBlock: React.FC<{ code: string; lang?: string }> = ({ code, lang }) => {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="my-3 border-3 border-black bg-slate-950 text-[#00FF00] shadow-[4px_4px_0_#000000] overflow-hidden">
      <div className="flex items-center justify-between px-3 py-1.5 bg-black text-white border-b-2 border-slate-700 font-mono text-[10px] font-black uppercase">
        <span>{lang || "CODE"}</span>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 px-2 py-0.5 bg-white text-black border border-black hover:bg-[#FFFF00] cursor-pointer"
        >
          {copied ? (
            <>
              <Check className="w-3 h-3 text-green-700" />
              <span>COPIED</span>
            </>
          ) : (
            <>
              <Copy className="w-3 h-3" />
              <span>COPY</span>
            </>
          )}
        </button>
      </div>
      <pre className="p-3 overflow-x-auto font-mono text-xs leading-relaxed">
        <code>{code}</code>
      </pre>
    </div>
  );
};

export const MarkdownRenderer: React.FC<MarkdownRendererProps> = ({ content }) => {
  if (!content) return null;

  // Split out fenced code blocks first
  const segments = content.split(/(```[\s\S]*?```)/g);

  return (
    <div className="space-y-2 text-sm font-medium text-slate-900 leading-relaxed">
      {segments.map((seg, segIdx) => {
        if (!seg) return null;
        if (seg.startsWith("```") && seg.endsWith("```")) {
          const inner = seg.slice(3, -3);
          const firstNewline = inner.indexOf("\n");
          const lang = firstNewline !== -1 ? inner.slice(0, firstNewline).trim() : "";
          const code = firstNewline !== -1 ? inner.slice(firstNewline + 1) : inner;
          return <CodeBlock key={segIdx} code={code} lang={lang} />;
        }

        const lines = seg.split("\n");
        const nodes: React.ReactNode[] = [];
        let listBuffer: { ordered: boolean; items: string[] } | null = null;

        const flushList = (keyPrefix: string) => {
          if (!listBuffer) return;
          const ListTag = listBuffer.ordered ? "ol" : "ul";
          nodes.push(
            <ListTag
              key={keyPrefix}
              className={`my-1.5 pl-5 space-y-1 ${listBuffer.ordered ? "list-decimal" : "list-disc"}`}
            >
              {listBuffer.items.map((item, i) => (
                <li key={i} className="text-sm text-slate-900">
                  {renderInline(item)}
                </li>
              ))}
            </ListTag>
          );
          listBuffer = null;
        };

        lines.forEach((rawLine, lineIdx) => {
          const line = rawLine.trimEnd();
          const trimmed = line.trim();

          if (!trimmed) {
            flushList(`list_${segIdx}_${lineIdx}`);
            return;
          }

          const ulMatch = trimmed.match(/^[-*•]\s+(.+)$/);
          const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);

          if (ulMatch) {
            if (!listBuffer || listBuffer.ordered) {
              flushList(`list_pre_${segIdx}_${lineIdx}`);
              listBuffer = { ordered: false, items: [] };
            }
            listBuffer.items.push(ulMatch[1]);
            return;
          }

          if (olMatch) {
            if (!listBuffer || !listBuffer.ordered) {
              flushList(`list_pre_${segIdx}_${lineIdx}`);
              listBuffer = { ordered: true, items: [] };
            }
            listBuffer.items.push(olMatch[1]);
            return;
          }

          flushList(`list_${segIdx}_${lineIdx}`);

          if (trimmed.startsWith("### ")) {
            nodes.push(
              <h4 key={`${segIdx}_${lineIdx}`} className="text-sm font-black uppercase mt-3 mb-1 border-b-2 border-black pb-0.5">
                {renderInline(trimmed.slice(4))}
              </h4>
            );
          } else if (trimmed.startsWith("## ")) {
            nodes.push(
              <h3 key={`${segIdx}_${lineIdx}`} className="text-base font-black uppercase mt-3 mb-1 border-b-2 border-black pb-0.5">
                {renderInline(trimmed.slice(3))}
              </h3>
            );
          } else if (trimmed.startsWith("# ")) {
            nodes.push(
              <h2 key={`${segIdx}_${lineIdx}`} className="text-lg font-black uppercase mt-3 mb-1 border-b-4 border-black pb-1">
                {renderInline(trimmed.slice(2))}
              </h2>
            );
          } else if (trimmed === "---") {
            nodes.push(<hr key={`${segIdx}_${lineIdx}`} className="border-t-2 border-black my-2" />);
          } else {
            nodes.push(
              <p key={`${segIdx}_${lineIdx}`} className="leading-relaxed">
                {renderInline(trimmed)}
              </p>
            );
          }
        });

        flushList(`list_end_${segIdx}`);
        return <React.Fragment key={segIdx}>{nodes}</React.Fragment>;
      })}
    </div>
  );
};
