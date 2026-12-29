"use client";

import React, { useState } from "react";
import { BookOpen, FileText, ExternalLink, Calendar, Users, Award, BookmarkCheck, Copy, Check, Sparkles } from "lucide-react";

interface PaperProps {
  paper: {
    id: string;
    title: string;
    authors: string[];
    published: string;
    summary: string;
    pdf_url: string;
    source?: string;
    provenance?: string[];
    citation_count?: number | null;
    doi?: string;
    relevance_score?: number;
    ranking_reasons?: string[];
    is_fallback?: boolean;
    has_oa_pdf?: boolean;
  };
  onAnalyzePdf?: (paper: any) => void;
}

export const PaperCard: React.FC<PaperProps> = ({ paper, onAnalyzePdf }) => {
  const [copiedCite, setCopiedCite] = useState(false);
  const sourceName = (paper.source || "arXiv").toUpperCase();
  const isArxiv = sourceName === "ARXIV";

  const isSafeUrl = (url?: string): boolean => {
    if (!url) return false;
    const trimmed = url.trim().toLowerCase();
    return trimmed.startsWith("http://") || trimmed.startsWith("https://");
  };

  const handleCopyCitation = () => {
    const key = paper.id.replace(/[^a-zA-Z0-9]/g, "_");
    const authors = paper.authors.join(" and ");
    const year = paper.published ? paper.published.substring(0, 4) : new Date().getFullYear();
    const doiLine = paper.doi ? `  doi       = {${paper.doi}},\n` : "";
    const bib = `@article{${key},
  title     = {${paper.title}},
  author    = {${authors}},
  year      = {${year}},
  journal   = {${sourceName} Repository},
${doiLine}  url       = {${paper.pdf_url}}
}`;
    navigator.clipboard.writeText(bib);
    setCopiedCite(true);
    setTimeout(() => setCopiedCite(false), 2000);
  };

  return (
    <div className="bg-white text-black border-4 border-black my-2 shadow-[6px_6px_0_#000000] flex flex-col justify-between">
      {/* Accent Header Strip */}
      <div className="bg-[#FFFF00] px-4 py-2.5 border-b-4 border-black flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2 flex-wrap">
          <div className="bg-white text-black border-2 border-black font-mono font-black text-xs px-2.5 py-0.5 inline-flex items-center gap-1.5 shadow-[2px_2px_0_#000000]">
            <BookOpen className="w-3.5 h-3.5" aria-hidden="true" />
            <span>{paper.provenance && paper.provenance.length > 1 ? paper.provenance.join(" + ") : (isArxiv ? "arXiv" : (paper.source || "OpenAlex"))}</span>
          </div>

          {typeof paper.relevance_score === "number" && (
            <div className="bg-black text-[#00FF00] border-2 border-black font-mono font-black text-[10px] px-2 py-0.5 uppercase shadow-[2px_2px_0_#000000]">
              MATCH {Math.round(paper.relevance_score * 100)}%
            </div>
          )}

          {paper.is_fallback && (
            <div className="bg-[#FF9900] text-black border-2 border-black font-mono font-black text-[10px] px-2 py-0.5 uppercase shadow-[2px_2px_0_#000000]">
              DEMO FALLBACK
            </div>
          )}

          {paper.citation_count !== undefined && paper.citation_count !== null && (
            <div className="bg-[#00FF00] text-black border-2 border-black font-mono font-black text-xs px-2.5 py-0.5 inline-flex items-center gap-1.5 shadow-[2px_2px_0_#000000]">
              <Award className="w-3.5 h-3.5" aria-hidden="true" />
              <span>{paper.citation_count.toLocaleString()} CITATIONS</span>
            </div>
          )}

          {!isArxiv && (
            <div className="bg-[#00FFFF] text-black border-2 border-black font-mono font-black text-[10px] px-2 py-0.5 uppercase shadow-[2px_2px_0_#000000] inline-flex items-center gap-1">
              <BookmarkCheck className="w-3 h-3" aria-hidden="true" />
              <span>PEER REVIEWED</span>
            </div>
          )}
        </div>

        <div className="flex items-center gap-1.5 flex-wrap">
          <button
            type="button"
            onClick={handleCopyCitation}
            aria-label={`Copy BibTeX citation for ${paper.title}`}
            className="bg-black text-white hover:bg-white hover:text-black text-[11px] font-mono font-black uppercase px-2 py-1 border-2 border-black shadow-[2px_2px_0_#000000] inline-flex items-center gap-1 cursor-pointer"
          >
            {copiedCite ? (
              <>
                <Check className="w-3 h-3 text-[#00FF00]" aria-hidden="true" />
                <span className="text-[#00FF00]">COPIED</span>
              </>
            ) : (
              <>
                <Copy className="w-3 h-3 text-yellow-300" aria-hidden="true" />
                <span>CITE</span>
              </>
            )}
          </button>

          {paper.doi && isSafeUrl(paper.doi.startsWith("http") ? paper.doi : `https://doi.org/${paper.doi}`) && (
            <a
              href={paper.doi.startsWith("http") ? paper.doi : `https://doi.org/${paper.doi}`}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={`Open DOI link for ${paper.title}`}
              className="bg-white text-black text-[11px] font-black uppercase px-2 py-1 border-2 border-black shadow-[2px_2px_0_#000000] hover:bg-[#FF00FF] inline-flex items-center gap-1"
            >
              <span>DOI</span>
              <ExternalLink className="w-3 h-3" aria-hidden="true" />
            </a>
          )}

          {isSafeUrl(paper.pdf_url) && (
            <a
              href={paper.pdf_url}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={`Open verified PDF for ${paper.title}`}
              className="button button--blue text-[11px] font-black uppercase px-2.5 py-1 border-2 border-black shadow-[2px_2px_0_#000000] inline-flex items-center gap-1 cursor-pointer"
            >
              <FileText className="w-3 h-3" aria-hidden="true" />
              <span>PDF</span>
              <ExternalLink className="w-2.5 h-2.5" aria-hidden="true" />
            </a>
          )}
        </div>
      </div>

      {/* Crisp Readable Card Body */}
      <div className="p-4 flex-1 flex flex-col justify-between">
        <div>
          <h4 className="text-black font-black text-base leading-snug">
            {paper.title}
          </h4>

          <div className="flex flex-wrap items-center gap-3 text-xs font-mono font-bold uppercase text-slate-700 mt-2">
            <div className="flex items-center gap-1.5">
              <Users className="w-3.5 h-3.5" aria-hidden="true" />
              <span>
                {paper.authors.slice(0, 3).join(", ")}
                {paper.authors.length > 3 ? " ET AL." : ""}
              </span>
            </div>
            {paper.published && (
              <div className="flex items-center gap-1.5">
                <Calendar className="w-3.5 h-3.5" aria-hidden="true" />
                <span>{paper.published}</span>
              </div>
            )}
          </div>

          <p className="text-xs font-medium text-slate-800 mt-3 leading-relaxed bg-slate-50 p-3 border-2 border-black">
            {paper.summary}
          </p>

          {paper.ranking_reasons && paper.ranking_reasons.length > 0 && (
            <div className="flex flex-wrap gap-1.5 mt-2.5">
              {paper.ranking_reasons.slice(0, 4).map((reason, idx) => (
                <span
                  key={idx}
                  className="bg-slate-100 text-black text-[10px] font-mono font-bold px-1.5 py-0.5 border border-black"
                >
                  {reason}
                </span>
              ))}
            </div>
          )}
        </div>

        {onAnalyzePdf && isSafeUrl(paper.pdf_url) && (
          <div className="mt-3 pt-2.5 border-t-2 border-black/15">
            <button
              type="button"
              onClick={() => onAnalyzePdf(paper)}
              className="w-full py-1.5 px-3 bg-[#00FFFF] hover:bg-black hover:text-[#00FFFF] text-black border-2 border-black font-mono text-[11px] font-black uppercase shadow-[2px_2px_0_#000000] inline-flex items-center justify-center gap-1.5 cursor-pointer"
            >
              <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
              <span>EXTRACT METHODS &amp; METRICS FROM PDF</span>
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
