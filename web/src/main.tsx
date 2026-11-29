import { lazy, StrictMode, Suspense, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "@fontsource/dm-sans/700.css";
import "@fontsource/barlow-condensed/500.css";
import "@fontsource/barlow-condensed/600.css";
import "@fontsource/azeret-mono/400.css";
import "@fontsource/azeret-mono/600.css";
import "./styles.css";
import { session, signOut } from "./api";
import { DriverShell, StaffShell } from "./components/Shell";
import SignIn from "./pages/SignIn";
import Driver from "./pages/Driver";
import DriverLogin from "./pages/DriverLogin";
// Staff pages load on demand: the driver app on a phone downloads only the chat.
const ControlTower = lazy(() => import("./pages/ControlTower"));
const Escalations = lazy(() => import("./pages/Escalations"));
const Conversations = lazy(() => import("./pages/Conversations"));
const Scheduler = lazy(() => import("./pages/Scheduler"));
const Phases = lazy(() => import("./pages/Phases"));
const Manage = lazy(() => import("./pages/Manage"));
const Warehouse = lazy(() => import("./pages/Warehouse"));
const Loading = () => <p className="text-sm text-muted-foreground">Loading…</p>;

function useHash() {
  const [hash, setHash] = useState(location.hash || "#/");
  useEffect(() => {
    const on = () => setHash(location.hash || "#/");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

/** /driver — the driver app: phone login only, then the chat. Separate from the coordinator portal. */
function DriverApp() {
  const [, force] = useState(0);
  useHash();
  const s = session();
  if (!s || s.me.role !== "DRIVER") return <DriverLogin onSignedIn={() => force((x) => x + 1)} />;
  return (
    <DriverShell label={s.me.label ?? `Driver ${s.me.driver_id}`} onSignOut={async () => { await signOut(); force((x) => x + 1); }}>
      <Driver />
    </DriverShell>
  );
}

function App() {
  const hash = useHash();
  if (location.pathname.startsWith("/driver")) return <DriverApp />;
  const s = session();
  if (!s || hash === "#/" || s.me.role === "DRIVER") return <SignIn />;
  if (s.me.role === "WAREHOUSE") return <StaffShell hash={hash}><Suspense fallback={<Loading />}><div className="legacy"><Warehouse /></div></Suspense></StaffShell>;
  const page =
    hash.startsWith("#/escalations") || hash.startsWith("#/desk") ? <Escalations />
    : hash.startsWith("#/conversations") ? <Conversations />
    : hash.startsWith("#/scheduler") ? <Scheduler />
    : hash.startsWith("#/manage") ? <div className={s.me.role === "REVIEWER" ? "legacy readonly" : "legacy"}><Manage /></div>
    : hash.startsWith("#/phases") ? <Phases />
    : <ControlTower />;
  return <StaffShell hash={hash}><Suspense fallback={<Loading />}>{page}</Suspense></StaffShell>;
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
