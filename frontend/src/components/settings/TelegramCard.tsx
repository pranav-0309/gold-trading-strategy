"use client";

import { useEffect, useState } from "react";
import {
  AlertsStatusResponse,
  discoverChat,
  fetchAlertsStatus,
  sendTestAlert,
} from "@/lib/api/alerts";

type Badge = { label: string; tone: "green" | "amber" | "gray" | "blue" };

function badge(status: AlertsStatusResponse): Badge {
  if (!status.enabled) return { label: "Disabled", tone: "blue" };
  if (!status.chat_id) return { label: "Not configured", tone: "gray" };
  if (status.last_alert_status === "FAIL") {
    return { label: "Configured — last send failed", tone: "amber" };
  }
  return { label: "Configured", tone: "green" };
}

function toneClass(tone: Badge["tone"]): string {
  return {
    green: "bg-green-100 text-green-800 border-green-300",
    amber: "bg-amber-100 text-amber-800 border-amber-300",
    gray: "bg-gray-100 text-gray-700 border-gray-300",
    blue: "bg-blue-100 text-blue-800 border-blue-300",
  }[tone];
}

export function TelegramCard() {
  const [status, setStatus] = useState<AlertsStatusResponse | null>(null);
  const [busy, setBusy] = useState<"discover" | "test" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = async () => {
    try {
      setStatus(await fetchAlertsStatus());
    } catch (e) {
      setError(String(e));
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  const onDiscover = async () => {
    setBusy("discover");
    setError(null);
    try {
      const r = await discoverChat();
      if (r.error) setError(r.error);
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  };

  const onSendTest = async () => {
    setBusy("test");
    setError(null);
    try {
      const r = await sendTestAlert();
      if (r.status !== "OK") setError(r.status + (r.error ? `: ${r.error}` : ""));
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  };

  if (!status) return <div className="rounded-lg border p-4">Loading…</div>;

  const b = badge(status);

  return (
    <div className="rounded-lg border p-4 space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="text-lg font-medium">Telegram alerts</h3>
        <span className={`text-xs px-2 py-1 rounded border ${toneClass(b.tone)}`}>{b.label}</span>
      </div>

      {status.chat_id && (
        <div className="text-sm text-gray-600">
          Chat: <code>{status.chat_id}</code>
          {status.chat_id_discovered_at && (
            <span className="ml-2 text-gray-400">
              (discovered {new Date(status.chat_id_discovered_at).toLocaleString()})
            </span>
          )}
        </div>
      )}

      <div className="flex gap-2">
        <button
          onClick={onDiscover}
          disabled={busy !== null}
          className="px-3 py-1.5 rounded border bg-white hover:bg-gray-50 disabled:opacity-50 text-sm"
        >
          {busy === "discover" ? "Discovering…" : "Discover chat ID"}
        </button>
        <button
          onClick={onSendTest}
          disabled={busy !== null || !status.chat_id}
          className="px-3 py-1.5 rounded border bg-white hover:bg-gray-50 disabled:opacity-50 text-sm"
        >
          {busy === "test" ? "Sending…" : "Send test alert"}
        </button>
      </div>

      {status.last_alert_at && (
        <div className="text-xs text-gray-500 border-t pt-2">
          Last alert: {status.last_alert_event_type} ·{" "}
          {new Date(status.last_alert_at).toLocaleString()} · {status.last_alert_status}
        </div>
      )}

      {error && <div className="text-xs text-red-600">{error}</div>}
    </div>
  );
}