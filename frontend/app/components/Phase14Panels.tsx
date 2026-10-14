"use client";

import { Download, Pause, Play, RefreshCw, RotateCcw, Square, StepForward } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { ForwardStatus, phase14Base, researchProfit, researchSymbols, ResearchStatus } from "../phase14";

export default function Phase14Panels({ apiBase }: { apiBase: string }) {
  const [research, setResearch] = useState<ResearchStatus | null>(null);
  const [forward, setForward] = useState<ForwardStatus | null>(null);
  const [date, setDate] = useState("2026-09-01");
  const [wholeMonth, setWholeMonth] = useState(false);
  const [symbols, setSymbols] = useState("SPY");
  const [balance, setBalance] = useState("2000");
  const [scenario, setScenario] = useState("all");
  const [feed, setFeed] = useState("sip");
  const [universe, setUniverse] = useState("FIXED");
  const [volume, setVolume] = useState(false);
  const [warmup, setWarmup] = useState(false);
  const [delay, setDelay] = useState("500");
  const [mode, setMode] = useState("OBSERVATION_ONLY");
  const [confirm, setConfirm] = useState(false);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const request = useCallback(async (path: string, method = "GET", body?: unknown) => {
    const base = phase14Base(apiBase, window.location.hostname);
    const response = await fetch(base+"/api/phase14"+path, { method, headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) });
    if (!response.ok) {
      const issue = await response.json().catch(() => ({ detail: "Evidence service unavailable" }));
      throw new Error(typeof issue.detail === "string" ? issue.detail : "Invalid research request");
    }
    return response;
  }, [apiBase, token]);
  const refresh = useCallback(async () => {
    try {
      const [a, b] = await Promise.all([request("/research/status"), request("/forward/status")]);
      setResearch(await a.json()); setForward(await b.json());
    } catch (e) { setError(e instanceof Error ? e.message : "Evidence status unavailable"); }
  }, [request]);
  useEffect(() => { void refresh(); const timer = setInterval(() => { void refresh(); }, 2500); return () => clearInterval(timer); }, [refresh]);
  async function action(name: string, path: string, body?: unknown) {
    setBusy(name); setError("");
    try { await request(path, "POST", body); await refresh(); }
    catch (e) { setError(e instanceof Error ? e.message : "Evidence action failed"); }
    finally { setBusy(""); }
  }
  async function startResearch() {
    try {
      const capital = Number(balance), milliseconds = Number(delay);
      if (!Number.isFinite(capital) || capital < 100 || capital > 1000000 || !Number.isInteger(milliseconds) || milliseconds < 0 || milliseconds > 60000) throw new Error("Check capital and publication delay");
      await action("research", "/research/start", { month: date.slice(0, 7), session_date: wholeMonth ? null : date, symbols: researchSymbols(symbols), starting_balance: capital, scenario, research_feed: feed, universe_mode: universe, volume_approximation: volume ? "RTH_PREVIOUS_SESSION" : "NONE", allow_final_rest_warmup: warmup, bar_publication_delay_ms: milliseconds, validation_category: "RETROSPECTIVE", speed: "Instant" });
    } catch (e) { setError(e instanceof Error ? e.message : "Invalid research settings"); }
  }
  async function download(path: string, filename: string) {
    setBusy("export"); setError("");
    try { const response = await request(path); const url = URL.createObjectURL(await response.blob()); const a = document.createElement("a"); a.href = url; a.download = filename; a.click(); URL.revokeObjectURL(url); }
    catch (e) { setError(e instanceof Error ? e.message : "Export failed"); }
    finally { setBusy(""); }
  }
  const running = research?.state === "DIAGNOSTIC_RUNNING", paused = research?.state === "PAUSED";
  const recording = forward?.state === "RECORDING";
  const pnl = researchProfit(research);
  return <div id="phase14" className="panel-anchor evidence-area">
    <div className="evidence-access">
      <label>Control Token<input type="password" autoComplete="off" value={token} onChange={e => setToken(e.target.value)} /></label>
      <button title="Refresh evidence status" aria-label="Refresh evidence status" onClick={() => { setError(""); void refresh(); }} disabled={!!busy}><RefreshCw size={16} /></button>
      {error ? <p className="banner error" role="alert">{error}</p> : null}
    </div>
    <section className="practice-panel" aria-label="Historical Research">
      <div className="practice-header"><div><p className="eyebrow">RETROSPECTIVE RESEARCH BACKTEST</p><h2>Historical Research</h2></div><span className="pill">{research?.state ?? "IDLE"}</span></div>
      <p className="evidence-warning">HYPOTHETICAL RETROSPECTIVE RESEARCH — NOT VERIFIED HISTORICAL EXECUTION OR OFFICIAL VALIDATION.</p>
      <div className="practice-controls evidence-controls">
        <label>Historical date<input type="date" value={date} onChange={e => setDate(e.target.value)} /></label>
        <label>Research scope<select value={wholeMonth ? "month" : "day"} onChange={e => setWholeMonth(e.target.value === "month")}><option value="day">One session</option><option value="month">Full month</option></select></label>
        <label>Research symbols<input value={symbols} onChange={e => setSymbols(e.target.value)} /></label>
        <label>Research capital<input type="number" min="100" max="1000000" value={balance} onChange={e => setBalance(e.target.value)} /></label>
        <label>Research universe<select value={universe} onChange={e => setUniverse(e.target.value)}><option value="FIXED">Fixed research universe</option><option value="POINT_IN_TIME">Point-in-time universe</option></select></label>
        <label>Research feed<select value={feed} onChange={e => setFeed(e.target.value)}><option value="sip">SIP</option><option value="iex">IEX</option></select></label>
        <label>Execution scenario<select value={scenario} onChange={e => setScenario(e.target.value)}><option value="all">Baseline / Adverse / Favorable</option><option value="baseline">Baseline</option><option value="adverse">Adverse</option><option value="favorable">Favorable</option></select></label>
        <label>Bar publication delay (ms)<input type="number" min="0" max="60000" value={delay} onChange={e => setDelay(e.target.value)} /></label>
      </div>
      <div className="evidence-checkboxes"><label><input type="checkbox" checked={volume} onChange={e => setVolume(e.target.checked)} />Authorize RTH-volume approximation</label><label><input type="checkbox" checked={warmup} onChange={e => setWarmup(e.target.checked)} />Authorize final REST warmup</label></div>
      <div className="practice-actions">
        <button onClick={() => void startResearch()} disabled={!!busy || running || paused}><Play size={16} />Start Research</button>
        <button onClick={() => void action("pause", "/research/control/pause")} disabled={!!busy || !running}><Pause size={16} />Pause Research</button>
        <button onClick={() => void action("resume", "/research/control/resume")} disabled={!!busy || !paused}><Play size={16} />Resume Research</button>
        <button onClick={() => void action("tick", "/research/tick")} disabled={!!busy || !(running || paused)}><StepForward size={16} />Step Research</button>
        <button onClick={() => void action("stop", "/research/control/stop")} disabled={!!busy || !(running || paused)}><Square size={16} />Stop Research</button>
        <button onClick={() => void download("/research/export", "nancey-research.json")} disabled={!!busy || !research || research.state === "IDLE"}><Download size={16} />Export Research</button>
      </div>
      <div className="practice-grid">
        <dl><dt>Research Account</dt><dd>{research?.starting_balance?.toLocaleString("en-US", { style: "currency", currency: "USD" }) ?? "$2,000.00"}</dd><dt>Hypothetical Net P/L</dt><dd>{pnl === null ? "Unavailable" : pnl.toLocaleString("en-US", { style: "currency", currency: "USD" })}</dd><dt>Simulated Clock</dt><dd>{research?.simulated_clock ? new Date(research.simulated_clock).toLocaleString("en-US", { timeZone: "America/New_York" }) : "Not started"}</dd></dl>
        <dl><dt>Feed</dt><dd>{research?.freeze ? `${research.freeze.research_feed} research / ${research.freeze.production_feed} production` : feed.toUpperCase()}</dd><dt>Covered Sessions / Symbols</dt><dd>{research?.freeze?.coverage.length ?? 0}</dd><dt>Official Validation</dt><dd>INVALID</dd></dl>
        <dl><dt>Decision Attempts</dt><dd>{research?.diagnostics?.attempted ?? 0}</dd><dt>Evaluated / Blocked</dt><dd>{research?.diagnostics?.evaluated ?? 0} / {research?.diagnostics?.blocked ?? 0}</dd><dt>Composite Opportunities</dt><dd>{research?.diagnostics?.composites ?? 0}</dd></dl>
      </div>
      {research?.blockers.length ? <ul className="blockers">{research.blockers.slice(0, 20).map((b, i) => <li key={i}>{b}</li>)}</ul> : null}
      {research?.last_decisions?.map((d, i) => <div className="table-row" key={i}><strong>{d.symbol}</strong><span>Score {d.score}</span><span>{d.decision}</span></div>)}
    </section>
    <section className="practice-panel" aria-label="Forward Validation">
      <div className="practice-header"><div><p className="eyebrow">FORWARD PAPER EVIDENCE</p><h2>Forward Validation</h2></div><span className="pill">{forward?.state ?? "IDLE"}</span></div>
      <div className="practice-controls evidence-controls">
        <label>Recording mode<select value={mode} onChange={e => { setMode(e.target.value); setConfirm(false); }} disabled={recording}><option value="OBSERVATION_ONLY">Observation only</option><option value="AUTHORIZED_PAPER_CAPTURE">Authorized paper capture</option></select></label>
        {mode === "AUTHORIZED_PAPER_CAPTURE" ? <label className="evidence-checkbox"><input type="checkbox" checked={confirm} onChange={e => setConfirm(e.target.checked)} />Confirm paper capture</label> : null}
      </div>
      <div className="practice-actions">
        <button onClick={() => void action("record", "/forward/start", { mode, confirm_paper_capture: confirm })} disabled={!!busy || recording || mode === "AUTHORIZED_PAPER_CAPTURE" && !confirm}><Play size={16} />Start Recording</button>
        <button onClick={() => void action("stop record", "/forward/stop")} disabled={!!busy || !forward?.session_id || forward.state === "STOPPED"}><Square size={16} />Stop Recording</button>
        <button onClick={() => void action("replay", "/forward/replay", { session_id: forward?.session_id, max_boundaries: 100 })} disabled={!!busy || forward?.state !== "STOPPED" || !forward.event_count}><RotateCcw size={16} />Replay Recording</button>
        <button onClick={() => void download("/forward/export", "nancey-forward-coverage.json")} disabled={!!busy || !forward?.session_id}><Download size={16} />Export Validation Report</button>
      </div>
      <div className="practice-grid">
        <dl><dt>Recorder Mode</dt><dd>{forward?.mode ?? "OBSERVATION_ONLY"}</dd><dt>Feed / Source</dt><dd>{forward?.feed?.toUpperCase() ?? "Not recording"} / {forward?.data_source ?? "Unknown"}</dd><dt>Session</dt><dd className="evidence-id">{forward?.session_id ?? "None"}</dd></dl>
        <dl><dt>Events / Queue</dt><dd>{forward?.event_count.toLocaleString() ?? 0} / {forward?.queue_depth ?? 0}</dd><dt>Storage</dt><dd>{((forward?.storage_bytes ?? 0) / 1024 / 1024).toFixed(2)} MB</dd><dt>Last Received Event</dt><dd>{forward?.last_received_at ? new Date(forward.last_received_at).toLocaleString("en-US", { timeZone: "America/New_York" }) : "None"}</dd></dl>
        <dl><dt>Decision Replay</dt><dd>{forward?.last_replay?.state ?? "Not tested"}</dd><dt>Matches / Divergences / Unsupported</dt><dd>{forward?.last_replay?.matched ?? 0} / {forward?.last_replay?.diverged ?? 0} / {forward?.last_replay?.unsupported ?? 0}</dd><dt>Match Rate</dt><dd>{forward?.last_replay?.match_rate == null ? "Insufficient evidence" : `${(forward.last_replay.match_rate*100).toFixed(1)}%`}</dd></dl>
      </div>
      <div className="evidence-coverage">{Object.entries(forward?.coverage ?? {}).map(([name, value]) => <div key={name}><span>{name.replaceAll("_", " ")}</span><strong>{value}</strong></div>)}</div>
      {forward?.last_replay?.first_divergence ? <p className="banner error">{forward.last_replay.first_divergence.path ?? "Unsupported boundary"}: {forward.last_replay.first_divergence.likely_cause}</p> : null}
      {forward?.warnings.length ? <ul className="blockers">{forward.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul> : null}
    </section>
  </div>;
}
