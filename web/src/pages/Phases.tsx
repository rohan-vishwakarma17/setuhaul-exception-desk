import { isValidElement, useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { BookOpen, FileText } from "lucide-react";
import { api } from "../api";
import { Alert, Eyebrow } from "../components/ui";
import { cn } from "../lib/utils";
import Diagram from "../components/Diagram";

const PHASES = [
  { n: 1, name: "Frame", what: "Data audit with runnable queries, the manual process, what the snapshot cannot tell us.", doc: "problem" },
  { n: 2, name: "Bookings correct", what: "One feasibility function; dock time claimed under a lock + exclusion constraint; old booking kept until a replacement commits.", doc: "booking" },
  { n: 3, name: "One journey", what: "Driver chat in any language → ETA, options, booking; escalation to a coordinator with owner and due time.", doc: "decisions" },
  { n: 4, name: "Break & evaluate", what: "14 scenarios, live-model evaluation, failure drills, load run, browser smoke.", doc: "evaluation" },
  { n: 5, name: "Package", what: "Hosted on Vercel + Supabase, architecture, client readout.", doc: "readout" },
];

export default function Phases() {
  const [idx, setIdx] = useState<any[]>([]);
  const [key, setKey] = useState(() => location.hash.split("/")[2] || "decisions");
  const [doc, setDoc] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => { api("/api/coordinator/docs").then((r) => setIdx(r.docs)).catch((e) => setErr(e.message)); }, []);
  useEffect(() => {
    const onHashChange = () => setKey(location.hash.split("/")[2] || "decisions");
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);
  useEffect(() => {
    let cancelled = false;
    setDoc(null);
    setErr(null);
    api(`/api/coordinator/docs/${key}`)
      .then((value) => { if (!cancelled) setDoc(value); })
      .catch((e) => { if (!cancelled) setErr(e.message); });
    history.replaceState(null, "", `#/phases/${key}`);
    return () => { cancelled = true; };
  }, [key]);

  const fileToKey = Object.fromEntries(idx.map((d) => [d.file, d.key]));

  return (
    <div className="space-y-6">
      <header className="border-b pb-5">
        <Eyebrow>Challenge phases · decision register · readout</Eyebrow>
        <h1 className="mt-1 text-4xl leading-none sm:text-5xl">Phases &amp; Docs</h1>
      </header>

      <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        {PHASES.map((p) => (
          <button key={p.n} type="button" onClick={() => setKey(p.doc)}
            className={cn("copper-card cursor-pointer border bg-card p-4 text-left", key === p.doc && "border-primary")}>
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-primary">Phase {p.n}</div>
            <div className="mt-1 font-display text-xl font-semibold leading-tight">{p.name}</div>
            <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">{p.what}</p>
          </button>
        ))}
      </section>

      {err && <Alert>{err}</Alert>}

      <section className="grid gap-6 lg:grid-cols-[240px_1fr]">
        <nav className="h-fit border bg-card" aria-label="Documents">
          <div className="border-b px-4 py-2.5 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground"><BookOpen className="mr-1 inline h-3.5 w-3.5" /> Documents</div>
          <ul>
            {idx.map((d) => (
              <li key={d.key}>
                <button type="button" onClick={() => setKey(d.key)} aria-current={key === d.key ? "page" : undefined}
                  className={cn("flex w-full cursor-pointer items-center gap-2 border-b border-border/50 px-4 py-2.5 text-left text-xs last:border-0",
                    key === d.key ? "bg-accent font-semibold text-accent-foreground" : "text-muted-foreground hover:bg-muted/40 hover:text-foreground")}>
                  <FileText className="h-3.5 w-3.5 shrink-0" /> {d.title}
                </button>
              </li>
            ))}
          </ul>
        </nav>
        <article className="prose-doc min-w-0 border bg-card p-5 sm:p-8">
          {!doc ? <p className="text-sm text-muted-foreground">{err ? "This document could not be loaded. Choose another document or reload the page." : "Loading…"}</p> : (
            <ReactMarkdown remarkPlugins={[remarkGfm]}
              components={{
                pre: ({ children }) => {
                  if (isValidElement<{ className?: string; children?: React.ReactNode }>(children)
                    && children.props.className === "language-mermaid") {
                    return <Diagram source={String(children.props.children).trim()} />;
                  }
                  return <pre>{children}</pre>;
                },
                a: ({ href, children }) => {
                  const file = href?.split("/").pop()?.split("#")[0] ?? "";
                  if (fileToKey[file]) return <a href={`#/phases/${fileToKey[file]}`} onClick={(e) => { e.preventDefault(); setKey(fileToKey[file]); }}>{children}</a>;
                  if (href?.startsWith("http")) return <a href={href} target="_blank" rel="noreferrer noopener">{children}</a>;
                  return <span title={href} className="underline decoration-dotted">{children}</span>;   // repo-relative link: not served here
                },
                img: ({ alt }) => <span className="text-muted-foreground">[image: {alt}]</span>,
              }}>
              {doc.markdown}
            </ReactMarkdown>
          )}
        </article>
      </section>
    </div>
  );
}
