import Link from "next/link";

export function NavBar() {
  return (
    <nav aria-label="Primary" className="actions">
      <Link href="/">Pipelines</Link>
      <Link href="/incidents">Incidents</Link>
    </nav>
  );
}
