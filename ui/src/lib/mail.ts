// What the /inbox routes return (src/quietpost/api/routes/inbox.py). Fields marked
// "outside" hold text a sender wrote: they belong in the band or the envelope (I6).

export interface Mailbox {
  /** reading: an import or a sync is running, or stopped half-way. */
  state: "empty" | "reading" | "ready";
  demo: boolean;
  /** server: read from a mail server with quietpost sync. */
  kind: "file" | "server";
  /** The file's name, or the address on the server. */
  file: string;
  /** Bytes of a file, emails of a mailbox on a server. */
  read_bytes: number;
  total_bytes: number;
  read_at: string | null;
  messages: number;
  skipped: number;
  first: string | null;
  last: string | null;
}

export interface WaitingEntry {
  message_id: number;
  date: string;
  days: number;
  /** outside */
  from_name: string;
  from_addr: string;
  /** outside */
  subject: string;
  /** outside: the sentence that asks */
  ask: string;
  /** False for a sender you never wrote to. */
  known: boolean;
  wrote_since: string | null;
  dismissed: boolean;
}

export interface Waiting {
  entries: WaitingEntry[];
}

export interface Newsletter {
  /** outside */
  name: string;
  address: string;
  domain: string;
  messages: number;
  first: string;
  last: string;
  unsubscribe: "one-click" | "link" | "email" | "none";
  message_id: number;
}

export interface Newsletters {
  lists: number;
  /** False when no email says whether it was opened. */
  opens_known: boolean;
  never_opened: Newsletter[];
}

export interface Breach {
  title: string;
  breached: string;
  accounts: number;
  data: string[];
  verified: boolean;
  known_before: boolean;
}

export type Evidence = "account" | "purchase" | "mailing" | "notice";

export interface Organisation {
  domain: string;
  /** outside */
  name: string;
  evidence: Evidence[];
  has_account: boolean;
  messages: number;
  first: string;
  last: string;
  message_id: number;
  breaches: Breach[];
}

export interface BreachList {
  saved_at: string;
  entries: number;
  /** Null for the demo's list, which is made up. */
  source: string | null;
  source_url: string | null;
}

export interface Organisations {
  organisations: Organisation[];
  breach_list: BreachList | null;
}

export type RiskReason =
  | "lookalike-domain"
  | "failed-sender-check"
  | "forged-results"
  | "owner-in-name"
  | "ai-text"
  | "copied-name";

export interface RiskySender {
  /** outside */
  from_name: string;
  from_addr: string;
  marked: Array<[number, number]>;
  reasons: RiskReason[];
  imitates: string;
  messages: number;
  /** outside */
  subject: string;
  date: string;
  message_id: number;
}

export interface Risky {
  senders: RiskySender[];
  new_addresses: RiskySender[];
}

export interface LetterLink {
  address: string;
  /** "" for an address that names no site, such as a phone number. */
  host: string;
  /** The site its text names, when it goes to another one. */
  claims: string;
}

export interface LetterBlock {
  kind: "text" | "hidden" | "image";
  /** outside */
  pieces: Array<{ text: string; link: LetterLink | null }>;
  /** outside: an image's description, or its file name */
  name: string;
  host: string;
  links: LetterLink[];
}

export interface MailMessage {
  id: number;
  message_id: string;
  date: string | null;
  date_raw: string;
  /** outside */
  from_name: string;
  from_addr: string;
  to: string[];
  cc: string[];
  /** outside */
  subject: string;
  blocks: LetterBlock[];
  text_truncated: boolean;
  other_links: LetterLink[];
  attachments: Array<{ name: string; size: number }>;
  problems: string[];
  auth_results: string[];
  signals: Partial<{
    sender: "owner" | "person" | "bulk" | "unknown";
    dmarc: string;
    lookalike_of: string;
    lookalike_reasons: string[];
    ai_text: string[];
  }>;
  reasons: RiskReason[];
  marked: Array<[number, number]>;
}
