"use client";

import { CalendarClock, Pause, Play, Save, ShieldAlert, Square } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { schedulePayload, type AutonomyStatus, type TradingSchedule } from "../autonomy";

type Event = { id: number; severity: string; message: string; timestamp: string; code: string };

export default function AutonomyPanel({ apiBase, onUpdate }: { apiBase: string; onUpdate: () => Promise<void> }) {
  const [status, setStatus] = useState<AutonomyStatus | null>(null);
  const [schedule, setSchedule] = useState<TradingSchedule | null>(null);
  const [events, setEvents] = useState<Event[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    const results = await Promise.all([
      fetch(`${apiBase}/api/autonomy/status`, { cache: "no-store" }),
      fetch(`${apiBase}/api/autonomy/events?limit=8`, { cache: "no-store" })
    ]);
    if (results.some((result) => !result.ok)) throw new Error("Autonomous service unavailable");
    const next: AutonomyStatus = await results[0].json();
    setStatus(next);
    setSchedule((current) => current ?? next.schedule);
    setEvents(await results[1].json());
  }, [apiBase]);

  useEffect(() => {
    refresh().catch((err: Error) => setError(err.message));
    const timer = window.setInterval(() => refresh().catch((err: Error) => setError(err.message)), 10000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  async function command(path: string, body?: unknown, method = "POST") {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const response = await fetch(`${apiBase}${path}`, {
        method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : "Command failed");
      setNotice(payload.state === "halted" ? "Halt retained; recovery required." : "Paper control updated.");
      await refresh();
      await onUpdate();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Command failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="autonomy-panel panel-anchor" id="autonomy" aria-label="Autonomous Paper Trading">
      <div className="practice-header">
        <div><p className="eyebrow">Autonomous Sessions</p><h2><CalendarClock size={22} /> Paper Auto</h2></div>
        <span className={`pill ${status?.halt_latched ? "danger" : status?.health === "healthy" ? "good" : "warning"}`}>
          {status?.halt_latched ? "HALT LATCHED" : status?.state?.toUpperCase() ?? "CONNECTING"}
        </span>
      </div>
      <div className="autonomy-facts">
        <span>Broker <strong>{status?.broker === "alpaca" ? "Alpaca Paper" : "Local Simulation"}</strong></span>
        <span>Health <strong>{status?.health ?? "Unchecked"}</strong></span>
        <span>Profile <strong>{status?.risk_profile ?? "--"}</strong></span>
        <span>Risk / Trade <strong>{status ? `${(status.risk_limits.risk_per_trade * 100).toFixed(2)}%` : "--"}</strong></span>
        <span>Daily Loss <strong>{status ? `${(status.risk_limits.daily_loss * 100).toFixed(1)}%` : "--"}</strong></span>
        <span>Live Manual / Auto <strong>LOCKED</strong></span>
      </div>
      {schedule && <form className="autonomy-controls" onSubmit={(event) => {
        event.preventDefault();
        try { void command("/api/autonomy/schedule", schedulePayload(schedule), "PUT"); }
        catch (err) { setError((err as Error).message); }
      }}>
        <label className="autonomy-toggle"><input type="checkbox" checked={schedule.enabled} onChange={(event) => setSchedule({ ...schedule, enabled: event.target.checked })} /> Scheduled Sessions</label>
        <label>Start (New York)<input aria-label="Scheduled start" type="time" min="04:00" max="19:59" required value={schedule.start_time.slice(0, 5)} onChange={(event) => setSchedule({ ...schedule, start_time: event.target.value })} /></label>
        <label>End (New York)<input aria-label="Scheduled end" type="time" min="04:01" max="20:00" required value={schedule.end_time.slice(0, 5)} onChange={(event) => setSchedule({ ...schedule, end_time: event.target.value })} /></label>
        <label>Close Buffer (min)<input type="number" min={1} max={30} required value={schedule.close_buffer_minutes} onChange={(event) => setSchedule({ ...schedule, close_buffer_minutes: Number(event.target.value) })} /></label>
        <label className="autonomy-toggle"><input type="checkbox" checked={schedule.analysis_extended_hours} onChange={(event) => setSchedule({ ...schedule, analysis_extended_hours: event.target.checked })} /> Extended-Hours Analysis</label>
        <button className="button" type="submit" disabled={busy} title="Save paper schedule"><Save size={16} /> Save Schedule</button>
      </form>}
      <div className="autonomy-actions">
        <button className="button primary" disabled={busy || status?.halt_latched} onClick={() => void command("/api/paper-session/start")} title="Start Paper Auto"><Play size={16} /> Start Paper</button>
        <button className="button" disabled={busy} onClick={() => void command("/api/trading/pause")} title="Pause paper entries"><Pause size={16} /> Pause</button>
        <button className="button" disabled={busy} onClick={() => void command("/api/trading/resume")} title="Explicitly resume paper trading"><Play size={16} /> Resume</button>
        <button className="button" disabled={busy} onClick={() => void command("/api/paper-session/stop", { generate_report: true })} title="Stop and save paper report"><Square size={16} /> Stop</button>
        <button className="button danger" disabled={busy} onClick={() => void command("/api/trading/emergency-stop", { exit_positions: false })} title="Emergency halt"><ShieldAlert size={16} /> Halt</button>
      </div>
      {error && <p className="text-danger" role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      {status?.last_error && <p className="text-danger">Last failure: {status.last_error}</p>}
      {status?.data_source === "demo" && <p className="text-danger">DEMO DATA: PIPELINE TEST ONLY - NOT OFFICIAL PROFITABILITY VALIDATION</p>}
      <div className="autonomy-events" aria-label="Autonomous events">
        {events.map((event) => <div key={event.id}>
          <time>{new Date(event.timestamp).toLocaleString("en-US", { timeZone: "America/New_York" })} ET</time>
          <span className={event.severity === "error" ? "text-danger" : undefined}>{event.message}</span>
        </div>)}
        {!events.length && <p>No autonomous events recorded.</p>}
      </div>
      {Object.keys(status?.disabled_strategies ?? {}).length > 0 && <p className="text-danger">Disabled Strategies: {Object.keys(status?.disabled_strategies ?? {}).join(", ")}</p>}
    </section>
  );
}
