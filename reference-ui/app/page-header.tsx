import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";

export type Crumb = { label: string; onClick?: () => void };

// Ancestors are buttons; an item without onClick is the current page.
export function Breadcrumb({ crumbs }: { crumbs: Crumb[] }) {
  return (
    <nav aria-label="Breadcrumb" className="ws-breadcrumb">
      <ol>
        {crumbs.map((crumb, i) => (
          <li key={i}>
            {i > 0 && <ChevronRight size={14} aria-hidden />}
            {crumb.onClick ? (
              <button type="button" onClick={crumb.onClick}>{crumb.label}</button>
            ) : (
              <span aria-current="page">{crumb.label}</span>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}

export default function PageHeader({ crumbs, title, status, meta, description, actions }: {
  crumbs?: Crumb[];
  title: ReactNode;
  status?: ReactNode;
  meta?: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="ws-pageheader">
      {crumbs?.length ? <Breadcrumb crumbs={crumbs} /> : null}
      <div className="ws-pageheader-row">
        <div className="ws-pageheader-title">
          <h1>{title}</h1>
          {status}
        </div>
        {actions && <div className="ws-pageheader-actions">{actions}</div>}
      </div>
      {meta && <div className="ws-pageheader-meta">{meta}</div>}
      {description && <p className="ws-pageheader-description">{description}</p>}
    </header>
  );
}
