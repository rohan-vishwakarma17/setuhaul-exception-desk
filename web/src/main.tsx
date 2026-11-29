import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";
import { session, signOut } from "./api";
import SignIn from "./pages/SignIn";
import Driver from "./pages/Driver";
import Coordinator from "./pages/Coordinator";
import Warehouse from "./pages/Warehouse";
import Manage from "./pages/Manage";

function useHash() {
  const [hash, setHash] = useState(location.hash || "#/");
  useEffect(() => {
    const on = () => setHash(location.hash || "#/");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

function App() {
  const hash = useHash();
  const s = session();
  if (!s || hash === "#/") return <SignIn />;
  const role = s.me.role;
  const staff = role === "COORDINATOR" || role === "DEMO_ADMIN";
  const page =
    role === "DRIVER" ? <Driver /> : role === "WAREHOUSE" ? <Warehouse /> : hash.startsWith("#/manage") ? <Manage /> : <Coordinator />;
  return (
    <div className="shell">
      <header className="topbar">
        <a className="brand" href="#/" onClick={(e) => { e.preventDefault(); void signOut(); }} aria-label="Sign out and switch identity">
          SetuHaul <span className="brand-sub">exception desk</span>
        </a>
        {staff && (
          <nav className="nav" aria-label="Sections">
            <a href="#/desk" aria-current={!hash.startsWith("#/manage") ? "page" : undefined}>Exceptions</a>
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
