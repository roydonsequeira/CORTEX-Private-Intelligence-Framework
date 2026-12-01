import ReactMarkdown, { type Components } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import remarkGfm from "remark-gfm";

// Small models often wrap a Markdown table or list in a ```markdown fence, which
// would render as raw pipes in a code block. Unwrap fences labelled markdown/md;
// real code fences (python, bash, …) are left untouched.
const MARKDOWN_FENCE = /```(?:markdown|md)[ \t]*\n([\s\S]*?)```/g;

function unwrapMarkdownFences(text: string): string {
  return text.replace(MARKDOWN_FENCE, (_match, inner: string) => inner);
}

// Links open in a new tab: following one in place would unload the page and
// lose the conversation, which lives only in this tab.
//
// Images are shown as links and never loaded. A web page or document the model
// has read can tell it to end its answer with ![logo](https://…?u=…); as an
// <img>, the browser would request that URL, and whatever the model put in it,
// the moment the answer rendered. As a link, opening it is the user's choice.
const COMPONENTS: Components = {
  a: ({ href, title, children }) => (
    <a href={href} title={title} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ),
  img: ({ src, alt }) =>
    typeof src === "string" && src ? (
      <a href={src} title={src} target="_blank" rel="noopener noreferrer">
        [image: {imageLabel(src, alt)}]
      </a>
    ) : null,
  // A wide table scrolls inside its own box; the table keeps its semantics.
  table: ({ children }) => (
    <div className="answer-table">
      <table>{children}</table>
    </div>
  )
};

function imageLabel(src: string, alt: string | undefined): string {
  const name = alt?.trim() || "untitled";
  try {
    return `${name}, ${new URL(src).host}`;
  } catch {
    return name; // a relative URL has no host to show
  }
}

/** A model's answer, rendered from Markdown with nothing that loads on its own. */
export function Answer({ text }: { text: string }) {
  return (
    <div className="answer">
      <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlight]} components={COMPONENTS}>
        {unwrapMarkdownFences(text)}
      </ReactMarkdown>
    </div>
  );
}
