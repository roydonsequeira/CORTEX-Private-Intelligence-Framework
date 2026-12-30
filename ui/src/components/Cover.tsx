import type { ReactNode } from "react";

import type { Spot } from "./Stamp";

type CoverProps = {
  id: string;
  title: string;
  spot: Spot;
  /** How the result was found, under the title. */
  intro?: ReactNode;
  /** The section's picture and what its marks stand for. */
  picture?: { art: ReactNode; legend: ReactNode };
  busy?: boolean;
  children: ReactNode;
};

/** A section of a page: its title and picture on one side, in its ink, what was found on the other. */
export function Cover({ id, title, spot, intro, picture, busy, children }: CoverProps) {
  return (
    <section className="cover" id={id} data-spot={spot} aria-labelledby={`${id}-title`} aria-busy={busy}>
      <div className="cover-side">
        <div className="cover-side-in">
          <div className="cover-words">
            <h2 id={`${id}-title`} className="section-title" tabIndex={-1}>
              {title}
            </h2>
            {intro}
          </div>
          {picture ? (
            <figure className="cover-picture">
              {picture.art}
              <figcaption>{picture.legend}</figcaption>
            </figure>
          ) : null}
        </div>
      </div>
      <div className="cover-body">{children}</div>
    </section>
  );
}
