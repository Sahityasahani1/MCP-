"use client";

import React, { useState, useEffect, useCallback } from "react";
import Link from "next/link";
import {
  KeyRound,
  ArrowLeft,
  Save,
  Trash2,
  Database,
  Download,
  ShieldCheck,
  CheckCircle2,
  AlertTriangle,
  RefreshCw,
} from "lucide-react";
import { getApiBaseUrl, getAuthHeaders } from "../../lib/sse-client";

interface CredentialMeta {
  provider: string;
  configured: boolean;
  updated_at: number;
}

interface ArtifactMeta {
  filename: string;
  format: string;
  size_bytes: number;
  modified_at: number;
}

const PROVIDERS = [
  { id: "gemini", label: "Google Gemini API Key", placeholder: "AIza..." },
  { id: "groq", label: "Groq Cloud API Key", placeholder: "gsk_..." },
  { id: "kaggle_username", label: "Kaggle Username", placeholder: "your-kaggle-handle" },
  { id: "kaggle_key", label: "Kaggle API Key", placeholder: "kaggle-secret-token" },
  { id: "hf_token", label: "Hugging Face Access Token", placeholder: "hf_..." },
];

export default function SettingsPage() {
  const apiBaseUrl = getApiBaseUrl();
  const [credentials, setCredentials] = useState<Record<string, CredentialMeta>>({});
  const [inputs, setInputs] = useState<Record<string, string>>({});
  const [artifacts, setArtifacts] = useState<ArtifactMeta[]>([]);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [credRes, artRes] = await Promise.all([
        fetch(`${apiBaseUrl}/api/auth/credentials`, { headers: getAuthHeaders(), cache: "no-store" }),
        fetch(`${apiBaseUrl}/api/data/processed`, { headers: getAuthHeaders(), cache: "no-store" }),
      ]);
      if (credRes.ok) {
        const cData = await credRes.json();
        const mapped: Record<string, CredentialMeta> = {};
        for (const item of cData.credentials || []) {
          mapped[item.provider] = item;
        }
        setCredentials(mapped);
      }
      if (artRes.ok) {
        const aData = await artRes.json();
        setArtifacts(aData.files || []);
      }
    } catch (e: any) {
      setErrorMsg(e.message || "Failed to load account settings.");
    } finally {
      setLoading(false);
    }
  }, [apiBaseUrl]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleSaveCredential = async (providerId: string) => {
    const val = (inputs[providerId] || "").trim();
    if (!val) return;
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await fetch(`${apiBaseUrl}/api/auth/credentials`, {
        method: "PUT",
        headers: { "Content-Type": "application/json", ...getAuthHeaders() },
        body: JSON.stringify({ provider: providerId, api_key: val }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Save failed");
      setInputs((prev) => ({ ...prev, [providerId]: "" }));
      setStatusMsg(`Saved key for ${providerId.toUpperCase()}.`);
      await loadData();
    } catch (e: any) {
      setErrorMsg(e.message);
    }
  };

  const handleDeleteCredential = async (providerId: string) => {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await fetch(`${apiBaseUrl}/api/auth/credentials/${encodeURIComponent(providerId)}`, {
        method: "DELETE",
        headers: getAuthHeaders(),
      });
      if (res.ok) {
        setStatusMsg(`Removed credential for ${providerId.toUpperCase()}.`);
        await loadData();
      }
    } catch (e: any) {
      setErrorMsg(e.message);
    }
  };

  const handleTicketDownload = async (filename: string) => {
    try {
      const res = await fetch(`${apiBaseUrl}/api/data/download-ticket/${encodeURIComponent(filename)}`, {
        method: "POST",
        headers: getAuthHeaders(),
      });
      if (res.ok) {
        const t = await res.json();
        const a = document.createElement("a");
        a.href = `${apiBaseUrl}${t.download_url}`;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
      }
    } catch (e: any) {
      setErrorMsg(e.message);
    }
  };

  const handleDeleteArtifact = async (filename: string) => {
    try {
      const res = await fetch(`${apiBaseUrl}/api/data/processed/${encodeURIComponent(filename)}`, {
        method: "DELETE",
        headers: getAuthHeaders(),
      });
      if (res.ok) {
        setStatusMsg(`Removed ${filename}.`);
        await loadData();
      }
    } catch (e: any) {
      setErrorMsg(e.message);
    }
  };

  return (
    <div className="min-h-screen bg-white text-black p-4 md:p-8 font-sans">
      <header className="max-w-5xl mx-auto flex items-center justify-between pb-6 border-b-4 border-black mb-8">
        <div className="flex items-center gap-3">
          <Link
            href="/"
            className="p-2.5 bg-white text-black border-4 border-black shadow-[4px_4px_0_#000000] font-mono text-xs font-black uppercase hover:bg-[#FFFF00] flex items-center gap-2"
          >
            <ArrowLeft className="w-4 h-4" /> WORKSPACE
          </Link>
          <div className="p-2.5 bg-[#00FFFF] text-black border-4 border-black shadow-[4px_4px_0_#000000]">
            <KeyRound className="w-6 h-6" />
          </div>
          <div>
            <h1 className="text-xl md:text-2xl font-black uppercase tracking-tight">
              ACCOUNT SETTINGS &amp; FILES
            </h1>
            <p className="font-mono text-xs font-bold text-slate-600 uppercase">
              Manage your personal API keys and downloaded datasets
            </p>
          </div>
        </div>
        <button
          onClick={loadData}
          className="p-2 bg-white border-4 border-black shadow-[4px_4px_0_#000000] hover:bg-[#FFFF00] cursor-pointer"
          title="Refresh"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
        </button>
      </header>

      <main className="max-w-5xl mx-auto space-y-8">
        {statusMsg && (
          <div className="p-3 bg-[#00FF00] border-4 border-black shadow-[4px_4px_0_#000000] font-mono text-xs font-black flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 shrink-0" />
            <span>{statusMsg}</span>
          </div>
        )}
        {errorMsg && (
          <div className="p-3 bg-[#FF0000] text-white border-4 border-black shadow-[4px_4px_0_#000000] font-mono text-xs font-black flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0 text-[#FFFF00]" />
            <span>{errorMsg}</span>
          </div>
        )}

        {/* Section 1: Encrypted BYOK Keys */}
        <section className="border-4 border-black p-6 bg-white shadow-[8px_8px_0_#000000]">
          <div className="flex items-center gap-2 pb-3 border-b-4 border-black mb-4">
            <ShieldCheck className="w-5 h-5" />
            <h2 className="font-mono text-sm font-black uppercase">
              PERSONAL API KEYS (BYOK)
            </h2>
          </div>
          <p className="font-mono text-[11px] font-bold text-slate-600 mb-4">
            Keys are encrypted at rest and scoped to your account. Add your own Gemini or Groq key to use the assistant in BYOK deployments.
          </p>

          <div className="space-y-4">
            {PROVIDERS.map((prov) => {
              const saved = credentials[prov.id];
              return (
                <div key={prov.id} className="p-3 border-3 border-black bg-slate-50 flex flex-col sm:flex-row sm:items-center gap-3">
                  <div className="sm:w-64">
                    <div className="font-mono text-xs font-black uppercase">{prov.label}</div>
                    <div className="font-mono text-[10px] font-bold mt-0.5">
                      {saved ? (
                        <span className="bg-[#00FF00] px-1.5 py-0.5 border border-black">SAVED</span>
                      ) : (
                        <span className="text-slate-500">NOT CONFIGURED — ADD YOUR KEY</span>
                      )}
                    </div>
                  </div>
                  <input
                    type="password"
                    value={inputs[prov.id] || ""}
                    onChange={(e) => setInputs((prev) => ({ ...prev, [prov.id]: e.target.value }))}
                    placeholder={prov.placeholder}
                    className="flex-1 p-2 border-2 border-black font-mono text-xs font-bold bg-white"
                  />
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => handleSaveCredential(prov.id)}
                      className="px-3 py-2 bg-[#FFFF00] border-2 border-black font-mono text-xs font-black uppercase hover:bg-black hover:text-[#FFFF00] inline-flex items-center gap-1 cursor-pointer"
                    >
                      <Save className="w-3.5 h-3.5" /> SAVE
                    </button>
                    {saved && (
                      <button
                        onClick={() => handleDeleteCredential(prov.id)}
                        className="px-2.5 py-2 bg-[#FF0000] text-white border-2 border-black font-mono text-xs font-black uppercase hover:bg-black cursor-pointer"
                        title="Delete credential"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </section>

        {/* Section 2: Processed Dataset Artifacts */}
        <section className="border-4 border-black p-6 bg-white shadow-[8px_8px_0_#000000]">
          <div className="flex items-center justify-between pb-3 border-b-4 border-black mb-4">
            <div className="flex items-center gap-2">
              <Database className="w-5 h-5" />
              <h2 className="font-mono text-sm font-black uppercase">
                YOUR PREPARED DATASETS ({artifacts.length})
              </h2>
            </div>
          </div>

          {artifacts.length === 0 ? (
            <div className="p-6 border-2 border-dashed border-black text-center font-mono text-xs text-slate-600 uppercase">
              No prepared datasets yet. Upload or clean a dataset in chat to see it here.
            </div>
          ) : (
            <div className="overflow-x-auto border-4 border-black">
              <table className="w-full text-left font-mono text-xs border-collapse">
                <thead>
                  <tr className="bg-black text-white">
                    <th className="p-2.5 border-r border-slate-700">FILENAME</th>
                    <th className="p-2.5 border-r border-slate-700">FORMAT</th>
                    <th className="p-2.5 border-r border-slate-700">SIZE</th>
                    <th className="p-2.5">ACTIONS</th>
                  </tr>
                </thead>
                <tbody>
                  {artifacts.map((art) => (
                    <tr key={art.filename} className="border-b-2 border-black hover:bg-[#FFFF00]/10">
                      <td className="p-2.5 font-bold border-r border-black">{art.filename}</td>
                      <td className="p-2.5 border-r border-black">{art.format}</td>
                      <td className="p-2.5 border-r border-black">{(art.size_bytes / 1024).toFixed(1)} KB</td>
                      <td className="p-2.5 flex items-center gap-2">
                        <button
                          onClick={() => handleTicketDownload(art.filename)}
                          className="px-2 py-1 bg-[#00FF00] border border-black font-black text-[10px] inline-flex items-center gap-1 cursor-pointer"
                        >
                          <Download className="w-3 h-3" /> DOWNLOAD
                        </button>
                        <button
                          onClick={() => handleDeleteArtifact(art.filename)}
                          className="px-2 py-1 bg-[#FF0000] text-white border border-black font-black text-[10px] inline-flex items-center gap-1 cursor-pointer"
                        >
                          <Trash2 className="w-3 h-3" /> DELETE
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
