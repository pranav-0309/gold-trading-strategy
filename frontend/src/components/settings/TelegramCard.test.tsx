import { render, screen, waitFor } from "@testing-library/react";
import { vi, describe, it, expect, beforeEach } from "vitest";
import { TelegramCard } from "./TelegramCard";

vi.mock("@/lib/api/alerts", () => ({
  fetchAlertsStatus: vi.fn(),
  sendTestAlert: vi.fn(),
  discoverChat: vi.fn(),
}));

import { fetchAlertsStatus, sendTestAlert, discoverChat } from "@/lib/api/alerts";

describe("TelegramCard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders configured + OK state in green", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: "2026-08-09T01:15:00Z",
      last_alert_event_type: "regime_change",
      last_alert_status: "OK",
    });

    render(<TelegramCard />);
    await waitFor(() => expect(screen.getByText(/Configured/i)).toBeInTheDocument());
    expect(screen.getByText(/12345/)).toBeInTheDocument();
    expect(screen.getByText(/regime_change/)).toBeInTheDocument();
  });

  it("renders unconfigured state in gray", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: false,
      chat_id: "",
      chat_id_discovered_at: null,
      last_alert_at: null,
      last_alert_event_type: null,
      last_alert_status: null,
    });

    render(<TelegramCard />);
    await waitFor(() => expect(screen.getByText(/Not configured/i)).toBeInTheDocument());
  });

  it("renders last-FAIL state in amber", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: "2026-08-09T01:15:00Z",
      last_alert_event_type: "regime_change",
      last_alert_status: "FAIL",
    });

    render(<TelegramCard />);
    await waitFor(() => expect(screen.getByText(/last send failed/i)).toBeInTheDocument());
  });

  it("renders disabled state in blue when ALERTS_ENABLED=false", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: false,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: null,
      last_alert_event_type: null,
      last_alert_status: null,
    });

    render(<TelegramCard />);
    await waitFor(() => expect(screen.getByText(/Disabled/i)).toBeInTheDocument());
  });

  it("Send test button is enabled when configured", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: null,
      last_alert_event_type: null,
      last_alert_status: null,
    });

    render(<TelegramCard />);
    await waitFor(() => {
      const btn = screen.getByRole("button", { name: /send test/i });
      expect(btn).not.toBeDisabled();
    });
  });

  it("clicking Send test calls the API", async () => {
    (fetchAlertsStatus as any).mockResolvedValue({
      enabled: true,
      bot_token_configured: true,
      chat_id: "12345",
      chat_id_discovered_at: "2026-08-09T01:00:00Z",
      last_alert_at: null,
      last_alert_event_type: null,
      last_alert_status: null,
    });
    (sendTestAlert as any).mockResolvedValue({ status: "OK", message_id: 1 });

    render(<TelegramCard />);
    await waitFor(() => screen.getByRole("button", { name: /send test/i }));
    screen.getByRole("button", { name: /send test/i }).click();
    await waitFor(() => expect(sendTestAlert).toHaveBeenCalledTimes(1));
  });
});
