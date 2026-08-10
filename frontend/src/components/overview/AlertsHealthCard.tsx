type AlertsHealth = {
  enabled: boolean;
  configured: boolean;
  last_alert_at: string | null;
  last_alert_event_type: string | null;
  last_alert_status: string | null;
};

function tone(health: AlertsHealth): "green" | "amber" | "gray" | "blue" {
  if (!health.enabled) return "blue";
  if (!health.configured) return "gray";
  if (health.last_alert_status === "FAIL") return "amber";
  return "green";
}

function label(health: AlertsHealth): string {
  if (!health.enabled) return "Disabled";
  if (!health.configured) return "Not configured";
  if (health.last_alert_status === "FAIL") return "Last send failed";
  return "Healthy";
}

export function AlertsHealthCard({ alertsHealth }: { alertsHealth: AlertsHealth }) {
  const t = tone(alertsHealth);
  const cls = {
    green: "bg-green-100 text-green-800 border-green-300",
    amber: "bg-amber-100 text-amber-800 border-amber-300",
    gray: "bg-gray-100 text-gray-700 border-gray-300",
    blue: "bg-blue-100 text-blue-800 border-blue-300",
  }[t];

  return (
    <div className="rounded-lg border p-4 space-y-2">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-medium">Alerts</h3>
        <span className={`text-xs px-2 py-0.5 rounded border ${cls}`}>{label(alertsHealth)}</span>
      </div>
      {alertsHealth.last_alert_at && (
        <div className="text-xs text-gray-500">
          Last: {alertsHealth.last_alert_event_type} ·{" "}
          {new Date(alertsHealth.last_alert_at).toLocaleString()}
        </div>
      )}
    </div>
  );
}