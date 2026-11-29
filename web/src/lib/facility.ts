import { useEffect, useState } from "react";
import { session } from "../api";

const KEY = "setuhaul.facility";
export const FACILITIES: Record<string, string> = { "FAC-JAI-01": "Jaipur DC", "FAC-GGN-01": "Gurugram cross-dock" };

/** The facility the workbench is looking at: a coordinator's own; a demo admin can switch (kept for the tab session). */
/** Read-only reviewer: sees every page and facility, every write is refused by the server. */
export const isReviewer = () => session()?.me.role === "REVIEWER";
const allFacilities = () => ["DEMO_ADMIN", "REVIEWER"].includes(session()?.me.role ?? "");

export function useFacility(): [string, (f: string) => void] {
  const me = session()?.me;
  const initial = allFacilities() ? sessionStorage.getItem(KEY) ?? "FAC-JAI-01" : me?.facility_id ?? "FAC-JAI-01";
  const [fid, setFid] = useState(initial);
  useEffect(() => {
    const on = () => setFid(sessionStorage.getItem(KEY) ?? "FAC-JAI-01");
    window.addEventListener("setuhaul:facility", on);
    return () => window.removeEventListener("setuhaul:facility", on);
  }, []);
  const set = (f: string) => { sessionStorage.setItem(KEY, f); window.dispatchEvent(new Event("setuhaul:facility")); };
  return [allFacilities() ? fid : me?.facility_id ?? fid, set];
}
