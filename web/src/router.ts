import { useEffect, useState } from "react";

// Hash routes (#/today, #/job/<key>) so the server only ever serves index.html.
export function useRoute(): string[] {
  const read = () => (window.location.hash.replace(/^#\/?/, "") || "today").split("/");
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const on = () => setRoute(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}

export function go(path: string) {
  window.location.hash = "#/" + path;
}
