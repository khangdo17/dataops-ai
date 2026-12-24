import Link from "next/link";

const LINKS = [
  ["/overview", "Overview"],
  ["/pipelines", "Pipelines"],
  ["/incidents", "Incidents"],
  ["/recovery", "Recovery"],
  ["/simulation", "Simulation"],
  ["/demo", "Public demo"],
] as const;

export function NavBar() {
  return (
    <nav aria-label="Primary" className="topnav">
      <span className="brand">DataOps AI</span>
      {LINKS.map(([href, label]) =>
        // the demo never restores a session, so leave it with a full page load
        href === "/demo" ? (
          <a key={href} href={href}>
            {label}
          </a>
        ) : (
          <Link key={href} href={href}>
            {label}
          </Link>
        ),
      )}
    </nav>
  );
}
