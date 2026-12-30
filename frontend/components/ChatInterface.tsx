"use client";

import React, { useState, useRef, useEffect } from "react";
import Link from "next/link";
import {
  Send,
  Sparkles,
  Brain,
  Cpu,
  Database,
  Square,
  AlertTriangle,
  X,
  Flame,
  History,
  UploadCloud,
  LogOut,
  LogIn,
  Settings,
  ArrowDown,
  CheckCircle2,
} from "lucide-react";
import { consumeSSEStream, getApiBaseUrl, getAuthHeaders } from "../lib/sse-client";
import { PaperCard } from "./PaperCard";
import { DatasetCard } from "./DatasetCard";
import { ApprovalPrompt } from "./ApprovalPrompt";
import { DataPreviewTable } from "./DataPreviewTable";
import { SessionSidebar } from "./SessionSidebar";
import { DossierExport } from "./DossierExport";
import { FileUploadModal } from "./FileUploadModal";
import { MarkdownRenderer } from "./MarkdownRenderer";

interface Message {
  id: string;
  role: "user" | "assistant" | "system";
  content?: string;
  thoughts?: string[];
  papers?: any[];
  datasets?: any[];
  paperInsights?: any[];
  sourceStatuses?: any[];
  sourceWarnings?: string[];
  degraded?: boolean;
  approvalRequest?: any;
  pipelineResult?: any;
}

const STARTER_PRESETS = [
  {
    label: "🔍 Fraud Detection Research",
    prompt:
      "Find state-of-the-art papers on Graph Neural Networks for financial fraud detection and locate a verified benchmark dataset.",
    tag: "PAPERS + DATA",
    tagColor: "bg-[#FFFF00]",
  },
  {
    label: "📊 Customer Churn Analysis",
    prompt:
      "Search for a telecom customer churn dataset and run the automated data cleaning and baseline model pipeline.",
    tag: "CLEAN + MODEL",
    tagColor: "bg-[#00FF00]",
  },
  {
    label: "⚡ Vision & Multimodal AI",
    prompt:
      "Survey recent high-citation papers on Vision Transformers and Multi-Modal Foundation Models with free downloadable PDFs.",
    tag: "LITERATURE REVIEW",
    tagColor: "bg-[#00FFFF]",
  },
  {
    label: "🧹 Prepare Fraud Dataset",
    prompt:
      "Download the credit card fraud dataset, clean missing values and extreme outliers, split into training and testing sets, and train a quick baseline model.",
    tag: "DATA PREP",
    tagColor: "bg-[#FF00FF]",
  },
];

function toFriendlyError(raw: string): string {
  const lower = (raw || "").toLowerCase();
  if (lower.includes("api key") || lower.includes("byok")) {
    return raw;
  }
  if (lower.includes("401") || lower.includes("unauthorized") || lower.includes("token")) {
    return "Your session expired. Please sign in again to continue.";
  }
  if (lower.includes("quota") || lower.includes("rate limit") || lower.includes("429")) {
    return "The AI assistant is temporarily busy. Please try again in a few seconds.";
  }
  if (lower.includes("network") || lower.includes("failed to fetch") || lower.includes("connection")) {
    return "Could not connect to the workspace server. Please make sure it is running and try again.";
  }
  if (lower.includes("{") || lower.includes("api") || lower.includes("404") || lower.includes("500") || lower.length > 140) {
    return "Something went wrong while processing your request. Please try again.";
  }
  return raw;
}

