import { FormEvent, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, ApiError, Booking, errorText, Quote, TimelineData } from "../api";
import { useAuth, useCluster } from "../App";

/** What a script needs to work on its own slice when the job is split across GPUs. */
const SHARD_SNIPPET = `import os
part = int(os.environ.get("CAMPUSGPU_SHARD_INDEX", 0))   # 0, 1, 2, ...
parts = int(os.environ.get("CAMPUSGPU_SHARD_COUNT", 1))
my_items = items[part::parts]   # every part gets a different slice
`;
import { CopyButton, Notice, Timeline } from "../components";
import { credits, cx, fmtDuration, fmtIn, fmtWhen, localDateValue, newRequestId, shortGpuName, usePoll } from "../util";

const DURATIONS = [15, 30, 45, 60, 90, 120, 180, 240, 360, 480, 720];
const MEMORY = [0, 8, 12, 16, 24, 40, 80];

function nextSlot(): Date {
  const d = new Date(Date.now() + 15 * 60_000);
  d.setSeconds(0, 0);
  d.setMinutes(Math.ceil(d.getMinutes() / 15) * 15);
  return d;
}

function hhmm(d: Date): string {
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function defaultCommand(name: string): string {
  const low = name.toLowerCase();
  if (low.endsWith(".py")) return `python "${name}"`;
  if (low.endsWith(".ipynb")) return `python -m jupyter nbconvert --to notebook --execute --output-dir output "${name}"`;
  if (low.endsWith(".zip")) return "python main.py";
  return "";
}

export default function Book() {
  const { me, refresh } = useAuth();
  const { overview } = useCluster();
  const navigate = useNavigate();
  const [params] = useSearchParams();

  const [kind, setKind] = useState<"script" | "jupyter">("script");
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [command, setCommand] = useState("");
  const [commandEdited, setCommandEdited] = useState(false);
  const [image, setImage] = useState("");
  const [gpus, setGpus] = useState(1);
  const [minutes, setMinutes] = useState(60);
  const [when, setWhen] = useState<"asap" | "reserve">("asap");
  const first = nextSlot();
  const [day, setDay] = useState(localDateValue(first));
  const [time, setTime] = useState(hhmm(first));
  const [memGb, setMemGb] = useState(0);
  const [model, setModel] = useState("");
  const [nodeId, setNodeId] = useState<string>(params.get("node") ?? "");
  const [quote, setQuote] = useState<Quote | null>(null);
  const [quoteError, setQuoteError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [suggestion, setSuggestion] = useState<{ start_at: string; node: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [beat, setBeat] = useState(0);
  const [tried, setTried] = useState(false);
  const [requestId] = useState(newRequestId);
  const [perGpu, setPerGpu] = useState(true);
  // How the script runs: once, once per line of settings (sweep), or split into parts (data parallel).
  const [spread, setSpread] = useState<"one" | "sweep" | "split">("one");
  const [variants, setVariants] = useState("--lr 0.1\n--lr 0.01\n--lr 0.001");
  const [parts, setParts] = useState(3);
  const runLines = spread === "sweep" && kind === "script" ? variants.split("\n").map((l) => l.trim()).filter(Boolean) : [];
  const splitParts = spread === "split" && kind === "script" ? parts : 0;
  const runs = Math.max(1, runLines.length, splitParts);

  const timeline = usePoll(() => api.get<TimelineData>("/api/cluster/timeline?hours=24&back=1"), 15000);

  const startIso = useMemo(() => {
    const d = new Date(`${day}T${time}:00`);
    return Number.isNaN(d.getTime()) ? null : d.toISOString();
  }, [day, time]);

  const days = useMemo(() => {
    const out: { value: string; label: string }[] = [];
    for (let i = 0; i < 7; i++) {
      const d = new Date();
      d.setDate(d.getDate() + i);
      out.push({ value: localDateValue(d), label: i === 0 ? "Today" : i === 1 ? "Tomorrow" : d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "short" }) });
    }
    return out;
  }, []);

  const times = useMemo(() => {
    const out: string[] = [];
    const now = Date.now();
    for (let m = 0; m < 24 * 60; m += 15) {
      const value = `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
      if (new Date(`${day}T${value}:00`).getTime() > now) out.push(value);
    }
    return out;
  }, [day, beat]);

  useEffect(() => {
    if (times.length && !times.includes(time)) setTime(times[0]);
  }, [times, time]);

  useEffect(() => {
    const t = window.setInterval(() => setBeat((b) => b + 1), 15000);
    return () => window.clearInterval(t);
  }, []);

  // GPU models I may use, with their price range (credits per GPU-hour)
  const models = useMemo(() => {
    const rates = new Map<string, number[]>();
    overview?.nodes.filter((n) => n.usable !== false).forEach((n) => n.gpus.forEach((g) => {
      const key = shortGpuName(g.name);
      rates.set(key, [...(rates.get(key) ?? []), n.rate]);
    }));
    return [...rates.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([name, r]) => {
      const lo = Math.min(...r), hi = Math.max(...r);
      return { name, price: lo === hi ? `${lo}` : `${lo} to ${hi}` };
    });
  }, [overview]);

  useEffect(() => {
    if (when === "reserve" && !startIso) return;
    const body = {
      mode: when, gpus, minutes, start_at: when === "reserve" ? startIso : null, workload_type: kind,
      min_memory_gb: memGb, model, node_id: nodeId ? Number(nodeId) : null,
    };
    const t = window.setTimeout(async () => {
      try {
        setQuote(await api.post<Quote>("/api/quote", body));
        setQuoteError(null);
      } catch (e) {
        setQuoteError(errorText(e));
      }
    }, 250);
    return () => window.clearTimeout(t);
  }, [when, gpus, minutes, startIso, kind, memGb, model, nodeId, beat]);

  const onFile = (f: File | null) => {
    setFile(f);
    if (f && !commandEdited) setCommand(defaultCommand(f.name));
    if (f && !title) setTitle(f.name.replace(/\.(py|zip|ipynb)$/i, ""));
  };

  const needCommand = kind === "script" && !command.trim();
  const canSubmit = me.status === "active" && !busy && !needCommand && Boolean(quote?.ok);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (!canSubmit) return;
    setBusy(true);
    setSubmitError(null);
    setSuggestion(null);
    const fd = new FormData();
    fd.set("mode", when);
    fd.set("gpus", String(gpus));
    fd.set("minutes", String(minutes));
    if (when === "reserve" && startIso) fd.set("start_at", startIso);
    fd.set("workload_type", kind);
    fd.set("title", title);
    fd.set("command", kind === "script" ? command : "");
    fd.set("image", image);
    fd.set("min_memory_gb", String(memGb));
    fd.set("model", model);
    if (nodeId) fd.set("node_id", nodeId);
    if (kind === "script" && file) fd.set("bundle", file);
    fd.set("request_id", requestId);
    if (kind === "script" && gpus > 1 && perGpu) fd.set("one_process_per_gpu", "true");
    if (runLines.length > 0) fd.set("variants", runLines.join("\n"));
    if (splitParts > 0) fd.set("shards", String(splitParts));
    try {
      const b = await api.post<Booking>("/api/bookings", fd);
      await refresh();
      navigate(b.group_id ? `/runs/${b.group_id}` : `/sessions/${b.id}`);
    } catch (err) {
      setSubmitError(errorText(err));
      if (err instanceof ApiError && err.data && typeof err.data === "object" && "suggestion" in err.data) {
        setSuggestion((err.data as { suggestion: { start_at: string; node: string } }).suggestion);
      }
      setBeat((b) => b + 1);
    } finally {
      setBusy(false);
    }
  };

  const applySuggestion = (s: { start_at: string }) => {
    const d = new Date(s.start_at);
    setWhen("reserve");
    setDay(localDateValue(d));
    setTime(hhmm(d));
    setSuggestion(null);
    setSubmitError(null);
  };

  const total = quote?.ok ? quote.price * runs : 0;
  const after = me.balance - total;
  const ghost = runs === 1 && quote?.ok && quote.start_at && quote.end_at && quote.gpu_ids ? { start: quote.start_at, end: quote.end_at, gpuIds: quote.gpu_ids } : null;
  const action = !quote?.ok ? "Book"
    : runs > 1 ? `Start ${runs} ${splitParts ? "parts" : "runs"} for ${credits(total)}`
    : when === "reserve" ? `Reserve for ${credits(quote.price)}` : quote.queued ? "Join the queue" : `Start now for ${credits(quote.price)}`;

  return (
    <div className="page">
      <div className="page__head">
        <div>
          <h1 className="page__title">Book a GPU</h1>
          <p className="page__lead">Pick what to run, how many GPUs and for how long. The price updates as you go.</p>
        </div>
      </div>

      <form className="book" onSubmit={submit}>
        <div className="book__form">
          <fieldset className="group">
            <legend className="group__title">What do you want to run?</legend>
            <div className="choice">
              <label className={cx("choice__opt", kind === "script" && "choice__opt--on")}>
                <input type="radio" name="kind" checked={kind === "script"} onChange={() => setKind("script")} />
                <span className="choice__name">A Python script</span>
                <span className="choice__hint">Upload a .py file, a notebook or a .zip of your project. It runs unattended and you download the results.</span>
              </label>
              <label className={cx("choice__opt", kind === "jupyter" && "choice__opt--on")}>
                <input type="radio" name="kind" checked={kind === "jupyter"} onChange={() => setKind("jupyter")} />
                <span className="choice__name">JupyterLab</span>
                <span className="choice__hint">A notebook in your browser, running on the lab PC. Your files are saved as results when the session ends.</span>
              </label>
            </div>

            <label className="field">
              <span className="field__label">Name</span>
              <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder={kind === "jupyter" ? "JupyterLab" : "For example: ResNet fine-tuning"} maxLength={200} />
            </label>

            {kind === "script" && (
              <>
                <label className="field">
                  <span className="field__label">Your code</span>
                  <input type="file" accept=".py,.zip,.ipynb" onChange={(e) => onFile(e.target.files?.[0] ?? null)} />
                  <span className="field__hint">Write results to the <code>output</code> folder (its path is in <code>CAMPUSGPU_OUTPUT</code>). Up to 100 MB.</span>
                </label>
                <label className="field">
                  <span className="field__label">Command</span>
                  <input className="input--code" value={command} onChange={(e) => { setCommand(e.target.value); setCommandEdited(true); }} placeholder="python train.py --epochs 10" spellCheck={false} />
                  <span className={cx("field__hint", tried && needCommand && "field__hint--warn")}>
                    {needCommand ? "Upload your code or type the command to run." : "Runs in the folder with your files. A leading python uses the lab PC's Python."}
                  </span>
                </label>
                <div className="field" role="radiogroup" aria-labelledby="spread-label">
                  <span className="field__label" id="spread-label">Use several GPUs at the same time?</span>
                  <label className="check">
                    <input type="radio" name="spread" checked={spread === "one"} onChange={() => setSpread("one")} />
                    <span>No, run it once</span>
                  </label>
                  <label className="check">
                    <input type="radio" name="spread" checked={spread === "sweep"} onChange={() => setSpread("sweep")} />
                    <span>Try several settings at once (one GPU per setting)</span>
                  </label>
                  <label className="check">
                    <input type="radio" name="spread" checked={spread === "split"} onChange={() => setSpread("split")} />
                    <span>Split the work across several GPUs (each GPU does a part of the data)</span>
                  </label>
                </div>
                {spread === "sweep" && (
                  <label className="field">
                    <span className="field__label">One line per run</span>
                    <textarea className="input--code" rows={4} value={variants} onChange={(e) => setVariants(e.target.value)} spellCheck={false} />
                    <span className="field__hint">
                      Each line is added to the command and runs as its own job on its own GPU, on whichever computers are free, all at the same time.
                      {runLines.length > 0 && ` ${runLines.length} run${runLines.length === 1 ? "" : "s"}.`}
                    </span>
                  </label>
                )}
                {spread === "split" && (
                  <label className="field">
                    <span className="field__label">Number of parts</span>
                    <input className="input--small" type="number" min={2} max={8} value={parts}
                      onChange={(e) => setParts(Math.max(2, Math.min(8, Number(e.target.value) || 2)))} />
                    <span className="field__hint">
                      The same script runs {parts} times at once, each on its own GPU, often on different computers. Add these
                      lines so each part only works on its own slice of your data. Write your table to <code>output/results.csv</code>:
                      the download merges every part into one file. If a computer goes offline, its part re-runs on another GPU.
                    </span>
                  </label>
                )}
                {spread === "split" && (
                  <div className="snippet">
                    <pre className="input--code">{SHARD_SNIPPET}</pre>
                    <CopyButton text={SHARD_SNIPPET} label="Copy code" />
                  </div>
                )}
              </>
            )}
          </fieldset>

          <fieldset className="group">
            <legend className="group__title">How much and how long</legend>
            <div className="row">
              <div className="field">
                <span className="field__label" id="gpus-label">GPUs</span>
                <div className="stepper" role="group" aria-labelledby="gpus-label">
                  <button type="button" onClick={() => setGpus(Math.max(1, gpus - 1))} aria-label="One GPU less" disabled={gpus <= 1}>-</button>
                  <output aria-live="polite">{gpus}</output>
                  <button type="button" onClick={() => setGpus(Math.min(4, gpus + 1))} aria-label="One GPU more" disabled={gpus >= 4}>+</button>
                </div>
                <span className="field__hint">{runs > 1 ? "For each run." : "All on the same lab PC."}</span>
              </div>
              <label className="field">
                <span className="field__label">Duration</span>
                <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
                  {DURATIONS.map((m) => <option key={m} value={m}>{fmtDuration(m)}</option>)}
                </select>
                <span className="field__hint">The job is stopped when the time is up.</span>
              </label>
            </div>
            {kind === "script" && gpus > 1 && (
              <label className="check">
                <input type="checkbox" checked={perGpu} onChange={(e) => setPerGpu(e.target.checked)} />
                <span>Use all {gpus} GPUs together: start one process per GPU with torchrun (PyTorch DistributedDataParallel)</span>
              </label>
            )}
          </fieldset>

          <fieldset className="group">
            <legend className="group__title">When</legend>
            <div className="choice choice--inline">
              <label className={cx("choice__opt", when === "asap" && "choice__opt--on")}>
                <input type="radio" name="when" checked={when === "asap"} onChange={() => setWhen("asap")} />
                <span className="choice__name">As soon as possible</span>
                <span className="choice__hint">Starts now if a GPU is free, otherwise waits in the queue.</span>
              </label>
              <label className={cx("choice__opt", when === "reserve" && "choice__opt--on")}>
                <input type="radio" name="when" checked={when === "reserve"} onChange={() => setWhen("reserve")} />
                <span className="choice__name">At a set time</span>
                <span className="choice__hint">Reserve a slot up to a week ahead.</span>
              </label>
            </div>
            {when === "reserve" && (
              <div className="row">
                <label className="field">
                  <span className="field__label">Day</span>
                  <select value={day} onChange={(e) => setDay(e.target.value)}>
                    {days.map((d) => <option key={d.value} value={d.value}>{d.label}</option>)}
                  </select>
                </label>
                <label className="field">
                  <span className="field__label">Start time</span>
                  <select value={time} onChange={(e) => setTime(e.target.value)}>
                    {times.map((t) => <option key={t} value={t}>{t}</option>)}
                  </select>
                </label>
              </div>
            )}
          </fieldset>

          <details className="group group--more">
            <summary className="group__title">More options</summary>
            <div className="row">
              <label className="field">
                <span className="field__label">GPU memory, at least</span>
                <select value={memGb} onChange={(e) => setMemGb(Number(e.target.value))}>
                  {MEMORY.map((m) => <option key={m} value={m}>{m === 0 ? "Any" : `${m} GB`}</option>)}
                </select>
              </label>
              <label className="field">
                <span className="field__label">GPU model</span>
                <select value={model} onChange={(e) => setModel(e.target.value)}>
                  <option value="">Any</option>
                  {models.map((m) => <option key={m.name} value={m.name}>{m.name}, {m.price} credits per hour</option>)}
                </select>
              </label>
              <label className="field">
                <span className="field__label">Lab PC</span>
                <select value={nodeId} onChange={(e) => setNodeId(e.target.value)}>
                  <option value="">Any free lab PC</option>
                  {overview?.nodes.filter((n) => n.usable !== false).map((n) => (
                    <option key={n.id} value={n.id}>{n.name}{n.lab ? ` (${n.lab})` : ""}, {n.rate} credits per GPU-hour</option>
                  ))}
                </select>
              </label>
            </div>
            <label className="field">
              <span className="field__label">Docker image</span>
              <input className="input--code" value={image} onChange={(e) => setImage(e.target.value)} placeholder="Only for lab PCs that run jobs in Docker, e.g. pytorch/pytorch:latest" spellCheck={false} />
            </label>
          </details>
        </div>

        <aside className="book__summary" aria-live="polite">
          <h2 className="summary__title">Your booking</h2>
          {quoteError && <Notice kind="error">{quoteError}</Notice>}
          {quote && !quote.ok && (
            <Notice kind="warn">
              {quote.message}
              {quote.suggestion && (
                <> The nearest free slot is {fmtWhen(quote.suggestion.start_at)} on {quote.suggestion.node}.{" "}
                  <button type="button" className="linkbtn" onClick={() => applySuggestion(quote.suggestion!)}>Use that time</button>
                </>
              )}
            </Notice>
          )}
          {quote?.ok && (
            <dl className="facts">
              <dt>Price</dt>
              <dd className="facts__price">{credits(total)}{runs > 1 && <span className="table__sub">{runs} {splitParts ? "parts" : "runs"} at {credits(quote.price)} each</span>}</dd>
              <dt>{quote.queued ? "Expected start" : "Starts"}</dt>
              <dd>
                {quote.queued
                  ? quote.start_at ? `${fmtWhen(quote.start_at)} (${fmtIn(quote.start_at)}), when a GPU frees up` : "When a matching GPU frees up"
                  : when === "asap" ? "Right away" : fmtWhen(quote.start_at)}
              </dd>
              <dt>Runs on</dt>
              <dd>{quote.node ?? "The first lab PC that fits"}</dd>
              <dt>Ends</dt>
              <dd>{quote.end_at ? `${fmtWhen(quote.end_at)}, after ${fmtDuration(minutes)}` : `After ${fmtDuration(minutes)}`}</dd>
              <dt>Balance after</dt>
              <dd className={cx(after < 0 && "facts__neg")}>{credits(after)}</dd>
            </dl>
          )}
          {quote?.ok && quote.queued && <p className="small muted">Nothing is charged while you wait. The credits are held and you can leave the queue at any time.</p>}
          {quote?.ok && after < 0 && <p className="small">Not enough credits. <Link to="/credits">Add credits</Link></p>}
          {submitError && (
            <Notice kind="error">
              {submitError}
              {suggestion && (
                <> The nearest free slot is {fmtWhen(suggestion.start_at)} on {suggestion.node}.{" "}
                  <button type="button" className="linkbtn" onClick={() => applySuggestion(suggestion)}>Use that time</button>
                </>
              )}
            </Notice>
          )}
          {needCommand && <p className="small muted">Add your code above to book.</p>}
          <button className="btn btn--primary btn--block" disabled={busy || me.status !== "active" || !quote?.ok || after < 0}>{busy ? "Booking" : action}</button>
          <p className="small muted">Finish early and the unused 15-minute blocks come back to you.</p>
        </aside>
      </form>

      <section className="section">
        <h2 className="section__title">Next 24 hours</h2>
        {timeline.data ? <Timeline data={timeline.data} ghost={ghost} /> : <p className="muted">Loading bookings</p>}
      </section>
    </div>
  );
}
