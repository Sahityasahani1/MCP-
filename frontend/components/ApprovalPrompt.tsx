"use client";

import React, { useState } from "react";
import { ShieldAlert, CheckCircle2, XCircle, Terminal, Cpu, SlidersHorizontal, ChevronDown, ChevronUp } from "lucide-react";

interface ApprovalPromptProps {
  data: {
    dataset_id: string;
    approval_token: string;
    cleaning_recipe: {
      handle_missing: string;
      drop_duplicates: boolean;
      normalize_headers: boolean;
      export_formats: string[];
      test_size?: number;
      target_column?: string;
      cap_outliers?: boolean;
      available_columns?: string[];
    };
  };
  onApprove: (token: string, customRecipe?: any) => void;
  onReject?: () => void;
  isLoading?: boolean;
}

export const ApprovalPrompt: React.FC<ApprovalPromptProps> = ({
  data,
  onApprove,
  onReject,
  isLoading,
}) => {
  const [showCustomizer, setShowCustomizer] = useState(false);
  const [handleMissing, setHandleMissing] = useState<string>(
    data.cleaning_recipe?.handle_missing || "median_impute"
  );
  const [dropDuplicates, setDropDuplicates] = useState<boolean>(
    data.cleaning_recipe?.drop_duplicates !== false
  );
  const [normalizeHeaders, setNormalizeHeaders] = useState<boolean>(
    data.cleaning_recipe?.normalize_headers !== false
  );
  const [capOutliers, setCapOutliers] = useState<boolean>(
    data.cleaning_recipe?.cap_outliers !== false
  );
  const [testSize, setTestSize] = useState<number>(
    data.cleaning_recipe?.test_size || 0.2
  );
  const [targetColumn, setTargetColumn] = useState<string>(
    data.cleaning_recipe?.target_column || ""
  );

  const handleApproveClick = () => {
    const customRecipe = {
      handle_missing: handleMissing,
      drop_duplicates: dropDuplicates,
      normalize_headers: normalizeHeaders,
      cap_outliers: capOutliers,
      test_size: Number(testSize),
      target_column: targetColumn.trim() ? targetColumn.trim() : null,
    };
    onApprove(data.approval_token, customRecipe);
  };

  return (
    <div className="bg-white text-black border-4 border-black my-4 shadow-[8px_8px_0_#000000]">
      {/* Header Banner */}
      <div className="flex items-center justify-between bg-[#FF0000] text-white px-4 py-2.5 font-mono font-black text-xs md:text-sm border-b-4 border-black uppercase">
        <div className="flex items-center gap-2">
          <ShieldAlert className="w-5 h-5 text-[#FFFF00]" aria-hidden="true" />
          <span>CONFIRM DATA PREPARATION</span>
        </div>
      </div>
      <div className="p-5">

      <div className="flex items-center gap-2 my-2.5 text-xs font-mono font-black text-black">
        <Terminal className="w-4 h-4 shrink-0" aria-hidden="true" />
        <span>DATASET:</span>
        <span className="bg-slate-100 px-2 py-0.5 border border-black">{data.dataset_id.replace(/^local\//, "")}</span>
      </div>

      {/* Recipe Overview Grid */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 my-2.5 text-xs font-mono">
        <div className="p-2 bg-white border-2 border-black shadow-[2px_2px_0_#000000]">
          <span className="block text-slate-500 text-[10px] font-black uppercase">TRAIN / TEST</span>
          <span className="font-black text-black">
            {Math.round((1 - testSize) * 100)}/{Math.round(testSize * 100)} Split
          </span>
        </div>
        <div className="p-2 bg-white border-2 border-black shadow-[2px_2px_0_#000000]">
          <span className="block text-slate-500 text-[10px] font-black uppercase">MISSING VALUES</span>
          <span className="font-black text-black uppercase">
            {handleMissing === "drop" ? "Drop Incomplete" : handleMissing.replace("_impute", " fill")}
          </span>
        </div>
        <div className="p-2 bg-white border-2 border-black shadow-[2px_2px_0_#000000]">
          <span className="block text-slate-500 text-[10px] font-black uppercase">EXTREME VALUES</span>
          <span className="font-black text-black">
            {capOutliers ? "Smooth extremes" : "Keep untouched"}
          </span>
        </div>
        <div className="p-2 bg-white border-2 border-black shadow-[2px_2px_0_#000000]">
          <span className="block text-slate-500 text-[10px] font-black uppercase">GOAL COLUMN</span>
          <span className="font-black text-black truncate block">
            {targetColumn.trim() || "Auto-detect"}
          </span>
        </div>
      </div>

      {/* Collapsible Recipe Customizer Toggle */}
      <div className="my-3">
        <button
          type="button"
          onClick={() => setShowCustomizer(!showCustomizer)}
          className="w-full bg-amber-300 text-black border-2 border-black px-3 py-2 font-mono font-black text-xs uppercase flex items-center justify-between hover:bg-amber-400 shadow-[3px_3px_0_#000000] transition-colors"
        >
          <span className="flex items-center gap-2">
            <SlidersHorizontal className="w-4 h-4" />
            {showCustomizer ? "COLLAPSE RECIPE CUSTOMIZER" : "CUSTOMIZE PIPELINE RECIPE & SPLITS"}
          </span>
          {showCustomizer ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
        </button>

        {showCustomizer && (
          <div className="bg-slate-100 border-3 border-black p-4 mt-2 shadow-[4px_4px_0_#000000] font-mono text-xs space-y-3 animate-in fade-in duration-150">
            {/* Missing Value Strategy */}
            <div>
              <label className="block font-black text-black mb-1">
                HOW TO HANDLE MISSING VALUES:
              </label>
              <select
                value={handleMissing}
                onChange={(e) => setHandleMissing(e.target.value)}
                className="w-full bg-white border-2 border-black p-2 font-bold font-mono text-xs focus:ring-2 focus:ring-black outline-none"
              >
                <option value="median_impute">Fill with middle value (Recommended)</option>
                <option value="mean_impute">Fill with column average</option>
                <option value="mode_impute">Fill with most common value</option>
                <option value="drop">Remove rows that have blank values</option>
              </select>
            </div>

            {/* Train / Test Split Slider */}
            <div>
              <div className="flex justify-between font-black text-black mb-1">
                <span>TRAINING VS TEST DATA SPLIT:</span>
                <span className="bg-black text-white px-1.5 py-0.5">
                  {Math.round((1 - testSize) * 100)}% TRAIN / {Math.round(testSize * 100)}% TEST
                </span>
              </div>
              <input
                type="range"
                min="0.10"
                max="0.40"
                step="0.05"
                value={testSize}
                onChange={(e) => setTestSize(parseFloat(e.target.value))}
                className="w-full accent-black cursor-pointer h-2 bg-slate-300 border border-black"
              />
              <div className="flex justify-between text-[10px] text-slate-600 font-bold mt-0.5">
                <span>90% / 10%</span>
                <span>80% / 20% (Recommended)</span>
                <span>60% / 40%</span>
              </div>
            </div>

            {/* Target Column Override */}
            <div>
              <label className="block font-black text-black mb-1">
                COLUMN TO PREDICT (OPTIONAL):
              </label>
              {data.cleaning_recipe?.available_columns && data.cleaning_recipe.available_columns.length > 0 ? (
                <select
                  value={targetColumn}
                  onChange={(e) => setTargetColumn(e.target.value)}
                  className="w-full bg-white border-2 border-black p-2 font-mono text-xs font-bold outline-none"
                >
                  <option value="">Auto-detect target column</option>
                  {data.cleaning_recipe.available_columns.map((col) => (
                    <option key={col} value={col}>
                      {col}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  type="text"
                  placeholder="Leave blank to auto-detect target column..."
                  value={targetColumn}
                  onChange={(e) => setTargetColumn(e.target.value)}
                  className="w-full bg-white border-2 border-black p-2 font-mono text-xs font-bold outline-none placeholder:text-slate-400"
                />
              )}
            </div>

            {/* Toggle Checkboxes */}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-1 border-t-2 border-black/20">
              <label className="flex items-center gap-2 cursor-pointer font-bold">
                <input
                  type="checkbox"
                  checked={capOutliers}
                  onChange={(e) => setCapOutliers(e.target.checked)}
                  className="w-4 h-4 accent-black border-2 border-black cursor-pointer"
                />
                <span>Smooth out extreme outlier values</span>
              </label>

              <label className="flex items-center gap-2 cursor-pointer font-bold">
                <input
                  type="checkbox"
                  checked={dropDuplicates}
                  onChange={(e) => setDropDuplicates(e.target.checked)}
                  className="w-4 h-4 accent-black border-2 border-black cursor-pointer"
                />
                <span>Remove duplicate rows</span>
              </label>

              <label className="flex items-center gap-2 cursor-pointer font-bold">
                <input
                  type="checkbox"
                  checked={normalizeHeaders}
                  onChange={(e) => setNormalizeHeaders(e.target.checked)}
                  className="w-4 h-4 accent-black border-2 border-black cursor-pointer"
                />
                <span>Standardize column names</span>
              </label>
            </div>
          </div>
        )}
      </div>

      {/* Action Buttons */}
      {isLoading && (
        <div className="mt-3 p-2.5 bg-[#FFFF00]/30 border-2 border-black font-mono text-[11px] font-black uppercase grid grid-cols-2 sm:grid-cols-4 gap-2 text-center">
          <span className="bg-[#00FF00] px-1.5 py-0.5 border border-black">1. LOAD DATA</span>
          <span className="bg-[#00FFFF] px-1.5 py-0.5 border border-black">2. SPLIT TRAIN/TEST</span>
          <span className="bg-white px-1.5 py-0.5 border border-black">3. CLEAN DATA</span>
          <span className="bg-white px-1.5 py-0.5 border border-black">4. TRAIN MODEL</span>
        </div>
      )}

      <div className="flex flex-col sm:flex-row items-center gap-3 mt-4">
        <button
          onClick={handleApproveClick}
          disabled={isLoading}
          aria-label="Start data preparation"
          className="button button--green w-full sm:flex-1 py-3 text-sm font-black uppercase shadow-[4px_4px_0_#000000] inline-flex items-center justify-center gap-2 cursor-pointer disabled:opacity-50"
        >
          {isLoading ? (
            <>
              <Cpu className="w-4 h-4 animate-spin" aria-hidden="true" />
              <span>PREPARING DATASET...</span>
            </>
          ) : (
            <>
              <CheckCircle2 className="w-5 h-5" aria-hidden="true" />
              <span>START DATA PREPARATION</span>
            </>
          )}
        </button>

        {onReject && (
          <button
            onClick={onReject}
            disabled={isLoading}
            aria-label="Cancel data preparation"
            className="button bg-white text-black hover:bg-black hover:text-white w-full sm:w-auto py-3 px-5 text-sm font-black uppercase shadow-[4px_4px_0_#000000] cursor-pointer"
          >
            <XCircle className="w-4 h-4 inline mr-1.5" aria-hidden="true" />
            CANCEL
          </button>
        )}
      </div>
      </div>
    </div>
  );
};
