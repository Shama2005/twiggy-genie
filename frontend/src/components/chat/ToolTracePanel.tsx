"use client";

import { useState } from "react";
import {
  AlertCircle,
  Ban,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  HelpCircle,
  Loader2,
  Wrench,
} from "lucide-react";

import { formatToolStatusLabel } from "@/lib/toolTrace";
import type { ToolTraceEntry, ToolTraceStatus } from "@/lib/types";

interface ToolTracePanelProps {
  entries: ToolTraceEntry[];
  streamWarnings: string[];
}

function statusBadgeClass(status: ToolTraceStatus): string {
  switch (status) {
    case "running":
      return "border-sky-200 bg-sky-50 text-sky-800";
    case "completed":
      return "border-emerald-200 bg-emerald-50 text-emerald-800";
    case "rejected_before_execution":
      return "border-stone-300 bg-stone-100 text-stone-700";
    case "executed_error":
      return "border-red-200 bg-red-50 text-red-800";
    case "outcome_unknown":
      return "border-amber-300 bg-amber-50 text-amber-950";
  }
}

function StatusIcon({ status }: { status: ToolTraceStatus }) {
  switch (status) {
    case "running":
      return <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />;
    case "completed":
      return <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />;
    case "rejected_before_execution":
      return <Ban className="h-3.5 w-3.5" aria-hidden="true" />;
    case "executed_error":
      return <AlertCircle className="h-3.5 w-3.5" aria-hidden="true" />;
    case "outcome_unknown":
      return <HelpCircle className="h-3.5 w-3.5" aria-hidden="true" />;
  }
}

function safeJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return "[Unserializable data]";
  }
}

export function ToolTracePanel({ entries, streamWarnings }: ToolTracePanelProps) {
  const [expandedKeys, setExpandedKeys] = useState<Set<string>>(() => new Set());
  const [isCollapsed, setIsCollapsed] = useState(false);

  function toggleExpanded(key: string) {
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
      } else {
        next.add(key);
      }
      return next;
    });
  }

  return (
    <section
      aria-label="MCP tool trace"
      className="rounded-2xl border border-stone-200 bg-white shadow-xs"
    >
      <button
        type="button"
        onClick={() => setIsCollapsed((prev) => !prev)}
        className="flex w-full items-center justify-between px-4 py-3 text-left transition-colors hover:bg-stone-50"
        aria-expanded={!isCollapsed}
      >
        <span className="flex items-center gap-2 text-sm font-semibold text-stone-900">
          <Wrench className="h-4 w-4 text-orange-600" aria-hidden="true" />
          MCP Tool Trace
          <span className="rounded-full bg-stone-100 px-2 py-0.5 text-xs font-medium text-stone-600">
            {entries.length}
          </span>
        </span>
        {isCollapsed ? (
          <ChevronRight className="h-4 w-4 text-stone-500" aria-hidden="true" />
        ) : (
          <ChevronDown className="h-4 w-4 text-stone-500" aria-hidden="true" />
        )}
      </button>

      {!isCollapsed ? (
        <div className="border-t border-stone-100 p-4">
          {streamWarnings.length > 0 ? (
            <div className="mb-3 space-y-1.5">
              {streamWarnings.map((warning, idx) => (
                <p
                  key={`${idx}-${warning.slice(0, 10)}`}
                  className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
                >
                  {warning}
                </p>
              ))}
            </div>
          ) : null}

          {entries.length === 0 ? (
            <p className="text-xs text-stone-500">
              Tool calls made by Genie during this session will appear here with redacted inputs,
              statuses, and safe summaries.
            </p>
          ) : (
            <ul className="max-h-72 space-y-2.5 overflow-y-auto pr-1">
              {entries.map((entry) => {
                const isExpanded = expandedKeys.has(entry.key);
                const hasArgs = Object.keys(entry.arguments).length > 0;
                const hasDetails = hasArgs || entry.result !== null;

                return (
                  <li
                    key={entry.key}
                    className="rounded-xl border border-stone-200 bg-stone-50/70 p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono font-semibold text-stone-900">
                        {entry.tool_name}
                      </span>
                      <span
                        className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${statusBadgeClass(entry.status)}`}
                      >
                        <StatusIcon status={entry.status} />
                        {formatToolStatusLabel(entry.status)}
                      </span>
                    </div>

                    {entry.summary ? (
                      <p className="mt-1.5 text-stone-700">{entry.summary}</p>
                    ) : null}

                    {entry.error_message ? (
                      <p
                        className={`mt-1.5 rounded-lg border px-2.5 py-1.5 ${
                          entry.status === "outcome_unknown"
                            ? "border-amber-200 bg-amber-50 text-amber-950"
                            : "border-red-200 bg-red-50 text-red-800"
                        }`}
                      >
                        {entry.error_message}
                      </p>
                    ) : null}

                    {hasDetails ? (
                      <button
                        type="button"
                        onClick={() => toggleExpanded(entry.key)}
                        className="mt-2 inline-flex items-center gap-1 text-[11px] font-medium text-orange-700 hover:underline"
                      >
                        {isExpanded ? (
                          <ChevronDown className="h-3 w-3" aria-hidden="true" />
                        ) : (
                          <ChevronRight className="h-3 w-3" aria-hidden="true" />
                        )}
                        {isExpanded ? "Hide details" : "Show redacted details"}
                      </button>
                    ) : null}

                    {isExpanded ? (
                      <div className="mt-2 space-y-2">
                        {hasArgs ? (
                          <div>
                            <p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-stone-500">
                              Arguments
                            </p>
                            <pre className="max-h-36 overflow-auto rounded-lg border border-stone-200 bg-white p-2 font-mono text-[11px] text-stone-800">
                              {safeJson(entry.arguments)}
                            </pre>
                          </div>
                        ) : null}
                        {entry.result !== null ? (
                          <div>
                            <p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-stone-500">
                              Result (untrusted data)
                            </p>
                            <pre className="max-h-48 overflow-auto rounded-lg border border-stone-200 bg-white p-2 font-mono text-[11px] text-stone-800">
                              {safeJson(entry.result)}
                            </pre>
                          </div>
                        ) : null}
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      ) : null}
    </section>
  );
}
