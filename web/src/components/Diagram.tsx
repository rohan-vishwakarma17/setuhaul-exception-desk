import { useEffect, useState } from "react";

let nextId = 0;
const loadMermaid = () => import("mermaid").then(({ default: mermaid }) => {
  mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "neutral", fontFamily: "DM Sans, sans-serif" });
  return mermaid;
});
let engine: ReturnType<typeof loadMermaid> | undefined;

export default function Diagram({ source }: { source: string }) {
  const [svg, setSvg] = useState("");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setSvg("");
    setFailed(false);
    async function render() {
      try {
        const mermaid = await (engine ??= loadMermaid());
        await document.fonts.ready;
        // Parse first so an invalid document cannot leave Mermaid's error SVG in the page.
        await mermaid.parse(source);
        if (cancelled) return;
        const { svg } = await mermaid.render(`doc-diagram-${++nextId}`, source);
        if (!cancelled) setSvg(svg);
      } catch {
        if (!cancelled) setFailed(true);
      }
    }
    void render();
    return () => { cancelled = true; };
  }, [source]);

  if (failed) return <div role="status"><p>Unable to display this diagram.</p><pre><code>{source}</code></pre></div>;
  if (!svg) return <p role="status">Loading diagram…</p>;
  return <figure className="doc-diagram" aria-label="Documentation diagram"
    dangerouslySetInnerHTML={{ __html: svg }} />;
}
