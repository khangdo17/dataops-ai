/** Shared building blocks. FROZEN contract: owned by the team lead. */
import type { ReactNode } from "react";

export { RunTape } from "./RunTape";

export function PageHeader({
  title,
  lede,
  children,
}: {
  title: ReactNode;
  /** One or two plain sentences under the title. */
  lede?: ReactNode;
  /** Page-level actions, right-aligned. */
  children?: ReactNode;
}) {
  return (
    <header className="page-header">
      <div>
        <h1>{title}</h1>
        {lede && <p>{lede}</p>}
      </div>
      {children}
    </header>
  );
}

export function Panel({
  title,
  aside,
  label,
  id,
  className,
  children,
}: {
  title?: ReactNode;
  /** Secondary content on the title row (count, link, badge). */
  aside?: ReactNode;
  /** Accessible name; makes the panel a region. Defaults to none. */
  label?: string;
  id?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section id={id} aria-label={label} className={className ? `card ${className}` : "card"}>
      {(title || aside) && (
        <div className="panel-head">
          {title ? <h2>{title}</h2> : <span />}
          {aside}
        </div>
      )}
      {children}
    </section>
  );
}

export function SimTag() {
  return <span className="badge badge-sim">Simulated</span>;
}

export function Loading({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="state">
      {children}
    </p>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="state">{children}</p>;
}

export function ErrorNote({ children, onRetry }: { children: ReactNode; onRetry?: () => void }) {
  return (
    <div role="alert" className="state state-error">
      <span>{children}</span>{" "}
      {onRetry && (
        <button type="button" className="secondary" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}
