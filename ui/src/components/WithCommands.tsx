import { Fragment } from "react";

/** A sentence from the API, which writes commands between backticks. */
export function WithCommands({ text }: { text: string }) {
  return text.split("`").map((part, index) =>
    index % 2 ? (
      <span key={index} className="mono">
        {part}
      </span>
    ) : (
      <Fragment key={index}>{part}</Fragment>
    )
  );
}
