"use client";

import { CalendarClock, Download, Pause, Play, RefreshCw, ShieldAlert, SkipForward, Square } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { historicalMoney as dollars, monthlyPayload, type MonthlyRequest, type MonthlyStatus } from "../monthlyReplay";

export default function MonthlyReplayPanel({ apiBase }: { apiBase: string }) {
  const [status, setStatus] = useState<MonthlyStatus | null>(null);
  const [month, setMonth] = useState("2026-09");
  const [balance, setBalance] = useState("2000");
  const [speed, setSpeed] = useState<MonthlyRequest["speed"]>("Instant");
  const [scenario, setScenario] = useState<MonthlyRequest["scenario"]>("all");
  const [category, setCategory] = useState<MonthlyRequest["validation_category"]>("HISTORICAL_AS_OF");
  const [selected, setSelected] = useState("baseline");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const refresh = useCallback(async () => {
    const response = await fetch(`${apiBase}/api/monthly-replay/status`, { cache: "no-store" });
    if (!response.ok) throw new Error("Monthly replay service unavailable");
    const next: MonthlyStatus = await response.json();
    setStatus(next);
    setSelected(current => Object.keys(next.scenarios).length && !next.scenarios[current] ? Object.keys(next.scenarios)[0] : current);
  }, [apiBase]);
  useEffect(() => {
    void refresh().catch((e: Error) => setError(e.message));
    const timer = window.setInterval(() => void refresh().catch((e: Error) => setError(e.message)), 3000);
    return () => window.clearInterval(timer);
  }, [refresh]);
  async function command(action: string) {
    setBusy(true); setError(null);
    try {
      const body = action === "start" ? monthlyPayload(month, balance, speed, scenario, category) : undefined;
      const response = await fetch(`${apiBase}/api/monthly-replay/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
      const next = await response.json();
      if (!response.ok) throw new Error(typeof next.detail === "string" ? next.detail : "Monthly replay command failed");
      if (body) setSelected(body.scenario === "all" ? "baseline" : body.scenario);
      setStatus(next);
    } catch (e) { setError(e instanceof Error ? e.message : "Monthly replay failed"); }
    finally { setBusy(false); }
  }
  const running = status?.state === "RUNNING", paused = status?.state === "PAUSED";
  const active = status?.scenarios[selected] ?? status?.scenarios[status?.scenario ?? "baseline"];
  const equity = active?.account?.equity ?? active?.ending_balance;
  const pnl = active?.account && status?.request ? active.account.equity - status.request.starting_balance : active?.net_pnl;
  return <section id="monthly-practice" className="practice-panel monthly-panel panel-anchor" aria-label="Monthly Historical Replay">
    <div className="practice-header"><div><p className="eyebrow">Practice / Performance Lab</p><h2><CalendarClock size={22} /> Monthly Historical Replay</h2></div><span className={`pill ${status?.state === "INCOMPLETE" ? "warning" : running ? "good" : "data"}`}>{status?.state ?? "CONNECTING"}</span></div>
    <p className="monthly-mode">HISTORICAL SIMULATION ACCOUNT <span>No Paper or Live broker orders</span><span>Viewing {selected} / {active?.state ?? "Not started"}</span></p>
    <p className="monthly-mode">{(status?.request?.validation_category ?? category) === "RETROSPECTIVE" ? "RETROSPECTIVE - TODAY'S FROZEN MODEL; NOT HISTORICALLY OUT-OF-SAMPLE" : "HISTORICAL-AS-OF - VERIFIED PRE-PERIOD MODEL REQUIRED"}</p>
    <form className="practice-controls" onSubmit={(event) => { event.preventDefault(); void command("start"); }}>
      <label><span>Historical Month</span><input aria-label="Historical Month" type="month" required value={month} onChange={e => setMonth(e.target.value)} disabled={running || paused} /></label>
      <label><span>Starting Balance</span><input aria-label="Monthly Starting Balance" type="number" min={100} max={1000000} step={100} required value={balance} onChange={e => setBalance(e.target.value)} disabled={running || paused} /></label>
      <label><span>Replay Speed</span><select aria-label="Monthly Replay Speed" value={speed} onChange={e => setSpeed(e.target.value as MonthlyRequest["speed"])} disabled={running || paused}>{["1x", "5x", "20x", "Instant"].map(v => <option key={v}>{v}</option>)}</select></label>
      <label><span>Execution Scenario</span><select aria-label="Execution Scenario" value={scenario} onChange={e => setScenario(e.target.value as MonthlyRequest["scenario"])} disabled={running || paused}><option value="all">All Three</option><option value="baseline">Baseline</option><option value="adverse">Adverse</option><option value="favorable">Favorable</option></select></label>
      <label><span>Validation Category</span><select aria-label="Validation Category" value={category} onChange={e => setCategory(e.target.value as MonthlyRequest["validation_category"])} disabled={running || paused}><option value="HISTORICAL_AS_OF">Historical-As-Of</option><option value="RETROSPECTIVE">Retrospective</option></select></label>
      <button className="button primary" disabled={busy || running || paused} type="submit"><Play size={16} /> Start Monthly Replay</button>
    </form>
    <div className="practice-actions">
      <button className="button" title="Pause monthly historical clock" disabled={busy || !running} onClick={() => void command("control/pause")}><Pause size={16} /> Pause</button>
      <button className="button" disabled={busy || !paused} onClick={() => void command("control/resume")}><Play size={16} /> Resume</button>
      <button className="button" disabled={busy || !paused} onClick={() => void command("tick")}><SkipForward size={16} /> Step</button>
      <button className="button" disabled={busy || (!paused && !running)} onClick={() => void command("control/stop")}><Square size={16} /> Stop</button>
      <button className="button danger" disabled={busy || (!paused && !running)} onClick={() => void command("control/halt")}><ShieldAlert size={16} /> Halt</button>
      <button className="button icon-button" title="Refresh monthly report" aria-label="Refresh monthly report" onClick={() => void refresh().catch((e: Error) => setError(e.message))}><RefreshCw size={16} /></button>
      {status?.id && <a className="button" href={`${apiBase}/api/monthly-replay/export?format=json`} download><Download size={16} /> Export Report</a>}
      {status?.id && <a className="button" href={`${apiBase}/api/monthly-replay/export?format=csv`} download><Download size={16} /> Fill CSV</a>}
    </div>
    {error && <p role="alert" className="text-danger">{error}</p>}
    {status?.blockers.length ? <div className="monthly-integrity" role="status"><strong>INCOMPLETE - no complete-month profit estimate</strong><ul>{status.blockers.map((reason, index) => <li key={index}>{reason}</li>)}</ul></div> : null}
    <div className="monthly-facts">
      <Fact label="Historical Month" value={status?.request?.month ?? month} /><Fact label="Starting Capital" value={dollars(status?.request?.starting_balance ?? Number(balance))} /><Fact label="Current / Ending Equity" value={dollars(equity)} /><Fact label="Total P/L" value={dollars(pnl)} />
      <Fact label="Daily P/L" value={dollars(active?.account?.day_pnl)} /><Fact label="Drawdown" value={dollars(active?.account?.current_drawdown)} /><Fact label="Settled Buying Power" value={dollars(active?.account?.buying_power)} /><Fact label="Trades Today" value={active?.trades_used == null ? "Unavailable" : `${active.trades_used} / 4`} />
      <Fact label="Simulated Clock (ET)" value={active?.simulated_clock ? `${new Date(active.simulated_clock).toLocaleString("en-US", { timeZone: "America/New_York" })} ET` : "Not started"} /><Fact label="Session Progress" value={status?.sessions ? `${active?.session_index ?? 0} / ${status.sessions.length}` : "Not started"} /><Fact label="Nancy State" value={active?.nancy_state ?? active?.state ?? status?.state ?? "IDLE"} /><Fact label="Risk Meter" value={active?.risk ? `${active.risk.level} / ${active.risk.score}` : "Unavailable"} />
    </div>
    <div className="monthly-scenarios" role="tablist" aria-label="Historical execution results">{["baseline", "adverse", "favorable"].map(name => <button type="button" role="tab" aria-selected={selected === name} className={selected === name ? "selected" : ""} key={name} onClick={() => setSelected(name)}>{name}<strong>{dollars(status?.scenarios[name]?.net_pnl)}</strong></button>)}</div>
    <div className="monthly-charts"><Plot title="Historical Equity" rows={active?.curve.map(p => p.equity) ?? []} /><Plot title={active?.chart_symbol ? `${active.chart_symbol} Closed Historical Bars` : "Historical Chart"} rows={active?.chart?.map(p => p.close) ?? []} /></div>
    <div className="monthly-tables"><div><h3>Open Historical Positions</h3><div className="monthly-table-scroll"><table><thead><tr><th>Symbol</th><th>Qty</th><th>Entry</th><th>Stop / Target</th><th>Management</th></tr></thead><tbody>{active?.positions?.map(p => <tr key={p.symbol}><td>{p.symbol}</td><td>{p.qty}</td><td>{dollars(p.entry_price)}</td><td>{dollars(p.stop_price)} / {dollars(p.target_price)}</td><td>{p.last_action}</td></tr>)}</tbody></table></div>{!active?.positions?.length && <p>No historical positions.</p>}</div>
      <div><h3>Orders / Fills</h3><div className="monthly-table-scroll"><table><thead><tr><th>Symbol</th><th>Side</th><th>Filled / Qty</th><th>Price</th><th>Status</th></tr></thead><tbody>{active?.orders?.map((o, i) => <tr key={i}><td>{o.symbol}</td><td>{o.side}</td><td>{o.filled_qty} / {o.qty}</td><td>{dollars(o.filled_avg_price)}</td><td>{o.status}</td></tr>)}</tbody></table></div>{!active?.orders?.length && <p>No historical orders transmitted or simulated.</p>}</div></div>
    <h3>Composite Opportunities / Explanations</h3>{active?.opportunities?.map(o => <details key={o.symbol} className="monthly-signal"><summary>{o.symbol} | Score {o.opportunity_score} | Confidence {o.confidence} | {o.high_conviction_eligible ? "High Conviction" : "Normal"} | {o.approval_status}</summary><pre>{JSON.stringify(o.opportunity_score_breakdown, null, 2)}</pre></details>)}{!active?.opportunities?.length && <p>No historical signals evaluated.</p>}
    {active?.metrics && <div className="monthly-facts"><Fact label="Completed Trades" value={`${active.metrics.total_trades} (${active.metrics.winning_trades} W / ${active.metrics.losing_trades} L)`} /><Fact label="Expectancy" value={dollars(active.metrics.expectancy)} /><Fact label="Profit Factor" value={active.metrics.profit_factor?.toFixed(2) ?? "Insufficient sample"} /><Fact label="Fees / Slippage" value={`${dollars(active.metrics.fees)} / ${dollars(active.metrics.slippage)}`} /><Fact label="Ledger" value={active.metrics.reconciliation.reconciled ? "Reconciled" : "INVALID"} /><p>{active.metrics.sample_warning}</p></div>}
    {status?.freeze && <div className="monthly-freeze"><span>Frozen profile <strong>{status.freeze.risk_profile}</strong></span><span>Git <code>{status.freeze.git_sha.slice(0, 12)}</code></span><span>Settings <code>{status.freeze.settings_hash.slice(0, 16)}</code></span><span>Broker transmissions <strong>{status.broker_orders_transmitted ?? 0}</strong></span><span>Official Validation <strong>{status.official_validation}</strong></span></div>}
  </section>;
}

function Fact({ label, value }: { label: string; value: string }) { return <div><span>{label}</span><strong>{value}</strong></div>; }
function Plot({ title, rows }: { title: string; rows: number[] }) {
  const low = Math.min(...rows), high = Math.max(...rows);
  const points = rows.map((value, i) => `${(i / Math.max(rows.length - 1, 1)) * 600},${100 - ((value - low) / (high - low || 1)) * 85}`).join(" ");
  return <div className="monthly-plot"><h3>{title}</h3>{rows.length ? <svg viewBox="0 0 600 110" role="img" aria-label={title} preserveAspectRatio="none"><polyline points={points} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" /></svg> : <div className="monthly-chart-empty">Real historical data unavailable</div>}</div>;
}
