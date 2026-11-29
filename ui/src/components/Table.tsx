import type { ReactNode } from "react";

// Every element carries its table role. Below 640 px the table is restyled
// into one record per row, and some browsers drop a table's semantics when
// its display changes; the explicit roles keep them for screen readers.

type Props = { children: ReactNode; className?: string };

/** Headers in ink-2 at 14 px, lines between rows, and the postmark in the last column. */
export function Table({ caption, children, className }: Props & { caption: string }) {
  return (
    <table role="table" className={className ? `data-table ${className}` : "data-table"}>
      <caption className="sr-only">{caption}</caption>
      {children}
    </table>
  );
}

export function TableHead({ children }: Props) {
  return (
    <thead role="rowgroup">
      <tr role="row">{children}</tr>
    </thead>
  );
}

export function TableBody({ children }: Props) {
  return <tbody role="rowgroup">{children}</tbody>;
}

export function TableRow({ children }: Props) {
  return <tr role="row">{children}</tr>;
}

export function HeaderCell({ children, className }: Props) {
  return (
    <th role="columnheader" scope="col" className={className}>
      {children}
    </th>
  );
}

/**
 * label: the column's name, shown before the value when the table becomes one
 * record per row. className: "amount" (right-aligned figures), "src" (the
 * postmark), "wide" (spans the record), "action".
 */
export function Cell({ children, className, label }: Props & { label?: string }) {
  return (
    <td role="cell" className={className} data-label={label}>
      {children}
    </td>
  );
}