export const ChatInterface: React.FC = () => {
  const [messages, setMessages] = useState<Message[]>([
    {
      id: "welcome",
      role: "assistant",
      content:
        "Welcome to **AMRA**. Ask a research question to discover peer-reviewed papers and datasets, or upload a spreadsheet to clean data and train a quick baseline model.",
    },
  ]);
  const [input, setInput] = useState("");
  const [provider, setProvider] = useState<"gemini" | "groq">("gemini");
  const [configuredProviders, setConfiguredProviders] = useState<Record<string, boolean>>({});
  const [isStreaming, setIsStreaming] = useState(false);
  const [currentThought, setCurrentThought] = useState<string | null>(null);
  const [activeError, setActiveError] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [isUploadModalOpen, setIsUploadModalOpen] = useState(false);
  const [paperSourceFilter, setPaperSourceFilter] = useState<"ALL" | "ARXIV" | "OPENALEX">("ALL");
  const [paperSort, setPaperSort] = useState<"citations" | "recent">("citations");
  const [showJumpToLatest, setShowJumpToLatest] = useState(false);
  const [toast, setToast] = useState<{ msg: string; isError?: boolean } | null>(null);

  const showToast = (msg: string, isError: boolean = false) => {
    setToast({ msg, isError });
    setTimeout(() => setToast(null), 3500);
  };

  const [sessionId, setSessionId] = useState<string>(() => {
    if (typeof window !== "undefined") {
      const stored = localStorage.getItem("amra_active_session");
      if (stored) return stored;
    }
    return `sess_${Math.random().toString(36).substring(2, 10)}`;
  });

  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const abortControllerRef = useRef<AbortController | null>(null);
  const apiBaseUrl = getApiBaseUrl();
  const [currentUser, setCurrentUser] = useState<any | null>(null);

  useEffect(() => {
    const fetchCurrentUser = async () => {
      try {
        const res = await fetch(`${apiBaseUrl}/api/auth/me`, {
          headers: getAuthHeaders(),
        });
        if (res.ok) {
          const data = await res.json();
          setCurrentUser(data.user);
        } else {
          if (res.status === 401 && typeof window !== "undefined") {
            localStorage.removeItem("amra_auth_token");
          }
          setCurrentUser(null);
        }
      } catch {
        setCurrentUser(null);
      }
    };
    fetchCurrentUser();
  }, [apiBaseUrl]);

  useEffect(() => {
    const fetchConfiguredProviders = async () => {
      try {
        const res = await fetch(`${apiBaseUrl}/api/auth/credentials`, {
          headers: getAuthHeaders(),
          cache: "no-store",
        });
        if (!res.ok) {
          setConfiguredProviders({});
          return;
        }
        const data = await res.json();
        const map: Record<string, boolean> = {};
        for (const item of data.credentials || []) {
          map[item.provider] = Boolean(item.configured);
        }
        setConfiguredProviders(map);
        setProvider((prev) => (map[prev] ? prev : map.groq ? "groq" : map.gemini ? "gemini" : prev));
      } catch {
        setConfiguredProviders({});
      }
    };
    fetchConfiguredProviders();
  }, [apiBaseUrl, currentUser?.id]);

  const handleSignOut = () => {
    if (typeof window !== "undefined") {
      localStorage.removeItem("amra_auth_token");
    }
    setCurrentUser(null);
    setConfiguredProviders({});
    handleNewSession();
    showToast("Signed out cleanly.");
  };

  useEffect(() => {
    if (typeof window !== "undefined") {
      localStorage.setItem("amra_active_session", sessionId);
    }
  }, [sessionId]);

  const handleScroll = () => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    setShowJumpToLatest(distFromBottom > 160);
  };

  useEffect(() => {
    const el = scrollContainerRef.current;
    if (!el) {
      messagesEndRef.current?.scrollIntoView({ behavior: "auto" });
      return;
    }
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (distFromBottom < 160) {
      messagesEndRef.current?.scrollIntoView({ behavior: "auto" });
    }
  }, [messages, currentThought]);

  // Dynamic Browser Tab Title Indicator
  useEffect(() => {
    if (typeof document === "undefined") return;
    if (isStreaming) {
      document.title = "(⚡ Reasoning...) AMRA // ML Agent";
    } else if (messages.length > 1) {
      document.title = "(✓ Ready) AMRA // ML Agent";
      const timer = setTimeout(() => {
        document.title = "AMRA // Autonomous ML Research Agent";
      }, 5000);
      return () => clearTimeout(timer);
    } else {
      document.title = "AMRA // Autonomous ML Research Agent";
    }
  }, [isStreaming, messages.length]);

  // Global Developer Hotkeys (Ctrl+K to focus input, Ctrl+U to upload, Esc to close/stop)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        inputRef.current?.focus();
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "u") {
        e.preventDefault();
        setIsUploadModalOpen((prev) => !prev);
      } else if (e.key === "Escape") {
        if (isUploadModalOpen) {
          setIsUploadModalOpen(false);
        } else if (sidebarOpen) {
          setSidebarOpen(false);
        } else if (isStreaming && abortControllerRef.current) {
          handleStopStreaming();
        }
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isUploadModalOpen, sidebarOpen, isStreaming]);

  const loadSession = async (targetSessionId: string) => {
    if (isStreaming) return;
    setActiveError(null);
    setSessionId(targetSessionId);
    try {
      const res = await fetch(`${apiBaseUrl}/api/chat/history/${targetSessionId}`, {
        cache: "no-store",
        headers: getAuthHeaders(),
      });
      if (res.ok) {
        const data = await res.json();
        if (data.messages && data.messages.length > 0) {
          const loaded: Message[] = data.messages.map((m: any, idx: number) => ({
            id: `msg_${targetSessionId}_${idx}`,
            role: m.role,
            content: m.content,
            papers: m.metadata?.papers || [],
            datasets: m.metadata?.datasets || [],
            paperInsights: m.metadata?.paper_insights || [],
            sourceStatuses: m.metadata?.source_statuses || [],
            sourceWarnings: m.metadata?.warnings || [],
            degraded: Boolean(m.metadata?.degraded),
            pipelineResult: m.metadata?.pipelineResult || null,
            costAudit: m.metadata?.costAudit || null,
          }));
          setMessages(loaded);
          setSidebarOpen(false);
          return;
        }
      }
    } catch (e) {
      console.warn("Failed to load session:", e);
    }
    setMessages([
      {
        id: "welcome",
        role: "assistant",
        content: "Loaded research thread. Enter a prompt or select a suggested topic to continue.",
      },
    ]);
    setSidebarOpen(false);
  };

  const handleNewSession = () => {
    if (isStreaming) return;
    const newId = `sess_${Math.random().toString(36).substring(2, 10)}`;
    setSessionId(newId);
    setMessages([
      {
        id: "welcome",
        role: "assistant",
        content: "New research thread initialized. Enter a topic or choose a prompt below.",
      },
    ]);
    setActiveError(null);
    setCurrentThought(null);
    setSidebarOpen(false);
  };

  const executeQuery = async (queryText: string) => {
    if (!queryText.trim() || isStreaming) return;

    setActiveError(null);
    const userMsgId = `user_${Date.now()}`;
    const assistantMsgId = `asst_${Date.now()}`;

    setMessages((prev) => [
      ...prev,
      { id: userMsgId, role: "user", content: queryText },
      { id: assistantMsgId, role: "assistant", thoughts: [], papers: [], datasets: [] },
    ]);

    setIsStreaming(true);
    setCurrentThought("Initializing reasoning loop...");

    const controller = new AbortController();
    abortControllerRef.current = controller;

    await consumeSSEStream(
      `${apiBaseUrl}/api/chat/stream`,
      { message: queryText, session_id: sessionId, provider },
      {
        onThought: (thought) => {
          setCurrentThought(thought);
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId ? { ...m, thoughts: [...(m.thoughts || []), thought] } : m
            )
          );
        },
        onToolResult: (tool, result, meta) => {
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantMsgId) return m;
              const nextStatuses = meta?.source_statuses?.length
                ? [...(m.sourceStatuses || []), ...meta.source_statuses]
                : m.sourceStatuses;
              const nextWarnings = meta?.warnings?.length
                ? Array.from(new Set([...(m.sourceWarnings || []), ...meta.warnings]))
                : m.sourceWarnings;
              const nextDegraded = Boolean(m.degraded || meta?.degraded);
              if (tool === "search_academic_papers" || tool === "search_openalex_papers") {
                return { ...m, papers: result, sourceStatuses: nextStatuses, sourceWarnings: nextWarnings, degraded: nextDegraded };
              }
              if (tool === "find_kaggle_datasets" || tool === "find_huggingface_datasets") {
                return { ...m, datasets: result, sourceStatuses: nextStatuses, sourceWarnings: nextWarnings, degraded: nextDegraded };
              }
              if (tool === "extract_paper_insights") {
                return { ...m, paperInsights: Array.isArray(result) ? result : [], sourceStatuses: nextStatuses, sourceWarnings: nextWarnings, degraded: nextDegraded };
              }
              if (tool === "trigger_data_pipeline") {
                return { ...m, pipelineResult: result };
              }
              return m;
            })
          );
        },
        onHITLRequired: (data) => {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId ? { ...m, approvalRequest: data } : m
            )
          );
        },
        onTextDelta: (content) => {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId ? { ...m, content: (m.content || "") + content } : m
            )
          );
        },
        onComplete: (_sessId, meta) => {
          setIsStreaming(false);
          setCurrentThought(null);
          abortControllerRef.current = null;
          if (meta) {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? {
                      ...m,
                      sourceStatuses: meta.source_statuses || m.sourceStatuses,
                      sourceWarnings: meta.warnings || m.sourceWarnings,
                      degraded: typeof meta.degraded === "boolean" ? meta.degraded : m.degraded,
                      paperInsights: meta.paper_insights || m.paperInsights,
                    }
                  : m
              )
            );
          }
        },
        onError: (err) => {
          setIsStreaming(false);
          setCurrentThought(null);
          abortControllerRef.current = null;
          const cleanErr = toFriendlyError(err);
          setActiveError(cleanErr);
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? { ...m, content: cleanErr }
                : m
            )
          );
        },
      },
      controller.signal
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const query = input.trim();
    if (!query || isStreaming) return;
    setInput("");
    await executeQuery(query);
  };

  const handleStopStreaming = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    setIsStreaming(false);
    setCurrentThought(null);
    setMessages((prev) => [
      ...prev,
      {
        id: `stop_${Date.now()}`,
        role: "system",
        content: "Stream stopped by user.",
      },
    ]);
  };

  const handleUploadSuccess = (datasetId: string, filename: string, previewInfo?: any) => {
    const promptText = `Clean and analyze uploaded dataset ${datasetId} (${filename})`;
    executeQuery(promptText);
  };

  const handleCleanDataset = (datasetId: string) => {
    const promptText = `Clean and analyze dataset ${datasetId}`;
    executeQuery(promptText);
  };

  const handleApprovePipeline = async (token: string, messageId: string, customRecipe?: any) => {
    setActiveError(null);
    setIsStreaming(true);
    setCurrentThought("Preparing and analyzing dataset...");

    const controller = new AbortController();
    abortControllerRef.current = controller;

    await consumeSSEStream(
      `${apiBaseUrl}/api/chat/approve`,
      { approval_token: token, session_id: sessionId, action: "approve", custom_recipe: customRecipe },
      {
        onThought: (t) => setCurrentThought(t),
        onToolResult: (tool, result) => {
          if (tool === "trigger_data_pipeline") {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === messageId
                  ? { ...m, approvalRequest: null, pipelineResult: result }
                  : m
              )
            );
          }
        },
        onTextDelta: (text) => {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === messageId ? { ...m, content: (m.content || "") + "\n\n" + text } : m
            )
          );
        },
        onComplete: () => {
          setIsStreaming(false);
          setCurrentThought(null);
          abortControllerRef.current = null;
        },
        onError: (err) => {
          setIsStreaming(false);
          setCurrentThought(null);
          abortControllerRef.current = null;
          setActiveError(toFriendlyError(err));
        },
      },
      controller.signal
    );
  };

  const handleRejectPipeline = async (token: string, messageId: string) => {
    setActiveError(null);
    setIsStreaming(true);
    setCurrentThought("Cancelling data preparation...");

    const controller = new AbortController();
    abortControllerRef.current = controller;

    await consumeSSEStream(
      `${apiBaseUrl}/api/chat/approve`,
      { approval_token: token, session_id: sessionId, action: "reject" },
      {
        onThought: (t) => setCurrentThought(t),
        onTextDelta: (text) => {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === messageId
                ? { ...m, approvalRequest: null, content: (m.content ? m.content + "\n\n" : "") + text }
                : m
            )
          );
        },
        onComplete: () => {
          setIsStreaming(false);
          setCurrentThought(null);
          abortControllerRef.current = null;
        },
        onError: (err) => {
          setIsStreaming(false);
          setCurrentThought(null);
          abortControllerRef.current = null;
          setMessages((prev) =>
            prev.map((m) => (m.id === messageId ? { ...m, approvalRequest: null } : m))
          );
          setActiveError(toFriendlyError(err));
        },
      },
      controller.signal
    );
  };

  return (
    <div className="flex flex-col h-screen max-w-6xl mx-auto p-4 md:p-6 bg-white text-black font-sans relative">
      {/* Session History Sidebar Drawer */}
      <SessionSidebar
        currentSessionId={sessionId}
        onSelectSession={loadSession}
        onNewSession={handleNewSession}
        onNotify={showToast}
        isOpen={sidebarOpen}
        onToggle={() => setSidebarOpen((prev) => !prev)}
      />

      {/* Floating Toast Feedback */}
      {toast && (
        <div
          role="status"
          className={`fixed bottom-24 right-6 z-50 border-4 border-black px-4 py-2.5 shadow-[6px_6px_0_#000000] font-mono text-xs font-black uppercase flex items-center gap-2 ${
            toast.isError ? "bg-[#FF0000] text-white" : "bg-[#00FF00] text-black"
          }`}
        >
          {toast.isError ? <AlertTriangle className="w-4 h-4 shrink-0" /> : <CheckCircle2 className="w-4 h-4 shrink-0" />}
          <span>{toast.msg}</span>
        </div>
      )}

      {/* Clean End-User Header */}
      <header className="flex flex-wrap items-center justify-between pb-4 border-b-4 border-black gap-3">
        <div className="flex items-center gap-2.5">
          <button
            onClick={() => setSidebarOpen((prev) => !prev)}
            className="p-2.5 bg-white text-black border-4 border-black shadow-[4px_4px_0_#000000] hover:bg-[#FFFF00] flex items-center gap-1.5 font-mono text-xs font-black uppercase cursor-pointer"
            aria-label="Open history"
            title="Saved Threads"
          >
            <History className="w-4 h-4" aria-hidden="true" />
            <span className="hidden sm:inline">HISTORY</span>
          </button>

          <button
            onClick={() => setIsUploadModalOpen(true)}
            className="p-2.5 bg-[#00FF00] text-black border-4 border-black shadow-[4px_4px_0_#000000] hover:bg-black hover:text-[#00FF00] flex items-center gap-1.5 font-mono text-xs font-black uppercase cursor-pointer"
            aria-label="Upload dataset"
            title="Upload Dataset"
          >
            <UploadCloud className="w-4 h-4" aria-hidden="true" />
            <span>UPLOAD DATA</span>
          </button>

          <div className="flex items-center gap-2.5 ml-1">
            <div className="p-2 bg-[#FFFF00] text-black border-4 border-black shadow-[4px_4px_0_#000000]">
              <Brain className="w-6 h-6" aria-hidden="true" />
            </div>
            <div>
              <h1 className="text-lg md:text-xl font-black uppercase tracking-tight text-black">
                AMRA
              </h1>
              <p className="text-[11px] font-bold text-slate-600 hidden sm:block">
                Research &amp; Data Assistant
              </p>
            </div>
          </div>
        </div>

        {/* Account & Settings Actions */}
        <div className="flex items-center gap-2.5">
          <Link
            href="/settings"
            className="p-2.5 bg-white text-black border-4 border-black shadow-[4px_4px_0_#000000] hover:bg-[#00FFFF] text-black flex items-center gap-1.5 font-mono text-xs font-black uppercase cursor-pointer"
            aria-label="Workspace settings and saved data"
            title="Settings & Saved Datasets"
          >
            <Settings className="w-4 h-4" aria-hidden="true" />
            <span className="hidden sm:inline">SETTINGS</span>
          </Link>

          {/* User Profile Pill or Sign In Button */}
          {currentUser && currentUser.id !== "usr_default_dev" ? (
            <div className="flex items-center gap-2 border-4 border-black bg-white p-1.5 shadow-[4px_4px_0_#000000]">
              <div className="flex items-center gap-1.5 px-1">
                {currentUser.avatar_url ? (
                  <img
                    src={currentUser.avatar_url}
                    alt={currentUser.full_name}
                    className="w-6 h-6 border-2 border-black bg-[#FFFF00] object-cover"
                  />
                ) : (
                  <div className="w-6 h-6 border-2 border-black bg-[#00FFFF] flex items-center justify-center font-mono font-black text-[10px]">
                    {currentUser.full_name?.charAt(0) || "U"}
                  </div>
                )}
                <span className="font-mono text-[11px] font-black uppercase text-black max-w-[120px] truncate">
                  {currentUser.full_name}
                </span>
              </div>
              <button
                onClick={handleSignOut}
                className="p-1.5 bg-[#FF0000] text-white border-2 border-black hover:bg-black hover:text-[#FF0000] cursor-pointer"
                title="Sign Out"
                aria-label="Sign Out"
              >
                <LogOut className="w-3.5 h-3.5" />
              </button>
            </div>
          ) : (
            <Link
              href="/login"
              className="px-3.5 py-2.5 bg-[#00FF00] text-black border-4 border-black shadow-[4px_4px_0_#000000] hover:bg-black hover:text-[#00FF00] font-mono text-xs font-black uppercase flex items-center gap-1.5 cursor-pointer"
            >
              <LogIn className="w-4 h-4" />
              <span>SIGN IN</span>
            </Link>
          )}
        </div>
      </header>

      {/* Dismissible Error Alert Banner */}
      {activeError && (
        <div
          role="alert"
          className="mt-4 p-3 bg-[#FF0000] text-black border-4 border-black shadow-[6px_6px_0_#000000] flex items-center justify-between gap-3 font-mono text-xs font-black uppercase"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="w-5 h-5 text-[#FFFF00] shrink-0" aria-hidden="true" />
            <span>ERROR: {activeError}</span>
          </div>
          <button
            onClick={() => setActiveError(null)}
            className="p-1 bg-white text-black border-2 border-black hover:bg-black hover:text-white cursor-pointer"
            aria-label="Dismiss error"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {/* Message Stream (Smart Non-Hijacking Scroll) */}
      <div
        ref={scrollContainerRef}
        onScroll={handleScroll}
        className="flex-1 overflow-y-auto my-4 space-y-5 pr-1 relative"
      >
        {messages.map((msg) => {
          const rawPapers = msg.papers || [];
          const filteredPapers = rawPapers
            .filter((p: any) => {
              if (paperSourceFilter === "ALL") return true;
              return (p.source || "arXiv").toUpperCase() === paperSourceFilter;
            })
            .sort((a: any, b: any) => {
              if (paperSort === "citations") return (b.citation_count || 0) - (a.citation_count || 0);
              return (b.published || "").localeCompare(a.published || "");
            });

          return (
          <div
            key={msg.id}
            className={`flex flex-col ${
              msg.role === "user"
                ? "items-end"
                : msg.role === "system"
                ? "items-center"
                : "items-start"
            }`}
          >
            {/* System Notification */}
            {msg.role === "system" ? (
              <div className="bg-[#FFFF00] text-black border-3 border-black px-4 py-2 font-mono text-xs font-black uppercase shadow-[4px_4px_0_#000000] inline-flex items-center gap-2 my-2">
                <AlertTriangle className="w-4 h-4" aria-hidden="true" />
                <span>{msg.content}</span>
              </div>
            ) : msg.role === "user" ? (
              /* User Message */
              <div className="bg-[#0000FF] text-white border-4 border-black p-4 shadow-[6px_6px_0_#000000] max-w-2xl font-bold text-sm leading-relaxed">
                <div className="mono text-[10px] uppercase tracking-widest text-[#FFFF00] mb-1 font-black">
                  YOU
                </div>
                {msg.content}
              </div>
            ) : (
              /* Assistant Message */
              <div className="w-full max-w-5xl bg-white border-4 border-black p-5 md:p-6 shadow-[8px_8px_0_#000000] text-black">
                <div className="mb-3">
                  <span className="mono text-[10px] uppercase tracking-widest text-black bg-[#FFFF00] border-2 border-black px-2 py-0.5 inline-block font-black shadow-[2px_2px_0_#000000]">
                    AMRA
                  </span>
                </div>

                {/* Rendered Markdown Content */}
                {msg.content && <MarkdownRenderer content={msg.content} />}

                {/* Source Degradation & Telemetry Warning Banner */}
                {(msg.degraded || (msg.sourceWarnings && msg.sourceWarnings.length > 0)) && (
                  <div className="mt-3 bg-[#FFFF00] border-2 border-black p-3 text-xs font-mono text-black shadow-[3px_3px_0_#000000]">
                    <div className="font-black uppercase flex items-center gap-1.5">
                      <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>SOURCE STATUS NOTICE</span>
                    </div>
                    {msg.sourceWarnings && msg.sourceWarnings.length > 0 && (
                      <ul className="list-disc ml-5 mt-1 space-y-0.5 text-[11px]">
                        {msg.sourceWarnings.map((w, idx) => (
                          <li key={idx}>{w}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}

                {/* arXiv & OpenAlex Papers Cards with Filter/Sort */}
                {rawPapers.length > 0 && (
                  <div className="mt-5 pt-4 border-t-4 border-black">
                    <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                      <h3 className="text-xs font-black uppercase text-black bg-[#FFFF00] border-2 border-black px-2.5 py-1 inline-flex items-center gap-1.5 shadow-[2px_2px_0_#000000]">
                        <Sparkles className="w-4 h-4" aria-hidden="true" />
                        RESEARCH PAPERS ({filteredPapers.length}/{rawPapers.length})
                      </h3>

                      <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px] font-black">
                        {(["ALL", "ARXIV", "OPENALEX"] as const).map((src) => (
                          <button
                            key={src}
                            type="button"
                            onClick={() => setPaperSourceFilter(src)}
                            className={`px-2 py-0.5 border-2 border-black uppercase cursor-pointer ${
                              paperSourceFilter === src ? "bg-black text-white" : "bg-white hover:bg-[#FFFF00]"
                            }`}
                          >
                            {src}
                          </button>
                        ))}
                        <select
                          aria-label="Sort papers"
                          value={paperSort}
                          onChange={(e) => setPaperSort(e.target.value as "citations" | "recent")}
                          className="border-2 border-black bg-white px-2 py-0.5 font-mono text-[10px] font-black uppercase cursor-pointer"
                        >
                          <option value="citations">SORT: CITATIONS</option>
                          <option value="recent">SORT: NEWEST</option>
                        </select>
                      </div>
                    </div>
                    <div className="grid-brut">
                      {filteredPapers.map((p: any) => (
                        <PaperCard
                          key={p.id}
                          paper={p}
                          onAnalyzePdf={(paper) =>
                            executeQuery(`Extract and analyze methodology, datasets, and metrics from ${paper.pdf_url}`)
                          }
                        />
                      ))}
                    </div>
                  </div>
                )}

                {/* Kaggle & HF Dataset Cards */}
                {msg.datasets && msg.datasets.length > 0 && (
                  <div className="mt-5 pt-4 border-t-4 border-black">
                    <h3 className="text-xs font-black uppercase text-black bg-[#00FF00] border-2 border-black px-2.5 py-1 inline-flex items-center gap-1.5 shadow-[2px_2px_0_#000000] mb-3">
                      <Database className="w-4 h-4" aria-hidden="true" />
                      DATASETS ({msg.datasets.length})
                    </h3>
                    <div className="grid-brut">
                      {msg.datasets.map((d: any) => (
                        <DatasetCard
                          key={d.dataset_id}
                          dataset={d}
                          onClean={handleCleanDataset}
                        />
                      ))}
                    </div>
                  </div>
                )}

                {/* Structured PaperInsight Comparison Cards */}
                {msg.paperInsights && msg.paperInsights.length > 0 && (
                  <div className="mt-5 pt-4 border-t-4 border-black">
                    <h3 className="text-xs font-black uppercase text-black bg-[#00FFFF] border-2 border-black px-2.5 py-1 inline-flex items-center gap-1.5 shadow-[2px_2px_0_#000000] mb-3">
                      <Brain className="w-4 h-4" aria-hidden="true" />
                      PAPER METHOD &amp; METRICS COMPARISON ({msg.paperInsights.length})
                    </h3>
                    <div className="grid-brut">
                      {msg.paperInsights.map((pi: any, idx: number) => (
                        <div key={idx} className="bg-slate-50 border-4 border-black p-4 shadow-[4px_4px_0_#000000] text-xs space-y-2">
                          <div className="flex items-center justify-between gap-2 border-b-2 border-black pb-2">
                            <span className="font-black uppercase text-black truncate">
                              {pi.title || pi.paper_id || "Paper Analysis"}
                            </span>
                            <span className="bg-black text-[#00FF00] font-mono text-[10px] font-black px-2 py-0.5 uppercase">
                              {pi.extraction_method || "pypdf"}
                            </span>
                          </div>
                          {pi.problem && <div><span className="font-mono font-black uppercase">Problem:</span> {pi.problem}</div>}
                          {pi.method && <div><span className="font-mono font-black uppercase">Method:</span> {pi.method}</div>}
                          {pi.dataset && <div><span className="font-mono font-black uppercase">Dataset:</span> {pi.dataset}</div>}
                          {pi.metrics && <div><span className="font-mono font-black uppercase">Metrics:</span> {pi.metrics}</div>}
                          {pi.results && <div><span className="font-mono font-black uppercase">Results:</span> {pi.results}</div>}
                          {pi.limitations && <div><span className="font-mono font-black uppercase">Limitations:</span> {pi.limitations}</div>}
                          {pi.excerpts && pi.excerpts.length > 0 && (
                            <div className="pt-2 border-t border-black/20 space-y-1.5">
                              <div className="font-mono font-black uppercase text-[10px]">CITED PASSAGES</div>
                              {pi.excerpts.slice(0, 3).map((ex: any, eIdx: number) => (
                                <div key={eIdx} className="bg-white border border-black p-2 text-[11px]">
                                  <span className="bg-[#FFFF00] border border-black font-mono font-black text-[10px] px-1.5 py-0.5 mr-1.5">
                                    p.{ex.page} · {ex.section}
                                  </span>
                                  <span>{ex.text}</span>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* HITL Action Card */}
                {msg.approvalRequest && (
                  <ApprovalPrompt
                    data={msg.approvalRequest}
                    onApprove={(tok, customRecipe) => handleApprovePipeline(tok, msg.id, customRecipe)}
                    onReject={() => handleRejectPipeline(msg.approvalRequest.approval_token, msg.id)}
                    isLoading={isStreaming}
                  />
                )}

                {/* Data Preview Table */}
                {msg.pipelineResult && (
                  <DataPreviewTable data={msg.pipelineResult} />
                )}

                {/* Research Dossier Export Bar */}
                <DossierExport
                  sessionId={sessionId}
                  papers={msg.papers}
                  datasets={msg.datasets}
                  pipelineResult={msg.pipelineResult}
                />
              </div>
            )}
          </div>
          );
        })}

        {/* Live Thought Indicator */}
        {currentThought && (
          <div
            role="status"
            aria-live="polite"
            className="flex items-center gap-3 text-xs font-mono font-black uppercase text-black bg-[#FFFF00] border-4 border-black px-4 py-3 shadow-[6px_6px_0_#000000]"
          >
            <Cpu className="w-5 h-5 text-black shrink-0 animate-pulse" aria-hidden="true" />
            <span>{currentThought}</span>
          </div>
        )}
        <div ref={messagesEndRef} />
      </div>

      {/* Floating Jump to Latest button when user scrolls up */}
      {showJumpToLatest && (
        <div className="flex justify-center mb-2">
          <button
            type="button"
            onClick={() => messagesEndRef.current?.scrollIntoView({ behavior: "smooth" })}
            className="px-3 py-1 bg-black text-[#FFFF00] border-2 border-black font-mono text-[11px] font-black uppercase shadow-[3px_3px_0_#000000] inline-flex items-center gap-1 cursor-pointer hover:bg-[#0000FF] hover:text-white"
          >
            <ArrowDown className="w-3.5 h-3.5" /> JUMP TO LATEST
          </button>
        </div>
      )}

      {/* Starter Suggestion Chips (Available When Idle) */}
      {!isStreaming && messages.length <= 2 && (
        <div className="mb-3">
          <div className="text-[10px] font-mono font-black uppercase text-black mb-1.5 flex items-center gap-1">
            <Flame className="w-3.5 h-3.5 text-[#FF0000]" aria-hidden="true" />
            <span>SUGGESTED PROMPTS:</span>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            {STARTER_PRESETS.map((preset, idx) => (
              <button
                key={idx}
                type="button"
                onClick={() => executeQuery(preset.prompt)}
                className="text-left bg-white text-black border-3 border-black p-2.5 shadow-[3px_3px_0_#000000] hover:bg-[#FFFF00] hover:translate-x-0.5 hover:translate-y-0.5 hover:shadow-[1px_1px_0_#000000] transition-none cursor-pointer flex flex-col justify-between group"
              >
                <div className="flex items-center justify-between gap-1 mb-1">
                  <span className="font-black text-xs uppercase group-hover:underline">
                    {preset.label}
                  </span>
                  <span
                    className={`font-mono text-[9px] font-black px-1.5 py-0.2 border border-black ${preset.tagColor}`}
                  >
                    {preset.tag}
                  </span>
                </div>
                <p className="text-[11px] font-bold text-black/80 line-clamp-2">
                  {preset.prompt}
                </p>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* BYOK Provider Selector */}
      <div className="flex flex-wrap items-center justify-between gap-2 pt-3 border-t-4 border-black">
        <div className="flex items-center gap-2">
          <span className="font-mono text-[10px] font-black uppercase text-black">
            LLM PROVIDER (YOUR API KEY):
          </span>
          {(["gemini", "groq"] as const).map((prov) => (
            <button
              key={prov}
              type="button"
              onClick={() => setProvider(prov)}
              disabled={isStreaming}
              aria-pressed={provider === prov}
              className={`px-2.5 py-1.5 border-2 border-black font-mono text-[10px] font-black uppercase shadow-[2px_2px_0_#000000] cursor-pointer disabled:opacity-40 ${
                provider === prov ? "bg-[#00FFFF] text-black" : "bg-white text-black hover:bg-[#FFFF00]"
              }`}
            >
              {prov.toUpperCase()} {configuredProviders[prov] ? "✓" : "!"}
            </button>
          ))}
        </div>
        {!configuredProviders[provider] && (
          <Link
            href="/settings"
            className="font-mono text-[10px] font-black uppercase underline decoration-2 underline-offset-2 hover:bg-[#FFFF00]"
          >
            ADD YOUR {provider.toUpperCase()} API KEY IN SETTINGS
          </Link>
        )}
      </div>

      {/* Brutalist Input Bar with Stream Cancellation */}
      <form onSubmit={handleSubmit} className="flex gap-3 pt-2">
        <input
          ref={inputRef}
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder={
            isStreaming
              ? "Working on your request... click Stop to cancel"
              : "Ask a research question or upload a dataset..."
          }
          disabled={isStreaming}
          aria-label="Research hypothesis prompt"
          className="flex-1 bg-white border-4 border-black px-4 py-3.5 text-sm font-bold text-black placeholder:text-black/60 placeholder:font-bold placeholder:uppercase focus:outline-none focus:bg-[#FFFF00] shadow-[4px_4px_0_#000000] disabled:bg-neutral-100"
        />

        {isStreaming ? (
          <button
            type="button"
            onClick={handleStopStreaming}
            aria-label="Stop generation"
            className="button bg-[#FF0000] text-black hover:bg-black hover:text-white px-6 py-3.5 text-sm font-black uppercase shadow-[4px_4px_0_#000000] flex items-center gap-2 cursor-pointer border-4 border-black"
          >
            <Square className="w-4 h-4 fill-current" aria-hidden="true" />
            <span>STOP</span>
          </button>
        ) : (
          <button
            type="submit"
            disabled={!input.trim()}
            aria-label="Send query"
            className="button button--blue px-6 py-3.5 text-sm font-black uppercase shadow-[4px_4px_0_#000000] flex items-center gap-2 cursor-pointer disabled:opacity-40"
          >
            <span>EXECUTE</span>
            <Send className="w-4 h-4" aria-hidden="true" />
          </button>
        )}
      </form>

      {/* Custom Tabular Dataset Upload Modal */}
      <FileUploadModal
        isOpen={isUploadModalOpen}
        onClose={() => setIsUploadModalOpen(false)}
        onUploadSuccess={handleUploadSuccess}
      />
    </div>
  );
};
