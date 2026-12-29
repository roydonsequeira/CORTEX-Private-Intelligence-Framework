import type { ReactNode } from "react";

type HeroProps = {
  title: string;
  /** What the page is, in a sentence or two. */
  children?: ReactNode;
  /** A postmark or Qutie, beside the title where there is room. */
  aside?: ReactNode;
  /** The page's stamps. */
  stamps?: ReactNode;
};

/** The top of every page: its title on the blue field, with its stamps. */
export function Hero({ title, children, aside, stamps }: HeroProps) {
  return (
    <header className="hero on-post">
      <div className="hero-in">
        <div className="hero-top">
          <div className="hero-words">
            <h1 className="page-title" tabIndex={-1}>
              {title}
            </h1>
            {children}
          </div>
          {aside ? <div className="hero-aside">{aside}</div> : null}
        </div>
        {stamps}
      </div>
    </header>
  );
}
