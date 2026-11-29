import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";
import { session, signOut } from "./api";
import SignIn from "./pages/SignIn";
import Driver from "./pages/Driver";
import Coordinator from "./pages/Coordinator";
import Warehouse from "./pages/Warehouse";
import Manage from "./pages/Manage";
import Conversations from "./pages/Conversations";
import DriverLogin from "./pages/DriverLogin";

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
    <div className="shell driver-shell">
      <header className="topbar">
        <span className="brand">SetuHaul <span className="brand-sub">driver</span></span>
        <span className="who">{s.me.label ?? `Driver ${s.me.driver_id}`}</span>
        <button className="link" onClick={async () => { await signOut(); force((x) => x + 1); }}>Sign out</button>
      </header>
      <main id="main"><Driver /></main>
    </div>
  );
}

function App() {
  const hash = useHash();
  if (location.pathname.startsWith("/driver")) return <DriverApp />;
  const s = session();
  if (!s || hash === "#/" || s.me.role === "DRIVER") return <SignIn />;
  const role = s.me.role;
  const staff = role === "COORDINATOR" || role === "DEMO_ADMIN";
  const page =
    role === "WAREHOUSE" ? <Warehouse /> : hash.startsWith("#/manage") ? <Manage /> : hash.startsWith("#/conversations") ? <Conversations /> : <Coordinator />;
  return (
    <div className="shell">
      <header className="topbar">
        <a className="brand" href="#/" onClick={(e) => { e.preventDefault(); void signOut(); }} aria-label="Sign out and switch identity">
          SetuHaul <span className="brand-sub">exception desk</span>
        </a>
        {staff && (
          <nav className="nav" aria-label="Sections">
            <a href="#/desk" aria-current={!hash.startsWith("#/manage") && !hash.startsWith("#/conversations") ? "page" : undefined}>Exceptions</a>
            <a href="#/conversations" aria-current={hash.startsWith("#/conversations") ? "page" : undefined}>Driver chats</a>
            <a href="#/manage" aria-current={hash.startsWith("#/manage") ? "page" : undefined}>Manage</a>
          </nav>
        )}
        <span className="who" title={s.me.principal_id}>
          {role === "DRIVER" ? `Driver ${s.me.driver_id}` : role === "WAREHOUSE" ? `Warehouse sandbox · ${s.me.facility_id}` : role === "DEMO_ADMIN" ? "Demo admin" : `Coordinator · ${s.me.facility_id}`}
        </span>
        <button className="link" onClick={() => void signOut()}>Sign out</button>
      </header>
      <main id="main">{page}</main>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
