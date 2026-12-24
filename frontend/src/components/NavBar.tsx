import Link from "next/link";
import { usePathname } from "next/navigation";

const LINKS = [
  ["/overview", "Overview"],
  ["/pipelines", "Pipelines"],
  ["/incidents", "Incidents"],
  ["/recovery", "Recovery"],
  ["/simulation", "Simulation"],
  ["/demo", "Public demo"],
] as const;

/** Left rail on wide screens, top bar on narrow ones (styles/operator.css). */
export function NavBar() {
  const path = usePathname();
  return (
    <nav aria-label="Primary" className="app-nav">
      <span className="brand">DataOps AI</span>
      {LINKS.map(([href, label]) => {
        const current = path === href || path?.startsWith(`${href}/`) ? "page" : undefined;
        // the demo never restores a session, so leave it with a full page load
        return href === "/demo" ? (
          <a key={href} href={href} className="app-nav-demo">
            {label}
          </a>
        ) : (
          <Link key={href} href={href} aria-current={current}>
            {label}
          </Link>
        );
      })}
    </nav>
  );
}
