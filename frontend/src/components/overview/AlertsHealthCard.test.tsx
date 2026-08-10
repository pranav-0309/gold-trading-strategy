import { render, screen } from "@testing-library/react";
import { describe, it, expect } from "vitest";
import { AlertsHealthCard } from "./AlertsHealthCard";

describe("AlertsHealthCard", () => {
  it("renders configured + OK in green", () => {
    render(
      <AlertsHealthCard
        alertsHealth={{
          enabled: true,
          configured: true,
          last_alert_at: "2026-08-09T01:15:00Z",
          last_alert_event_type: "regime_change",
          last_alert_status: "OK",
        }}
      />
    );
    expect(screen.getByText(/regime_change/i)).toBeInTheDocument();
  });

  it("renders unconfigured state", () => {
    render(
      <AlertsHealthCard
        alertsHealth={{
          enabled: true,
          configured: false,
          last_alert_at: null,
          last_alert_event_type: null,
          last_alert_status: null,
        }}
      />
    );
    expect(screen.getByText(/Not configured/i)).toBeInTheDocument();
  });

  it("renders disabled state", () => {
    render(
      <AlertsHealthCard
        alertsHealth={{
          enabled: false,
          configured: true,
          last_alert_at: null,
          last_alert_event_type: null,
          last_alert_status: null,
        }}
      />
    );
    expect(screen.getByText(/Disabled/i)).toBeInTheDocument();
  });

  it("renders last-FAIL state in amber", () => {
    render(
      <AlertsHealthCard
        alertsHealth={{
          enabled: true,
          configured: true,
          last_alert_at: "2026-08-09T01:15:00Z",
          last_alert_event_type: "regime_change",
          last_alert_status: "FAIL",
        }}
      />
    );
    expect(screen.getByText(/Last send failed/i)).toBeInTheDocument();
  });
});